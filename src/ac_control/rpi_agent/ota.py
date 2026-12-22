"""Over-The-Air (OTA) code update and remote management utilities for Raspberry Pi Zero 2 W.

Allows the central Django WebUI (or CLI) to push updated `rpi_agent/*.py` modules
over HTTP without requiring physical access, MicroSD card removal, or USB tethering
to a computer. The agent syntax-checks every incoming module with `compile()` and installs
the bundle all-or-nothing: every new file is written to a temporary name first, the current
files are copied to `.ota-prev/`, and a failure at any point leaves the previous files in place.

A bundle that compiles but cannot be imported is still accepted. The systemd unit restores
`.ota-prev/` when `import rpi_agent.server` fails at start-up.

The agent never uses sudo to restart itself: under systemd it exits and `Restart=always` starts
it again; otherwise it re-executes itself as a module. Before it does, it waits (for at most
`RESTART_CN105_WAIT_SECONDS`) for a CN105 transaction in progress, so that a command the unit has
acknowledged is not cut off before its read-back and its HTTP reply.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger: logging.Logger = logging.getLogger(__name__)

AGENT_DIR: Path = Path(__file__).resolve().parent
ALLOWED_OTA_FILES: frozenset[str] = frozenset(
    {
        "__init__.py",
        "__main__.py",
        "cn105.py",
        "gpio_controller.py",
        "ota.py",
        "server.py",
    }
)
OTA_BACKUP_DIRNAME: str = ".ota-prev"
OTA_TMP_SUFFIX: str = ".ota.tmp"
MOCK_RESTART_SKIPPED_REASON: str = (
    "mock mode was requested (--mock or RPI_AGENT_MOCK), so the agent does not restart itself"
)
NOT_REQUESTED_RESTART_SKIPPED_REASON: str = "restart was not requested"
# Longest wait of a restart for a CN105 transaction in progress. The longest transaction, a toggle on a reopened
# port whose power read hits a serial I/O error, takes about 9.9 s when every reply comes just inside the 1 s
# read timeout (2 s settle twice, six frames). After this the agent restarts anyway rather than never, and the
# journal says that a transaction was still running. The bound is not a guarantee: it counts from the start of
# the wait, and the lock does not serve waiters in order, so a transaction queued behind the running one (a
# `make poll` during a WebUI toggle, say) may take the lock first; and on a noisy line one reply can take up to
# about 4 s (up to 2 s looking for its start byte, then up to 1 s each for the header and the body), so in
# theory a toggle can run to about 28 s.
RESTART_CN105_WAIT_SECONDS: float = 15.0

# Serialises installs so that two concurrent OTA requests cannot interleave their file writes. A scheduled
# self-restart also takes it, so the process never exits or re-executes in the middle of an install.
_OTA_LOCK: threading.Lock = threading.Lock()


class OTARestoreError(OSError):
    """Raised when a failed install could not put every previous module back from `.ota-prev/`."""


def compute_agent_version(agent_dir: Path = AGENT_DIR) -> str:
    """Compute a short deterministic SHA-256 fingerprint of the installed `rpi_agent` code.

    Only the allow-listed module files count, so `.ota-prev/` and temporary files do not change it.

    Args:
        agent_dir: Directory containing the `rpi_agent` Python modules.

    Returns:
        12-character lowercase hex digest representing the installed code version.

    """
    digest = hashlib.sha256()
    for filename in sorted(ALLOWED_OTA_FILES):
        filepath: Path = agent_dir / filename
        if filepath.is_file():
            digest.update(filename.encode("utf-8"))
            digest.update(b"\x00")
            digest.update(filepath.read_bytes())
            digest.update(b"\x00")
    return digest.hexdigest()[:12]


def collect_agent_bundle(agent_dir: Path = AGENT_DIR) -> Dict[str, Any]:
    """Read all local `rpi_agent/*.py` files into a dictionary for OTA distribution.

    Args:
        agent_dir: Source directory containing the `rpi_agent` package files.

    Returns:
        Dictionary with `version` hash and `files` mapping (`{filename: content}`).

    """
    files: Dict[str, str] = {}
    for filename in sorted(ALLOWED_OTA_FILES):
        filepath: Path = agent_dir / filename
        if filepath.is_file():
            files[filename] = filepath.read_text(encoding="utf-8")
    return {
        "version": compute_agent_version(agent_dir),
        "files": files,
    }


def _validate_bundle(files: Any) -> Dict[str, str]:
    """Check that an OTA bundle only holds allow-listed plain file names with compilable source.

    Args:
        files: Mapping of filename to Python source text, as received.

    Returns:
        The validated mapping.

    Raises:
        ValueError: If `files` is empty, contains a disallowed filename, or a module fails the syntax check.

    """
    if not files or not isinstance(files, dict):
        raise ValueError("OTA update payload must include a non-empty 'files' mapping")

    validated: Dict[str, str] = {}
    for filename, content in files.items():
        # Plain names only: a leading slash, '..' or a sub-directory could escape the agent directory.
        if not isinstance(filename, str) or Path(filename).name != filename or filename not in ALLOWED_OTA_FILES:
            raise ValueError(f"Filename not permitted in OTA bundle: {filename!r}")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Empty or non-string content for {filename}")
        try:
            compile(content, filename, "exec")
        except SyntaxError as exc:
            raise ValueError(f"Syntax error in {filename} (line {exc.lineno}): {exc.msg}") from exc
        validated[filename] = content
    return validated


def _fsync_file(path: Path) -> None:
    """Flush a file's data to the SD card so that a power cut cannot leave it empty.

    Args:
        path: File to flush.

    """
    fd: int = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_temp_file(target_dir: Path, filename: str, content: str) -> Path:
    """Write one new module to a hidden temporary file in `target_dir`.

    Args:
        target_dir: Agent directory; the temporary file is created there so that `os.replace` is atomic.
        filename: Final module file name.
        content: Module source text.

    Returns:
        Path of the temporary file.

    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{filename}.", suffix=OTA_TMP_SUFFIX, dir=target_dir)
    tmp_path: Path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        dest: Path = target_dir / filename
        # mkstemp creates 0600 files; keep the mode the module had (or the usual 0644 for a new one).
        mode: int = stat.S_IMODE(dest.stat().st_mode) if dest.is_file() else 0o644
        os.chmod(tmp_path, mode)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def _already_installed(target_dir: Path, files: Dict[str, str]) -> bool:
    """Check whether every module of a bundle is installed already, byte for byte.

    Args:
        target_dir: Agent directory.
        files: Validated mapping of filename to Python source text.

    Returns:
        True if no file of the bundle differs from the installed one.

    """
    return all(
        (target_dir / filename).is_file() and (target_dir / filename).read_bytes() == content.encode("utf-8")
        for filename, content in files.items()
    )


def _backup_current_files(target_dir: Path) -> List[str]:
    """Copy the current agent modules to `<target_dir>/.ota-prev/` before any of them is replaced.

    The copy is made in a temporary directory and swapped in only when it is complete. The old
    `.ota-prev/` is moved aside first and moved back if the swap fails, so a failed backup leaves
    the previous `.ota-prev/` in place.

    Args:
        target_dir: Agent directory.

    Returns:
        Names of the modules that existed and were backed up.

    """
    current: List[str] = [name for name in sorted(ALLOWED_OTA_FILES) if (target_dir / name).is_file()]
    if not current:
        return current
    staging: Path = Path(tempfile.mkdtemp(prefix=f"{OTA_BACKUP_DIRNAME}.", suffix=OTA_TMP_SUFFIX, dir=target_dir))
    backup_dir: Path = target_dir / OTA_BACKUP_DIRNAME
    aside: Path = staging / OTA_BACKUP_DIRNAME
    try:
        for name in current:
            shutil.copy2(target_dir / name, staging / name)
            _fsync_file(staging / name)
        if backup_dir.exists():
            # Park the old backup inside the staging directory; it is deleted together with it.
            os.replace(backup_dir, aside)
        try:
            os.replace(staging, backup_dir)
        except BaseException:
            if aside.exists():
                os.replace(aside, backup_dir)
            raise
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(backup_dir / OTA_BACKUP_DIRNAME, ignore_errors=True)
    return current


def _restore_previous_files(target_dir: Path, replaced: List[str], backed_up: List[str]) -> List[str]:
    """Undo a partly applied install: restore replaced modules from `.ota-prev/` and drop new ones.

    Args:
        target_dir: Agent directory.
        replaced: Modules already replaced by the failed install.
        backed_up: Modules that existed before the install (and are in `.ota-prev/`).

    Returns:
        Modules that could not be restored (empty when every one was).

    """
    backup_dir: Path = target_dir / OTA_BACKUP_DIRNAME
    not_restored: List[str] = []
    for filename in replaced:
        dest: Path = target_dir / filename
        restored: Optional[Path] = None
        try:
            if filename in backed_up:
                restored = _write_temp_file(target_dir, filename, (backup_dir / filename).read_text(encoding="utf-8"))
                os.replace(restored, dest)
            else:
                dest.unlink(missing_ok=True)
        except Exception as exc:
            # The systemd ExecStartPre step restores .ota-prev/ if a mixed set ever fails to import.
            logger.critical("Could not restore %s from %s after a failed OTA install: %s", filename, backup_dir, exc)
            not_restored.append(filename)
            if restored is not None:
                _remove_quietly(restored)
    return not_restored


def _remove_quietly(path: Path) -> None:
    """Delete a temporary file, logging instead of raising if that fails.

    Args:
        path: File to delete; a missing file is fine.

    """
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not remove OTA temporary file %s: %s", path, exc)


def restart_skipped_reason(restart: bool, mock: bool) -> str:
    """Explain why a restart will not happen, or return an empty string when it will.

    Args:
        restart: Whether the caller asked for a restart.
        mock: Whether mock mode was explicitly requested (`--mock` or `RPI_AGENT_MOCK`).

    Returns:
        The reason the restart is skipped, or `""`.

    """
    if not restart:
        return NOT_REQUESTED_RESTART_SKIPPED_REASON
    if mock:
        return MOCK_RESTART_SKIPPED_REASON
    return ""


def apply_ota_bundle(
    files: Dict[str, str],
    target_dir: Path = AGENT_DIR,
    restart: bool = False,
    mock: bool = False,
    hold_cn105: Optional[Callable[[float], contextlib.AbstractContextManager[bool]]] = None,
) -> Dict[str, Any]:
    """Validate an OTA update bundle and install it into `target_dir` all-or-nothing.

    Every new module is written to a temporary file first; the current modules are then copied to
    `.ota-prev/`, and only then are the new files moved into place. A failure while writing leaves
    the live files untouched; a failure while replacing restores the modules already replaced.
    No temporary files are left behind. Installs are serialised by a lock. A bundle whose every file already
    equals the installed one changes nothing, so that `.ota-prev/` keeps the version before this one; the
    restart still follows.

    Args:
        files: Mapping of filename to Python source text.
        target_dir: Destination directory for the agent modules.
        restart: Whether to schedule a service self-restart after writing.
        mock: Whether mock mode was explicitly requested; a mock agent never restarts itself.
        hold_cn105: The CN105 controller's `hold_idle`, passed on to `schedule_self_restart`.

    Returns:
        Dictionary describing the updated files (none when all were installed already), the previous and
        new versions, whether the agent is restarting, and `restart_skipped_reason` (empty when it restarts).

    Raises:
        ValueError: If `files` is empty, contains disallowed filenames, or fails syntax check.
        OTARestoreError: If the install failed and some replaced modules could not be restored.
        OSError: If the install fails; the previous modules are kept.

    """
    validated: Dict[str, str] = _validate_bundle(files)

    with _OTA_LOCK:
        previous_version: str = compute_agent_version(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        tmp_paths: Dict[str, Path] = {}
        replaced: List[str] = []
        changed: Dict[str, str] = {} if _already_installed(target_dir, validated) else validated
        try:
            for filename, content in sorted(changed.items()):
                tmp_paths[filename] = _write_temp_file(target_dir, filename, content)
            backed_up: List[str] = _backup_current_files(target_dir) if changed else []
            try:
                for filename in sorted(tmp_paths):
                    os.replace(tmp_paths[filename], target_dir / filename)
                    replaced.append(filename)
            except BaseException as exc:
                not_restored: List[str] = _restore_previous_files(target_dir, replaced, backed_up)
                if not_restored:
                    raise OTARestoreError(
                        f"OTA install failed ({exc}) and {', '.join(not_restored)} could not be restored, so the "
                        f"agent files are mixed; copy {target_dir / OTA_BACKUP_DIRNAME}/*.py back into {target_dir} "
                        "(the systemd unit does this at start-up only if the import fails)"
                    ) from exc
                raise
        except OTARestoreError:
            raise
        except BaseException as exc:
            logger.error("OTA install failed; the previous agent files were kept: %s", exc)
            raise
        finally:
            for tmp_path in tmp_paths.values():
                _remove_quietly(tmp_path)

        new_version: str = compute_agent_version(target_dir)

    logger.info(
        "Applied OTA update (%d files): %s -> %s",
        len(replaced),
        previous_version,
        new_version,
    )

    skipped_reason: str = restart_skipped_reason(restart, mock)
    will_restart: bool = not skipped_reason
    if will_restart:
        schedule_self_restart(hold_cn105=hold_cn105)

    return {
        "ok": True,
        "updated_files": replaced,
        "previous_version": previous_version,
        "new_version": new_version,
        "restarting": will_restart,
        "restart_skipped_reason": skipped_reason,
    }


def agent_server_module() -> str:
    """Return the module name to re-execute: `rpi_agent.server` standalone, `ac_control.rpi_agent.server` installed.

    Returns:
        Dotted module name of this package's `server` module.

    """
    return f"{__package__ or 'rpi_agent'}.server"


def _restart_process() -> None:
    """End or replace this process so that the agent starts again from the files on disk.

    Under systemd (`INVOCATION_ID` is set) the process exits and `Restart=always` starts it again.
    Otherwise it re-executes itself as a module, keeping its command-line options.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    if os.environ.get("INVOCATION_ID"):
        logger.info("Exiting so that systemd (Restart=always) starts the agent again")
        os._exit(0)
        return
    argv: List[str] = [sys.executable, "-m", agent_server_module(), *sys.argv[1:]]
    logger.info("Re-executing the agent: %s", " ".join(argv))
    os.execv(sys.executable, argv)  # nosec B606


def schedule_self_restart(
    delay_seconds: float = 0.5,
    hold_cn105: Optional[Callable[[float], contextlib.AbstractContextManager[bool]]] = None,
) -> None:
    """Restart the running agent process in a background thread after returning HTTP response.

    With `hold_cn105` the restart first waits, for at most `RESTART_CN105_WAIT_SECONDS`, for a CN105
    transaction in progress and then keeps new ones from starting, so the process does not exit between
    an acknowledged command and its read-back. The `delay_seconds` pause comes after that wait, so both
    this request's reply and the reply of the transaction that just ended are written before the exit.
    The restart also waits for any OTA install in progress (it takes the install lock), so the process
    never ends between two file replacements.

    Args:
        delay_seconds: Seconds to wait so the HTTP responses finish flushing.
        hold_cn105: The CN105 controller's `hold_idle`; None restarts without waiting for CN105.

    """
    # Bind the restart function now, so a stand-in installed by a test stays in effect for this thread.
    restart: Callable[[], None] = _restart_process

    def _restart() -> None:
        """Wait for CN105, the HTTP replies and any install, then run the bound restart function."""
        try:
            hold: contextlib.AbstractContextManager[bool] = (
                hold_cn105(RESTART_CN105_WAIT_SECONDS) if hold_cn105 is not None else contextlib.nullcontext(True)
            )
            # On success the process exits or is replaced inside both blocks; on failure both are released.
            with hold as idle:
                if not idle:
                    logger.warning(
                        "A CN105 transaction is still running after %g s; restarting the agent anyway",
                        RESTART_CN105_WAIT_SECONDS,
                    )
                time.sleep(delay_seconds)
                logger.info("Executing OTA self-restart of rpi_agent...")
                with _OTA_LOCK:
                    restart()
        except Exception:
            # Keep serving the old code rather than leaving no agent running at all.
            logger.exception("Agent self-restart failed; the previous code keeps running")

    threading.Thread(target=_restart, daemon=True).start()


def get_system_info() -> Dict[str, Any]:
    """Return hostname and remote management metadata for this Raspberry Pi Zero 2 W node.

    Returns:
        Dictionary with `hostname`, `agent_version`, and `python_version`.

    """
    return {
        "hostname": socket.gethostname(),
        "agent_version": compute_agent_version(),
        "python_version": sys.version.split()[0],
    }
