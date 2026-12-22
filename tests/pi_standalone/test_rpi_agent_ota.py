"""OTA install tests: allow-list, all-or-nothing install, `.ota-prev` backup, locking, standalone restart.

Every install targets a temporary directory, never the package's own source directory. Write and
replace failures are simulated by wrapping the functions the installer calls. The standalone test
copies `rpi_agent` into a temporary directory and runs it as `python -m rpi_agent.server` in a child
process, so the interpreter that runs this suite (3.11 to 3.14) is the one exercised.

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import errno
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import ota  # noqa: E402
from ac_control.rpi_agent.ota import (  # noqa: E402
    AGENT_DIR,
    ALLOWED_OTA_FILES,
    OTA_BACKUP_DIRNAME,
    apply_ota_bundle,
    collect_agent_bundle,
    compute_agent_version,
)
from ac_control.rpi_agent.server import create_server  # noqa: E402

V1: Dict[str, str] = {"__init__.py": '"""v1."""\n', "server.py": "VERSION = 1\n"}
V2: Dict[str, str] = {"__init__.py": '"""v2."""\n', "cn105.py": "VERSION = 2\n", "server.py": "VERSION = 2\n"}
GPIOZERO_BLOCKED: str = "gpiozero is blocked in the agent tests"


def read_tree(directory: Path) -> Dict[str, str]:
    """Return the text of every file directly inside `directory`.

    Args:
        directory: Directory to read.

    Returns:
        Mapping of file name to content.

    """
    return {path.name: path.read_text(encoding="utf-8") for path in directory.iterdir() if path.is_file()}


def entries(directory: Path) -> List[str]:
    """List every entry (files and directories, hidden ones included) inside `directory`.

    Args:
        directory: Directory to list.

    Returns:
        Sorted entry names.

    """
    return sorted(path.name for path in directory.iterdir())


class OTATestCase(unittest.TestCase):
    """Temporary agent directory inside a temporary root; restarts can never run."""

    def setUp(self) -> None:
        """Create the directories and stub out the restart scheduler."""
        self.restart_mock: MagicMock = self.enterContext(patch.object(ota, "schedule_self_restart"))
        tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.enterContext(tmp))
        self.target: Path = self.root / "rpi_agent"
        self.target.mkdir()

    def assert_no_temporary_files(self) -> None:
        """Only allow-listed modules and `.ota-prev` may remain in the agent directory."""
        allowed: set[str] = set(ALLOWED_OTA_FILES) | {OTA_BACKUP_DIRNAME}
        self.assertEqual([name for name in entries(self.target) if name not in allowed], [])
        if (self.target / OTA_BACKUP_DIRNAME).is_dir():
            self.assertTrue(set(entries(self.target / OTA_BACKUP_DIRNAME)) <= set(ALLOWED_OTA_FILES))

    def failing_replace_and_restore(self) -> Callable[..., None]:
        """Build an `os.replace` stand-in that fails V2's server.py and then the restore of V1's __init__.py.

        Returns:
            The stand-in.

        """
        real_replace: Callable[..., None] = os.replace

        def failing_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
            """Fail the replace of V2's server.py and the restore of V1's __init__.py; pass others through.

            Args:
                src: Source path.
                dst: Destination path.
                *args: Further positional arguments for `os.replace`.
                **kwargs: Keyword arguments for `os.replace`.

            Raises:
                OSError: For the two replaces that are made to fail.

            """
            content: Optional[str] = Path(src).read_text(encoding="utf-8") if Path(src).is_file() else None
            if Path(dst) == self.target / "server.py" and content == V2["server.py"]:
                raise OSError(errno.EIO, "I/O error")
            if Path(dst) == self.target / "__init__.py" and content == V1["__init__.py"]:
                raise OSError(errno.EIO, "I/O error during restore")
            real_replace(src, dst, *args, **kwargs)

        return failing_replace


class InstallTests(OTATestCase):
    """Direct calls to `apply_ota_bundle`."""

    def test_clean_install_into_empty_directory(self) -> None:
        """A first install writes the bundle and nothing else."""
        result: Dict[str, Any] = apply_ota_bundle(V1, target_dir=self.target)
        self.assertTrue(result["ok"])
        self.assertEqual(result["updated_files"], sorted(V1))
        self.assertEqual(read_tree(self.target), V1)
        self.assertEqual(result["new_version"], compute_agent_version(self.target))
        self.assertFalse(result["restarting"])
        self.assertEqual(entries(self.target), sorted(V1))
        self.restart_mock.assert_not_called()

    def test_upgrade_keeps_previous_files_in_ota_prev(self) -> None:
        """The files that were live before an install are kept, complete, in `.ota-prev/`."""
        apply_ota_bundle(V1, target_dir=self.target)
        v1_version: str = compute_agent_version(self.target)
        result: Dict[str, Any] = apply_ota_bundle(V2, target_dir=self.target)
        self.assertEqual(result["previous_version"], v1_version)
        self.assertEqual(read_tree(self.target), V2)
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), V1)
        self.assert_no_temporary_files()

    def test_an_installed_bundle_pushed_again_keeps_the_version_before_it(self) -> None:
        """A second push of the same files writes nothing, so `.ota-prev/` still holds V1; the restart follows."""
        apply_ota_bundle(V1, target_dir=self.target)
        apply_ota_bundle(V2, target_dir=self.target)
        version: str = compute_agent_version(self.target)
        inodes: List[int] = [(self.target / name).stat().st_ino for name in sorted(V2)]
        result: Dict[str, Any] = apply_ota_bundle(V2, target_dir=self.target, restart=True)
        self.assertEqual(
            result,
            {
                "ok": True,
                "updated_files": [],
                "previous_version": version,
                "new_version": version,
                "restarting": True,
                "restart_skipped_reason": "",
            },
        )
        self.restart_mock.assert_called_once()
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), V1)
        self.assertEqual([(self.target / name).stat().st_ino for name in sorted(V2)], inodes)
        self.assert_no_temporary_files()

        # One file that differs by a single byte makes it an update again.
        (self.target / "server.py").write_text(V2["server.py"] + "\n", encoding="utf-8")
        self.assertEqual(apply_ota_bundle(V2, target_dir=self.target)["updated_files"], sorted(V2))
        self.assertEqual(read_tree(self.target), V2)

    def test_backup_and_temporary_files_do_not_change_the_version(self) -> None:
        """`.ota-prev/` and stray temporary files are not part of the agent version hash."""
        apply_ota_bundle(V1, target_dir=self.target)
        apply_ota_bundle(V2, target_dir=self.target)
        clean: Path = self.root / "clean"
        clean.mkdir()
        for name, content in V2.items():
            (clean / name).write_text(content, encoding="utf-8")
        (self.target / ".server.py.abc123.ota.tmp").write_text("junk\n", encoding="utf-8")
        self.assertEqual(compute_agent_version(self.target), compute_agent_version(clean))

    def test_file_names_must_be_plain_allow_listed_names(self) -> None:
        """Leading slashes, '..', sub-directories and unknown names are rejected and nothing is written anywhere."""
        apply_ota_bundle(V1, target_dir=self.target)
        before_root: List[str] = entries(self.root)
        before_target: Dict[str, str] = read_tree(self.target)
        for name in (
            "/server.py",
            "/../escape.py",
            "/../../../escape.py",
            "../server.py",
            "../escape.py",
            "sub/server.py",
            "rpi_agent/server.py",
            "./server.py",
            "server.py/",
            "..",
            ".",
            "",
            "evil.py",
            ".ota-prev",
        ):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    apply_ota_bundle({"cn105.py": "X = 1\n", name: "X = 1\n"}, target_dir=self.target)
                self.assertEqual(entries(self.root), before_root)
                self.assertEqual(read_tree(self.target), before_target)
                self.assertFalse((self.target / "cn105.py").exists())
        self.assertFalse((self.root / "escape.py").exists())

    def test_empty_or_non_string_content_is_rejected(self) -> None:
        """Blank or non-string module content is a ValueError and nothing changes."""
        for content in ("", "   \n", None, 1):
            with self.subTest(content=content):
                bundle: Dict[str, Any] = {"server.py": content}
                with self.assertRaises(ValueError):
                    apply_ota_bundle(bundle, target_dir=self.target)
        with self.assertRaises(ValueError):
            apply_ota_bundle({}, target_dir=self.target)
        self.assertEqual(entries(self.target), [])

    def test_failed_write_of_second_file_leaves_previous_files(self) -> None:
        """ENOSPC while writing the second new file leaves every live file, and `.ota-prev`, as it was."""
        apply_ota_bundle(V1, target_dir=self.target)
        apply_ota_bundle(V1 | {"server.py": "VERSION = 1.5\n"}, target_dir=self.target)
        live_before: Dict[str, str] = read_tree(self.target)
        backup_before: Dict[str, str] = read_tree(self.target / OTA_BACKUP_DIRNAME)
        version_before: str = compute_agent_version(self.target)
        real_write: Callable[[Path, str, str], Path] = ota._write_temp_file
        calls: List[str] = []

        def failing_write(target_dir: Path, filename: str, content: str) -> Path:
            """Fail the second temporary write with ENOSPC.

            Args:
                target_dir: Agent directory.
                filename: Module name.
                content: Module source.

            Returns:
                The temporary file written by the real function.

            Raises:
                OSError: On the second call.

            """
            calls.append(filename)
            if len(calls) == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_write(target_dir, filename, content)

        with patch.object(ota, "_write_temp_file", failing_write), self.assertRaises(OSError):
            apply_ota_bundle(V2, target_dir=self.target)
        self.assertEqual(read_tree(self.target), live_before)
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), backup_before)
        self.assertEqual(compute_agent_version(self.target), version_before)
        self.assert_no_temporary_files()

    def test_failed_replace_midway_restores_previous_files(self) -> None:
        """A replace that fails after others succeeded restores them from `.ota-prev` and removes new files."""
        apply_ota_bundle(V1, target_dir=self.target)
        version_before: str = compute_agent_version(self.target)
        real_replace: Callable[..., None] = os.replace

        def failing_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
            """Fail the replace of V2's server.py; pass every other replace through.

            Args:
                src: Source path.
                dst: Destination path.
                *args: Further positional arguments for `os.replace`.
                **kwargs: Keyword arguments for `os.replace`.

            Raises:
                OSError: For the replace of V2's server.py.

            """
            # V2 replaces __init__.py and adds cn105.py before server.py, which fails.
            if Path(dst) == self.target / "server.py" and Path(src).read_text(encoding="utf-8") == V2["server.py"]:
                raise OSError(errno.EIO, "I/O error")
            real_replace(src, dst, *args, **kwargs)

        with patch.object(ota.os, "replace", failing_replace), self.assertRaises(OSError):
            apply_ota_bundle(V2, target_dir=self.target)
        self.assertEqual(read_tree(self.target), V1)
        self.assertEqual(compute_agent_version(self.target), version_before)
        self.assert_no_temporary_files()
        # The installer still works after the failure (the lock was released).
        apply_ota_bundle(V2, target_dir=self.target)
        self.assertEqual(read_tree(self.target), V2)

    def test_failed_restore_is_reported_and_leaves_no_temporary_files(self) -> None:
        """If a replaced module cannot be put back, the error names it and `.ota-prev`; no temporary file stays."""
        apply_ota_bundle(V1, target_dir=self.target)
        with (
            patch.object(ota.os, "replace", self.failing_replace_and_restore()),
            self.assertRaises(ota.OTARestoreError) as ctx,
        ):
            apply_ota_bundle(V2, target_dir=self.target)
        self.assertIn("__init__.py", str(ctx.exception))
        self.assertIn(OTA_BACKUP_DIRNAME, str(ctx.exception))
        self.assert_no_temporary_files()
        # __init__.py could not be put back; the new cn105.py was removed; server.py was never replaced.
        self.assertEqual(read_tree(self.target), {"__init__.py": V2["__init__.py"], "server.py": V1["server.py"]})
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), V1)

    def test_failed_backup_swap_keeps_the_previous_backup(self) -> None:
        """If the new backup cannot be moved into place, the old `.ota-prev/` and the live files stay as they were."""
        apply_ota_bundle(V1, target_dir=self.target)
        apply_ota_bundle(V2, target_dir=self.target)
        live_before: Dict[str, str] = read_tree(self.target)
        real_replace: Callable[..., None] = os.replace

        def failing_swap(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
            """Fail the move of the new backup onto .ota-prev; pass every other replace through.

            Args:
                src: Source path.
                dst: Destination path.
                *args: Further positional arguments for `os.replace`.
                **kwargs: Keyword arguments for `os.replace`.

            Raises:
                OSError: For the move of the new backup onto .ota-prev.

            """
            # Only the move of the freshly copied backup (a temporary directory) onto .ota-prev fails.
            if Path(dst) == self.target / OTA_BACKUP_DIRNAME and Path(src).name.endswith(ota.OTA_TMP_SUFFIX):
                raise OSError(errno.EIO, "I/O error")
            real_replace(src, dst, *args, **kwargs)

        with patch.object(ota.os, "replace", failing_swap), self.assertRaises(OSError):
            apply_ota_bundle(V1, target_dir=self.target)
        self.assertEqual(read_tree(self.target), live_before)
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), V1)
        self.assert_no_temporary_files()

    def test_importable_check_is_left_to_systemd_and_ota_prev_can_restore(self) -> None:
        """A bundle that compiles but cannot import is accepted; restoring `.ota-prev` makes the package import again.

        This is what the systemd ExecStartPre step does when `import rpi_agent.server` fails.
        """
        real_bundle: Dict[str, str] = collect_agent_bundle()["files"]
        apply_ota_bundle(real_bundle, target_dir=self.target)
        good_version: str = compute_agent_version(self.target)
        # Valid syntax that fails only when the module runs, like a stdlib module missing on the Pi's Python.
        broken: str = real_bundle["server.py"] + "\nimport module_that_does_not_exist_for_ota_tests\n"
        result: Dict[str, Any] = apply_ota_bundle({"server.py": broken}, target_dir=self.target)
        self.assertTrue(result["ok"])
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), real_bundle)

        env: Dict[str, str] = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        check: List[str] = [sys.executable, "-c", "import rpi_agent.server"]
        failed = subprocess.run(check, cwd=self.root, env=env, capture_output=True, text=True, check=False)  # nosec B603
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("module_that_does_not_exist_for_ota_tests", failed.stderr)

        for backup in (self.target / OTA_BACKUP_DIRNAME).glob("*.py"):
            shutil.copy2(backup, self.target / backup.name)
        restored = subprocess.run(check, cwd=self.root, env=env, capture_output=True, text=True, check=False)  # nosec B603
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(compute_agent_version(self.target), good_version)

    def test_concurrent_installs_are_serialised(self) -> None:
        """Two installs at once never interleave: the result is exactly one bundle, never a mix."""
        apply_ota_bundle(V1, target_dir=self.target)
        bundle_a: Dict[str, str] = {name: f"BUNDLE = 'a'  # {name}\n" for name in ("__init__.py", "cn105.py", "ota.py")}
        bundle_b: Dict[str, str] = {name: f"BUNDLE = 'b'  # {name}\n" for name in ("__init__.py", "cn105.py", "ota.py")}
        real_write: Callable[[Path, str, str], Path] = ota._write_temp_file
        active: List[int] = [0]
        peak: List[int] = [0]
        counter_lock: threading.Lock = threading.Lock()
        start: threading.Barrier = threading.Barrier(2)
        errors: List[BaseException] = []

        def slow_write(target_dir: Path, filename: str, content: str) -> Path:
            """Count overlapping temporary writes and slow each one down.

            Args:
                target_dir: Agent directory.
                filename: Module name.
                content: Module source.

            Returns:
                The temporary file written by the real function.

            """
            with counter_lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.02)
            try:
                return real_write(target_dir, filename, content)
            finally:
                with counter_lock:
                    active[0] -= 1

        def install(bundle: Dict[str, str]) -> None:
            """Wait for the other thread, then install a bundle and record any exception.

            Args:
                bundle: File name to source.

            """
            try:
                start.wait(2.0)
                apply_ota_bundle(bundle, target_dir=self.target)
            except BaseException as exc:
                errors.append(exc)

        with patch.object(ota, "_write_temp_file", slow_write):
            threads: List[threading.Thread] = [
                threading.Thread(target=install, args=(bundle,)) for bundle in (bundle_a, bundle_b)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5.0)
        self.assertEqual(errors, [])
        self.assertEqual(peak[0], 1)
        live: Dict[str, str] = read_tree(self.target)
        self.assertIn(
            {name: live[name] for name in bundle_a},
            (bundle_a, bundle_b),
        )
        self.assertEqual(live["server.py"], V1["server.py"])
        self.assert_no_temporary_files()


class OTAOverHTTPTests(OTATestCase):
    """The OTA endpoint answers every failure with JSON."""

    def setUp(self) -> None:
        """Start a mock agent whose OTA target is the temporary agent directory."""
        super().setUp()
        self.server, _ = create_server(host="127.0.0.1", port=0, mock=True, ota_target_dir=self.target)
        thread: threading.Thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post_ota(self, files: Dict[str, str], restart: bool = False) -> Tuple[int, Dict[str, Any]]:
        """POST an OTA bundle as the WebUI does.

        Args:
            files: Bundle files.
            restart: Restart flag.

        Returns:
            Tuple of status and decoded JSON body.

        """
        conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(
                "POST",
                "/api/ota/update",
                body=json.dumps({"files": files, "restart": restart}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            resp: http.client.HTTPResponse = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_bad_names_get_400(self) -> None:
        """Escaping names are refused with a JSON 400 and nothing is written outside the target."""
        before: List[str] = entries(self.root)
        for name in ("/../escape.py", "../escape.py", "sub/server.py", "/server.py"):
            with self.subTest(name=name):
                status, body = self.post_ota({name: "X = 1\n"})
                self.assertEqual(status, 400)
                self.assertFalse(body["ok"])
                self.assertIn("not permitted", body["error"])
        self.assertEqual(entries(self.root), before)
        self.assertEqual(entries(self.target), [])

    def test_install_failure_gets_json_500_and_keeps_files(self) -> None:
        """An OSError during install is a JSON 500 (not a dropped connection) and the old files stay."""
        self.assertEqual(self.post_ota(V1)[0], 200)
        real_replace: Callable[..., None] = os.replace

        def failing_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
            """Fail the replace of V2's server.py with ENOSPC; pass every other replace through.

            Args:
                src: Source path.
                dst: Destination path.
                *args: Further positional arguments for `os.replace`.
                **kwargs: Keyword arguments for `os.replace`.

            Raises:
                OSError: For the replace of V2's server.py.

            """
            if Path(dst) == self.target / "server.py" and Path(src).read_text(encoding="utf-8") == V2["server.py"]:
                raise OSError(errno.ENOSPC, "No space left on device")
            real_replace(src, dst, *args, **kwargs)

        with patch.object(ota.os, "replace", failing_replace):
            status, body = self.post_ota(V2)
        self.assertEqual(status, 500)
        self.assertFalse(body["ok"])
        self.assertIn("No space left on device", body["error"])
        self.assertIn("were kept", body["error"])
        self.assertEqual(read_tree(self.target), V1)
        self.assert_no_temporary_files()

    def test_failed_restore_gets_json_500_that_does_not_claim_the_files_were_kept(self) -> None:
        """When a replaced module cannot be put back, the 500 says so and points to `.ota-prev`."""
        self.assertEqual(self.post_ota(V1)[0], 200)
        with patch.object(ota.os, "replace", self.failing_replace_and_restore()):
            status, body = self.post_ota(V2)
        self.assertEqual(status, 500)
        self.assertFalse(body["ok"])
        self.assertNotIn("were kept", body["error"])
        self.assertIn("could not be restored", body["error"])
        self.assertIn(OTA_BACKUP_DIRNAME, body["error"])
        self.assert_no_temporary_files()

    def test_unimportable_bundle_is_accepted_with_backup(self) -> None:
        """By design the agent only syntax-checks; `.ota-prev` then holds the previous files for systemd."""
        self.assertEqual(self.post_ota(V1)[0], 200)
        status, body = self.post_ota({"server.py": "import module_that_does_not_exist_for_ota_tests\n"}, restart=True)
        self.assertEqual(status, 200)
        self.assertFalse(body["restarting"])
        self.assertIn("mock", body["restart_skipped_reason"])
        self.assertEqual(read_tree(self.target / OTA_BACKUP_DIRNAME), V1)
        self.restart_mock.assert_not_called()

    def test_concurrent_http_installs_leave_one_complete_bundle(self) -> None:
        """Two OTA requests at once both succeed and leave one complete bundle."""
        bundle_a: Dict[str, str] = {name: f"BUNDLE = 'a'  # {name}\n" for name in ("__init__.py", "cn105.py", "ota.py")}
        bundle_b: Dict[str, str] = {name: f"BUNDLE = 'b'  # {name}\n" for name in ("__init__.py", "cn105.py", "ota.py")}
        statuses: List[int] = []

        def push(bundle: Dict[str, str]) -> None:
            """Post a bundle to the agent and record the HTTP status.

            Args:
                bundle: File name to source.

            """
            statuses.append(self.post_ota(bundle)[0])

        threads: List[threading.Thread] = [threading.Thread(target=push, args=(b,)) for b in (bundle_a, bundle_b)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
        self.assertEqual(statuses, [200, 200])
        live: Dict[str, str] = read_tree(self.target)
        self.assertIn(live, (bundle_a, bundle_b))
        self.assertIn(read_tree(self.target / OTA_BACKUP_DIRNAME), (bundle_a, bundle_b))
        self.assert_no_temporary_files()


class StandaloneAgentProcessTests(unittest.TestCase):
    """The `/opt/ac-control/rpi_agent` layout, run as a child process with this interpreter."""

    def setUp(self) -> None:
        """Copy the agent package into a temporary directory."""
        tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.enterContext(tmp))
        self.agent_dir: Path = self.root / "rpi_agent"
        shutil.copytree(
            AGENT_DIR, self.agent_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", OTA_BACKUP_DIRNAME)
        )
        # The child runs in hardware mode; on a Pi with python3-gpiozero it would claim the real LED pin
        # (or fight the running agent for it), so a stub that refuses to import comes first.
        stubs: Path = self.root / "test-stubs"
        stubs.mkdir()
        (stubs / "gpiozero.py").write_text(f'raise ImportError("{GPIOZERO_BLOCKED}")\n', encoding="utf-8")
        # No INVOCATION_ID: the child must re-execute itself rather than exit.
        self.env: Dict[str, str] = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": os.pathsep.join((str(stubs), str(self.root))),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def test_server_module_name_in_standalone_layout(self) -> None:
        """Standalone, the restart target is `rpi_agent.server` (relative imports keep working)."""
        proc = subprocess.run(  # nosec B603
            [sys.executable, "-c", "import rpi_agent.ota as o; print(o.agent_server_module())"],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "rpi_agent.server")

    def _free_port(self) -> int:
        """Ask the OS for a free local port (the child binds it again after re-executing).

        Returns:
            A currently unused TCP port on 127.0.0.1.

        """
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return int(probe.getsockname()[1])

    def _call(self, port: int, method: str, path: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Send one request to the child agent.

        Args:
            port: Agent port.
            method: HTTP method.
            path: Request path.
            data: Optional JSON body.

        Returns:
            Decoded JSON response.

        """
        conn: http.client.HTTPConnection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            body: Optional[bytes] = None if data is None else json.dumps(data).encode("utf-8")
            headers: Dict[str, str] = {} if data is None else {"Content-Type": "application/json"}
            conn.request(method, path, body=body, headers=headers)
            resp: http.client.HTTPResponse = conn.getresponse()
            payload: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200, payload)
            return payload
        finally:
            conn.close()

    def _wait_for_health(
        self, port: int, proc: subprocess.Popen[bytes], until: Callable[[Dict[str, Any]], bool]
    ) -> Dict[str, Any]:
        """Poll /api/health until `until` accepts the answer.

        Args:
            port: Agent port.
            proc: The child process.
            until: Predicate on the health payload.

        Returns:
            The accepted health payload.

        """
        deadline: float = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            self.assertIsNone(proc.poll(), (self.root / "agent.log").read_text(encoding="utf-8"))
            try:
                health: Dict[str, Any] = self._call(port, "GET", "/api/health")
            except OSError:
                time.sleep(0.1)
                continue
            if until(health):
                return health
            time.sleep(0.1)
        self.fail("agent did not reach the expected state:\n" + (self.root / "agent.log").read_text(encoding="utf-8"))

    def test_hardware_mode_agent_restarts_into_new_code_without_systemd(self) -> None:
        """Without --mock and with no UART, OTA plus restart_agent re-executes `-m rpi_agent.server` on new files."""
        port: int = self._free_port()
        log_path: Path = self.root / "agent.log"
        with log_path.open("wb") as log:
            proc: subprocess.Popen[bytes] = subprocess.Popen(  # nosec B603
                [
                    sys.executable,
                    "-m",
                    "rpi_agent.server",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--node-name",
                    "standalone-test",
                    "--serial-port",
                    str(self.root / "no-such-uart"),
                ],
                cwd=self.root,
                env=self.env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        try:
            health: Dict[str, Any] = self._wait_for_health(port, proc, lambda h: True)
            self.assertFalse(health["mock_mode"])
            self.assertFalse(health["connected"])
            self.assertIn("no-such-uart", health["link_error"])
            # Virtual pins because the stub refused the import, not because gpiozero happens to be missing.
            self.assertTrue(health["gpio"]["mock_mode"])
            self.assertIn(GPIOZERO_BLOCKED, log_path.read_text(encoding="utf-8"))
            self.assertEqual(health["running_version"], health["installed_version"])
            original_init: str = (self.agent_dir / "__init__.py").read_text(encoding="utf-8")

            result: Dict[str, Any] = self._call(
                port,
                "POST",
                "/api/ota/update",
                {"files": {"__init__.py": original_init + "# OTA test marker\n"}, "restart": False},
            )
            self.assertFalse(result["restarting"])
            new_version: str = result["new_version"]
            self.assertNotEqual(new_version, health["running_version"])
            self.assertEqual(
                (self.agent_dir / OTA_BACKUP_DIRNAME / "__init__.py").read_text(encoding="utf-8"), original_init
            )

            restart: Dict[str, Any] = self._call(port, "POST", "/api/system/action", {"action": "restart_agent"})
            self.assertTrue(restart["restarting"])
            after: Dict[str, Any] = self._wait_for_health(port, proc, lambda h: h["running_version"] == new_version)
            self.assertEqual(after["installed_version"], new_version)
            self.assertNotIn("ImportError", log_path.read_text(encoding="utf-8"))
        finally:
            proc.terminate()
            try:
                proc.wait(5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5.0)


if __name__ == "__main__":
    unittest.main()
