"""Checks for the Raspberry Pi provisioning files, systemd units, Makefiles and CI workflows.

The shell fragments in deploy/, the Makefile recipes and the GitHub workflow scripts run here against
sample directory trees and stub commands. Nothing touches the network, systemd, sudo or a real Pi.
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Hashable
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.specifiers import SpecifierSet
from yaml.constructor import ConstructorError

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
DEPLOY_DIR: Path = REPO_ROOT / "deploy"
SYSTEMD_DIR: Path = DEPLOY_DIR / "systemd"
EXAMPLE_HOME: Path = REPO_ROOT / "examples" / "ac-control-home"
WORKFLOWS_DIR: Path = REPO_ROOT / ".github" / "workflows"
AGENT_UNIT: Path = SYSTEMD_DIR / "ac-rpi-agent.service"
WATCHDOG_UNIT: Path = SYSTEMD_DIR / "ac-wifi-watchdog.service"
WEBUI_UNITS: tuple[Path, Path] = (SYSTEMD_DIR / "ac-webui.service", EXAMPLE_HOME / "deploy" / "ac-webui.service")
WEBUI_MAKEFILES: list[Any] = [
    pytest.param(REPO_ROOT / "Makefile", "deploy/systemd/ac-webui.service", id="ac-control"),
    pytest.param(EXAMPLE_HOME / "Makefile", "deploy/ac-webui.service", id="ac-control-home"),
]
DEPLOY_TARGETS: list[Any] = [
    pytest.param("deploy-rpi", id="ac-control-deploy-rpi"),
    pytest.param("deploy-nodes", id="ac-control-home-deploy-nodes"),
]
GATEWAY_ROUTE: str = "default via 192.168.1.1 proto dhcp src 192.168.1.50 metric 600\n"
ZERO_SHA: str = "0" * 40

type UnitFile = dict[str, list[tuple[str, str]]]


def parse_unit(path: Path) -> UnitFile:
    """Parse a systemd unit file following the rules in systemd.syntax(7).

    A line ending in a backslash continues on the next line and the backslash becomes a space;
    comment lines inside a continued line are skipped.

    Args:
        path: Unit file to read.

    Returns:
        Mapping of section name to its (key, value) pairs in file order.

    """
    sections: UnitFile = {}
    current: list[tuple[str, str]] = []
    logical: str = ""
    continuing: bool = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        if continuing and raw.lstrip().startswith(("#", ";")):
            continue
        text: str = logical + raw if continuing else raw
        if text.endswith("\\"):
            logical = text[:-1] + " "
            continuing = True
            continue
        continuing = False
        logical = ""
        line: str = text.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], [])
            continue
        key, _, value = line.partition("=")
        current.append((key.strip(), value.strip()))
    return sections


def unit_values(unit: UnitFile, section: str, key: str) -> list[str]:
    """Return every value assigned to `key` in `section`, in file order.

    Args:
        unit: Parsed unit file.
        section: Section name such as "Service".
        key: Directive name.

    Returns:
        The assigned values (empty when the directive is absent).

    """
    return [value for name, value in unit.get(section, []) if name == key]


def unit_environment(unit: UnitFile) -> dict[str, str]:
    """Collect the variables set by the `Environment=` lines of the [Service] section.

    Args:
        unit: Parsed unit file.

    Returns:
        Variable name to value.

    """
    env: dict[str, str] = {}
    for value in unit_values(unit, "Service", "Environment"):
        for assignment in shlex.split(value):
            name, _, setting = assignment.partition("=")
            env[name] = setting
    return env


def unescape_systemd(arg: str) -> str:
    """Undo systemd's `$$` and `%%` escapes and refuse anything systemd would expand itself.

    Args:
        arg: One command-line argument as written in the unit file.

    Returns:
        The argument the executed program receives.

    Raises:
        AssertionError: If the argument has a lone `$` or `%`, which systemd would replace.

    """
    out: list[str] = []
    index: int = 0
    while index < len(arg):
        char: str = arg[index]
        if char in "$%":
            if arg[index + 1 : index + 2] != char:
                raise AssertionError(f"systemd would expand {arg[index : index + 2]!r} in {arg!r}")
            index += 1
        out.append(char)
        index += 1
    return "".join(out)


def exec_argv(value: str) -> tuple[str, list[str]]:
    """Split an `Exec*=` value into its special prefixes and the argv systemd runs.

    Args:
        value: The directive value, for example `-/bin/sh -c '...'`.

    Returns:
        The prefix characters (such as "-") and the argument vector.

    """
    command: str = value.lstrip("-@:+!|")
    prefixes: str = value[: len(value) - len(command)]
    # systemd also understands C-style escapes; the units avoid them so shlex quoting matches.
    assert "\\" not in command
    return prefixes, [unescape_systemd(arg) for arg in shlex.split(command)]


def write_script(path: Path, body: str) -> Path:
    """Write an executable POSIX shell script.

    Args:
        path: Destination file.
        body: Script text without the shebang line.

    Returns:
        The script path.

    """
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def clean_env(**extra: str) -> dict[str, str]:
    """Return the current environment without settings that leak in from an outer make or git.

    Args:
        **extra: Variables to add or override.

    Returns:
        Environment mapping for a subprocess.

    """
    env: dict[str, str] = {
        key: value
        for key, value in os.environ.items()
        if key not in {"MAKEFLAGS", "MAKELEVEL", "MFLAGS", "MAKEOVERRIDES"} and not key.startswith("GIT_")
    }
    env.update(extra)
    return env


def make_agent_tree(root: Path, current: dict[str, str], backup: dict[str, str] | None) -> Path:
    """Lay out /opt/ac-control/rpi_agent (and optionally its .ota-prev backup) under `root`.

    Args:
        root: Stand-in for the Pi's file system root.
        current: Installed module names and their source.
        backup: Files in .ota-prev, an empty dict for an empty backup, or None for no backup directory.

    Returns:
        The agent directory.

    """
    agent: Path = root / "opt" / "ac-control" / "rpi_agent"
    agent.mkdir(parents=True)
    for name, text in current.items():
        (agent / name).write_text(text, encoding="utf-8")
    if backup is not None:
        previous: Path = agent / ".ota-prev"
        previous.mkdir()
        for name, text in backup.items():
            (previous / name).write_text(text, encoding="utf-8")
    return agent


def run_ota_restore_step(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the agent unit's ExecStartPre against a directory tree under `root`.

    Args:
        root: Stand-in for the Pi's file system root.

    Returns:
        The completed process.

    """
    unit: UnitFile = parse_unit(AGENT_UNIT)
    steps: list[str] = unit_values(unit, "Service", "ExecStartPre")
    assert len(steps) == 1
    prefixes, argv = exec_argv(steps[0])
    # The "-" prefix makes systemd start the agent even if this step fails.
    assert "-" in prefixes
    opt_dir: str = str(root / "opt" / "ac-control")
    argv = [arg.replace("/usr/bin/python3", sys.executable).replace("/opt/ac-control", opt_dir) for arg in argv]
    cwd: str = unit_values(unit, "Service", "WorkingDirectory")[0].replace("/opt/ac-control", opt_dir)
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=False)


def test_agent_unit_gives_lgpio_a_writable_work_dir() -> None:
    """Lgpio creates its FIFO in LG_WD, which must be the unit's own runtime directory."""
    unit: UnitFile = parse_unit(AGENT_UNIT)
    assert unit_values(unit, "Service", "RuntimeDirectory") == ["ac-rpi-agent"]
    assert unit_environment(unit)["LG_WD"] == "/run/ac-rpi-agent"
    # `python3 -m rpi_agent.server` needs the parent of rpi_agent as its working directory.
    assert unit_values(unit, "Service", "WorkingDirectory") == ["/opt/ac-control"]
    assert unit_values(unit, "Service", "ExecStart") == ["/usr/bin/python3 -m rpi_agent.server"]


def test_agent_unit_sets_only_variables_the_agent_reads() -> None:
    """The unit sets the LED pin but no switch pin (the design has none), and every agent variable it sets is read."""
    env: dict[str, str] = unit_environment(parse_unit(AGENT_UNIT))
    assert env["RPI_AGENT_LED_PIN"] == "17"
    assert "RPI_AGENT_BUTTON_PIN" not in env
    server_source: str = (REPO_ROOT / "src" / "ac_control" / "rpi_agent" / "server.py").read_text(encoding="utf-8")
    agent_variables: list[str] = sorted(name for name in env if name.startswith("RPI_AGENT_"))
    assert agent_variables == [
        "RPI_AGENT_BAUD",
        "RPI_AGENT_HOST",
        "RPI_AGENT_LED_PIN",
        "RPI_AGENT_PORT",
        "RPI_AGENT_SERIAL",
    ]
    for name in agent_variables:
        assert f'os.environ.get("{name}"' in server_source, name
    assert "BUTTON" not in server_source


def run_agent_with_unit_environment(extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run `python -m ac_control.rpi_agent.server --print-dir` with the agent unit's environment plus `extra`.

    Args:
        extra: Variables a drop-in would add or override.

    Returns:
        The completed process.

    """
    env: dict[str, str] = {
        **unit_environment(parse_unit(AGENT_UNIT)),
        **extra,
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return subprocess.run(  # nosec B603
        [sys.executable, "-m", "ac_control.rpi_agent.server", "--print-dir"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


# The serial speed's settings file and the builder's commands, word for word as every document gives them.
SPEED_FILE: str = "/etc/default/ac-rpi-agent"
SPEED_9600_COMMAND: str = (
    "ssh -t pi@<pi> 'echo RPI_AGENT_BAUD=9600 | sudo tee /etc/default/ac-rpi-agent && sudo systemctl restart "
    "ac-rpi-agent.service'"
)
SPEED_HEALTH_COMMAND: str = "curl http://<pi>:8081/api/health"
SPEED_2400_COMMAND: str = (
    "ssh -t pi@<pi> 'sudo rm /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'"
)


def read_environment_file(path: Path) -> dict[str, str]:
    """Read a file the way systemd reads an `EnvironmentFile=` (one `NAME=value` per line, `#` comments, blank lines).

    Args:
        path: The file.

    Returns:
        Variable name to value.

    """
    env: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line: str = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        name, _, value = line.partition("=")
        env[name.strip()] = value.strip().strip('"')
    return env


def run_speed_command(command: str, root: Path) -> list[str]:
    """Run the remote part of one of the builder's speed commands with stub `sudo` and `systemctl`.

    Args:
        command: The command as the unit file gives it, `ssh -t pi@<pi> '...'`.
        root: Scratch directory: stands in for `/` and holds the stubs and the call log.

    Returns:
        The `systemctl` calls, one per line of the log.

    """
    argv: list[str] = shlex.split(command)
    assert argv[:3] == ["ssh", "-t", "pi@<pi>"] and len(argv) == 4, argv
    remote: str = argv[3].replace(SPEED_FILE, str(root / SPEED_FILE.lstrip("/")))
    bin_dir: Path = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    write_script(bin_dir / "sudo", 'exec "$@"\n')
    write_script(bin_dir / "systemctl", 'echo "$*" >> "$STUB_LOG"\n')
    log: Path = root / "systemctl.log"
    log.touch()
    env: dict[str, str] = clean_env(PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}")
    env["STUB_LOG"] = str(log)
    result: subprocess.CompletedProcess[str] = subprocess.run(  # nosec B603
        ["/bin/sh", "-c", remote], env=env, capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    return log.read_text(encoding="utf-8").splitlines()


def test_agent_unit_sets_the_serial_speed_and_says_how_to_change_it() -> None:
    """The unit sets RPI_AGENT_BAUD=2400, then reads the optional settings file after every Environment= line."""
    unit: UnitFile = parse_unit(AGENT_UNIT)
    assert unit_environment(unit)["RPI_AGENT_BAUD"] == "2400"
    assert unit_values(unit, "Service", "EnvironmentFile") == [f"-{SPEED_FILE}"]
    keys: list[str] = [key for key, _ in unit["Service"]]
    last_environment: int = max(index for index, key in enumerate(keys) if key == "Environment")
    assert keys.index("EnvironmentFile") > last_environment
    lines: list[str] = AGENT_UNIT.read_text(encoding="utf-8").splitlines()
    # Each command on a comment line of its own, so that it can be copied as it is.
    for command in (SPEED_9600_COMMAND, SPEED_HEALTH_COMMAND, SPEED_2400_COMMAND):
        assert f"#   {command}" in lines, command
    text: str = " ".join(line.lstrip("#").strip() for line in lines if line.startswith("#"))
    for words in (
        "2400 or 9600 baud",
        "wait about 10 seconds",
        'shows "baudrate": 9600',
        "a re-flashed or replacement Pi starts at 2400 again",
        "blue on pin 8, green on pin 10",
        "no daemon-reload, no drop-in",
        # The commands replace or remove the whole file, so it holds the speed only.
        "/etc/default/ac-rpi-agent holds this Pi's serial speed and nothing else: the 9600 command below replaces "
        "the whole file and the 2400 command removes it, so keep no other setting there.",
    ):
        assert words in text, words
    assert "Optional settings for this Pi" not in text
    # The drop-in route for the speed is no longer described (a drop-in for the allowed hosts still is).
    assert "RPI_AGENT_BAUD=9600" not in text.replace(SPEED_9600_COMMAND, "")


def test_the_speed_commands_write_and_remove_the_settings_file(tmp_path: Path) -> None:
    """The 9600 command writes the one line the agent reads and restarts it; the 2400 command removes the file."""
    settings: Path = tmp_path / SPEED_FILE.lstrip("/")
    settings.parent.mkdir(parents=True)
    calls: list[str] = run_speed_command(SPEED_9600_COMMAND, tmp_path)
    assert settings.read_text(encoding="utf-8") == "RPI_AGENT_BAUD=9600\n"
    assert read_environment_file(settings) == {"RPI_AGENT_BAUD": "9600"}
    assert calls == ["restart ac-rpi-agent.service"]
    calls = run_speed_command(SPEED_2400_COMMAND, tmp_path)
    assert not settings.exists()
    assert calls == ["restart ac-rpi-agent.service", "restart ac-rpi-agent.service"]


@pytest.mark.parametrize(
    ("file_text", "status", "speed"),
    [(None, 0, "2400"), ("RPI_AGENT_BAUD=9600\n", 0, "9600"), ("RPI_AGENT_BAUD=4800\n", 2, "4800")],
    ids=["no-file", "9600", "4800"],
)
def test_agent_accepts_the_unit_s_speed_and_the_settings_file_s(
    tmp_path: Path, file_text: str | None, status: int, speed: str
) -> None:
    """The file's settings override the unit's Environment= lines; a missing file leaves 2400; 4800 is refused.

    systemd.exec(5): settings from an `EnvironmentFile=` override those made with `Environment=`, and a name prefixed
    with "-" is skipped without an error when the file does not exist.
    """
    settings: Path = tmp_path / "ac-rpi-agent"
    extra: dict[str, str] = {}
    if file_text is not None:
        settings.write_text(file_text, encoding="utf-8")
        extra = read_environment_file(settings)
    assert {**unit_environment(parse_unit(AGENT_UNIT)), **extra}["RPI_AGENT_BAUD"] == speed
    result: subprocess.CompletedProcess[str] = run_agent_with_unit_environment(extra)
    assert result.returncode == status, result.stderr
    if status:
        assert "the CN105 serial speed must be 2400 or 9600 baud, not '4800'" in result.stderr
    else:
        assert result.stdout.strip().endswith("rpi_agent")


def test_nothing_in_the_deploy_scripts_writes_or_removes_the_settings_file() -> None:
    """The bootstrap script and the Makefiles never touch /etc/default/ac-rpi-agent outside their comments."""
    for path in (DEPLOY_DIR / "rpi-bootstrap.sh", REPO_ROOT / "Makefile", EXAMPLE_HOME / "Makefile"):
        code: list[str] = [
            line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
        ]
        assert not [line for line in code if "/etc/default" in line], path


def test_bootstrap_points_to_the_serial_speed_setting() -> None:
    """The bootstrap script's header names the speed, its settings file and the unit file that says how to set it."""
    header: str = (DEPLOY_DIR / "rpi-bootstrap.sh").read_text(encoding="utf-8").split("set -euo pipefail", 1)[0]
    text: str = " ".join(line.lstrip("#").strip() for line in header.splitlines())
    assert f"8E1 at 2400 baud, or 9600 with RPI_AGENT_BAUD in {SPEED_FILE}, which this script never writes or" in text
    assert "deploy/systemd/ac-rpi-agent.service" in text


def test_gitignore_keeps_out_tokens_and_tool_strays() -> None:
    """The token file, editors' strays, the strays Bambu Studio and Blender leave and coding agents' notes are ignored.

    The comment above the coding agents' notes says what they are in general words; the credential file has a block of
    its own; the files the superseded shell generator writes when it is run on its own are named, and say why.

    """
    text: str = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    entries: list[str] = [line.strip() for line in text.splitlines() if line.strip()]
    for entry in (".cf-token", "result.json", "*.blend1", ".env", "AGENTS.md", "CLAUDE.md", ".vscode/", "*.swp", "*~"):
        assert entry in entries, entry
    # The committed Blender files themselves stay tracked.
    assert "*.blend" not in entries
    assert (
        "\n# Local working notes for coding agents (kept locally, never committed)\nAGENTS.md\nCLAUDE.md\n.claude/\n\n"
        in text
    )
    assert "\n\n# Local credential files (never committed)\n.cf-token\n\n" in text
    assert (
        "\n\n# The earlier Pi-only shell, superseded by the case and not for printing: enclosure/generate_shell.py, "
        "which the case\n# scripts import for its helpers, still draws it into enclosure/output/ when it is run on its "
        "own.\n/enclosure/output/ac_control_*.stl\n/enclosure/output/ac_control_shell.blend\n" in text
    )


@pytest.mark.parametrize(
    ("path", "ignored"),
    [
        (".vscode/settings.json", True),
        ("src/ac_control/.cli.py.swp", True),
        ("README.md~", True),
        ("docs/hardware/cn105-wiring.md~", True),
        ("AGENTS.md", True),
        ("CLAUDE.md", True),
        (".claude/settings.local.json", True),
        (".cf-token", True),
        (".env", True),
        ("examples/ac-control-home/.env.example", False),
        ("enclosure/output/ac_control_base.stl", True),
        ("enclosure/output/ac_control_lid.stl", True),
        ("enclosure/output/ac_control_assembly.stl", True),
        ("enclosure/output/ac_control_shell.blend", True),
        ("enclosure/output/case/ac_control_case.3mf", False),
        ("enclosure/output/case/case_base.stl", False),
        ("enclosure/output/case/case_lid.stl", False),
        ("enclosure/output/case/case-assembled.jpg", False),
        ("enclosure/output/case/case-plate.jpg", False),
        ("enclosure/output/case/case.blend", False),
        ("README.md", False),
        (".gitattributes", False),
    ],
)
def test_git_keeps_out_strays_agent_notes_and_credentials(tmp_path: Path, path: str, ignored: bool) -> None:
    """Git, given only a copy of `.gitignore`, keeps each stray out and each repository file in.

    Args:
        tmp_path: Folder for the scratch repository.
        path: Path relative to the repository's top folder.
        ignored: Whether `.gitignore` keeps it out.

    """
    run_git(tmp_path, "init", "-q", "--template=")
    shutil.copyfile(REPO_ROOT / ".gitignore", tmp_path / ".gitignore")
    answer: bytes = run_git(tmp_path, "check-ignore", "-q", "--no-index", path, codes=(0 if ignored else 1,))
    assert answer == b""


def test_gitignore_keeps_private_printouts_of_web_pages_out() -> None:
    """Copies of other people's web pages kept in `docs/datasheets/` or `docs/references/` never reach the repository.

    The patterns are anchored at the top folder. All of `docs/datasheets/` is left out, and everything in
    `docs/references/` but its `code/` folder (other projects' code, which stays tracked), whatever its name or type.
    The comment above them says so, in plain words.

    """
    text: str = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    entries: list[str] = [line.strip() for line in text.splitlines() if line.strip()]
    for entry in ("/docs/datasheets/", "/docs/references/*", "!/docs/references/code/"):
        assert entry in entries, entry
    assert [entry for entry in entries if "references" in entry and not entry.startswith("#")] == [
        "/docs/references/*",
        "!/docs/references/code/",
    ]
    assert (
        "# Copies of other people's web pages (write-ups, distributor product pages) that someone keeps for their own\n"
        "# reference. They are not this project's to redistribute, so they never go into the repository: the "
        'documents link\n# the original pages instead (docs/README.md, "Sources"). Git leaves out everything in '
        "docs/datasheets/, and\n# everything in docs/references/ except the code/ folder: a PDF, a saved web page "
        "with its _files folder, a\n# screenshot, whatever its name or type.\n/docs/datasheets/\n/docs/references/*\n"
        "!/docs/references/code/\n" in text
    )


def run_git(folder: Path, *args: str, stdin: bytes = b"", codes: tuple[int, ...] = (0,)) -> bytes:
    """Run git in a folder with none of the caller's or the system's settings, ignore files or attribute files.

    Without git the test is skipped on a workstation, but fails where the `CI` variable is set (GitHub sets it on
    every runner), so that a runner without git cannot turn the checks that need it into quiet skips.

    Args:
        folder: Folder to run in.
        *args: Git arguments.
        stdin: Bytes for git's standard input.
        codes: Exit codes that count as success.

    Returns:
        Git's standard output.

    """
    if shutil.which("git") is None:
        if os.environ.get("CI"):
            pytest.fail("git is not installed, and CI needs it for this test")
        pytest.skip("git is not installed")
    env: dict[str, str] = clean_env(HOME=str(folder), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    config: list[str] = [
        *("-c", "user.name=CI", "-c", "user.email=ci@localhost", "-c", "commit.gpgsign=false"),
        *("-c", f"core.attributesFile={os.devnull}", "-c", f"core.excludesFile={os.devnull}"),
        *("-c", "core.ignoreCase=false"),
    ]
    result: subprocess.CompletedProcess[bytes] = subprocess.run(  # nosec B603 B607
        ["git", *config, *args], cwd=folder, env=env, input=stdin, capture_output=True, check=False, timeout=30
    )
    assert result.returncode in codes, f"git {' '.join(args)}: {result.stderr.decode('utf-8', 'replace')}"
    return result.stdout


@pytest.mark.parametrize(
    ("ci", "outcome", "message"),
    [
        ("true", pytest.fail.Exception, "git is not installed, and CI needs it for this test"),
        (None, pytest.skip.Exception, "git is not installed"),
    ],
    ids=["ci", "workstation"],
)
def test_a_missing_git_fails_in_ci_and_skips_elsewhere(
    ci: str | None, outcome: type[BaseException], message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without git on the path, the tests that need it fail where `CI` is set and are skipped elsewhere.

    Args:
        ci: The value of the `CI` variable, or None when it is not set.
        outcome: What the test that needs git ends with: a failure or a skip.
        message: The reason it gives.
        tmp_path: Folder git would run in.
        monkeypatch: Hides git and sets or clears `CI`.

    """
    monkeypatch.setattr(shutil, "which", lambda *_args, **_kwargs: None)
    if ci is None:
        monkeypatch.delenv("CI", raising=False)
    else:
        monkeypatch.setenv("CI", ci)
    # Catch every outcome here, so that a skip where a failure is expected cannot end this test as a skip.
    with pytest.raises(BaseException) as raised:
        run_git(tmp_path, "status")
    assert type(raised.value) is outcome
    assert str(raised.value) == message


# The rules of `.gitattributes`, in order: text files keep LF line ends wherever they are checked out, binary files are
# never converted or diffed as text, and the data recorded by running SwiCago's library is collapsed in diffs.
GITATTRIBUTES_RULES: list[tuple[str, str]] = [
    ("*", "text=auto eol=lf"),
    ("*.pdf", "binary"),
    ("*.stl", "binary"),
    ("*.3mf", "binary"),
    ("*.blend", "binary"),
    ("*.jpg", "binary"),
    ("tests/data/swicago/*.txt", "linguist-generated"),
]
# Committed files that a checkout with `core.autocrlf=true` (Git for Windows' default) would change without the rules,
# and that tests compare byte for byte or the Pi runs as they are.
LINE_END_SENSITIVE_FILES: tuple[str, ...] = (
    "docs/hardware/ac-control-soldering-and-setup-guide.pdf",
    "docs/bom/bill-of-materials.pdf",
    "docs/bom/bill-of-materials.csv",
    "docs/bom/materials.csv",
    "deploy/rpi-bootstrap.sh",
)
# What a working copy holds beside the repository's own files; the walk below does not enter these folders.
NOT_REPOSITORY_FOLDERS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        ".claude",
        "dist",
        "build",
        "htmlcov",
        "logs",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".ota-prev",
        ".idea",
        ".vscode",
    }
)
# The two places `.gitignore` keeps for private copies of other people's web pages. The walk does not enter either;
# it walks `docs/references/code/`, which is tracked, on its own.
PRIVATE_FOLDERS: frozenset[str] = frozenset({"docs/datasheets", "docs/references"})
KEPT_REFERENCE_CODE: str = "docs/references/code"


def gitattributes_rules() -> list[tuple[str, str]]:
    """Read the pattern lines of `.gitattributes`.

    Returns:
        Each line that is not blank or a comment, as its pattern and its attributes joined by single spaces.

    """
    rules: list[tuple[str, str]] = []
    for line in (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines():
        words: list[str] = line.split()
        if words and not words[0].startswith("#"):
            rules.append((words[0], " ".join(words[1:])))
    return rules


def _walk_files(top: str) -> list[str]:
    """List the files under one folder of the checkout, outside the folders a working copy adds and the private places.

    Args:
        top: Folder relative to the repository's top folder (`.` for the top folder itself).

    Returns:
        Each regular file's path relative to the repository's top folder, in sorted order within each folder.

    """
    found: list[str] = []
    for folder, dirs, files in os.walk(REPO_ROOT / top):
        relative: str = Path(folder).relative_to(REPO_ROOT).as_posix()
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in NOT_REPOSITORY_FOLDERS
            and not name.endswith(".egg-info")
            and posixpath.normpath(posixpath.join(relative, name)) not in PRIVATE_FOLDERS
        )
        found.extend(
            posixpath.normpath(posixpath.join(relative, name))
            for name in sorted(files)
            if not (Path(folder) / name).is_symlink()
        )
    return found


def repository_files(scratch: Path) -> list[str]:
    """List the checkout's files that git would track: those that the repository's `.gitignore` files do not keep out.

    Git judges the paths in a scratch repository that holds only copies of the `.gitignore` files, so neither the
    caller's settings nor whether this checkout is a git work tree changes the answer.

    Args:
        scratch: An empty folder for the scratch repository.

    Returns:
        The paths relative to the repository's top folder.

    """
    candidates: list[str] = _walk_files(".") + _walk_files(KEPT_REFERENCE_CODE)
    run_git(scratch, "init", "-q", "--template=")
    for name in candidates:
        if posixpath.basename(name) == ".gitignore":
            (scratch / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO_ROOT / name, scratch / name)
    answer: bytes = run_git(
        scratch,
        "check-ignore",
        "--no-index",
        "-z",
        "--stdin",
        stdin="".join(f"{name}\0" for name in candidates).encode("utf-8"),
        codes=(0, 1),
    )
    ignored: set[str] = {name for name in answer.decode("utf-8").split("\0") if name}
    return [name for name in candidates if name not in ignored]


def is_binary(data: bytes) -> bool:
    """Say whether a file's bytes are not plain LF text: a NUL or carriage-return byte, or bytes that are not UTF-8.

    Args:
        data: The file's bytes.

    Returns:
        True for a file that Git must store and check out as it is.

    """
    if b"\x00" in data or b"\r" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def matching_patterns(name: str, patterns: list[str]) -> list[str]:
    """Return the patterns that match a file, as Git matches a pattern without a slash: against the file's name.

    Args:
        name: Path relative to the repository's top folder.
        patterns: Patterns without a slash, such as `*.pdf`.

    Returns:
        The patterns that match, in order.

    """
    return [pattern for pattern in patterns if fnmatchcase(posixpath.basename(name), pattern)]


def test_gitattributes_keeps_line_ends_and_marks_the_binary_files() -> None:
    """Text files are LF everywhere, the PDFs, meshes, projects, scenes and pictures are binary, the data is generated.

    ReportLab writes the two PDFs as ASCII85 text, so without the binary rule Git would treat them as text. The comment
    above the binary rules says that, and not that Git would convert their line ends at checkout: with the first rule
    in place it would not.

    """
    assert gitattributes_rules() == GITATTRIBUTES_RULES
    text: str = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert (
        "\n# Binary files are stored and checked out as they are. ReportLab writes the two PDFs as ASCII85 text, so "
        "without this\n# rule Git would treat them as text: it would show text diffs, merge them line by line and "
        "change line ends on commit.\n*.pdf binary\n" in text
    )
    assert "convert their line ends" not in text


def test_every_binary_file_of_the_repository_has_a_binary_rule(tmp_path: Path) -> None:
    """Each file whose bytes are not plain LF text has a suffix that `.gitattributes` marks binary, and back.

    Args:
        tmp_path: Folder for the scratch repository that judges what `.gitignore` keeps out.

    """
    patterns: list[str] = [pattern for pattern, attributes in gitattributes_rules() if attributes == "binary"]
    files: list[str] = repository_files(tmp_path)
    assert len(files) > 100, "The walk found too few files: check REPO_ROOT and the folders it leaves out."
    binary: list[str] = [name for name in files if is_binary((REPO_ROOT / name).read_bytes())]
    text: list[str] = [name for name in files if name not in binary]
    assert {posixpath.splitext(name)[1] for name in binary} == {".pdf", ".stl", ".3mf", ".blend", ".jpg"}
    assert [name for name in binary if not matching_patterns(name, patterns)] == [], (
        "Add a binary rule to .gitattributes for these files."
    )
    assert [name for name in text if matching_patterns(name, patterns)] == [], (
        "A binary rule in .gitattributes would hide these text files' diffs."
    )
    assert [
        pattern for pattern in patterns if not any(pattern in matching_patterns(name, patterns) for name in binary)
    ] == [], "These binary rules in .gitattributes match no file."


def test_the_top_level_gitattributes_is_the_only_one(tmp_path: Path) -> None:
    """No folder of the repository has a `.gitattributes` of its own, which could override the top-level rules.

    The tests here read the top-level file only. A `deploy/.gitattributes` with `*.sh eol=crlf`, for example, would
    give every fresh clone a bootstrap script with CRLF line ends, and they would not see it.

    Args:
        tmp_path: Folder for the scratch repository that judges what `.gitignore` keeps out.

    """
    files: list[str] = repository_files(tmp_path)
    assert len(files) > 100, "The walk found too few files: check REPO_ROOT and the folders it leaves out."
    assert [name for name in files if posixpath.basename(name) == ".gitattributes"] == [".gitattributes"]


def test_a_windows_checkout_keeps_the_committed_files_byte_for_byte(tmp_path: Path) -> None:
    """A clone with `core.autocrlf=true` keeps both PDFs, both CSV files and the bootstrap script as committed.

    The same clone without `.gitattributes` gives the text files CRLF line ends, which shows the check means something.

    Args:
        tmp_path: Folder for the scratch repositories and their clones.

    """
    changed: dict[str, list[str]] = {}
    for name in ("with-rules", "without-rules"):
        source: Path = tmp_path / name
        source.mkdir()
        run_git(source, "init", "-q", "--template=")
        for path in LINE_END_SENSITIVE_FILES:
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO_ROOT / path, source / path)
        if name == "with-rules":
            shutil.copyfile(REPO_ROOT / ".gitattributes", source / ".gitattributes")
        run_git(source, "add", "-A")
        run_git(source, "commit", "-q", "-m", "Committed files")
        clone: Path = tmp_path / f"{name}-clone"
        run_git(tmp_path, "-c", "core.autocrlf=true", "clone", "-q", str(source), str(clone))
        changed[name] = [
            path for path in LINE_END_SENSITIVE_FILES if (clone / path).read_bytes() != (REPO_ROOT / path).read_bytes()
        ]
    assert changed["with-rules"] == []
    assert {"docs/bom/bill-of-materials.csv", "docs/bom/materials.csv", "deploy/rpi-bootstrap.sh"} <= set(
        changed["without-rules"]
    )


def test_agent_unit_sandbox_leaves_what_the_agent_needs() -> None:
    """The agent unit is sandboxed without blocking serial, GPIO, OTA writes or restarts."""
    unit: UnitFile = parse_unit(AGENT_UNIT)
    service: dict[str, str] = dict(unit["Service"])
    expected: dict[str, str] = {
        "User": "pi",
        "NoNewPrivileges": "yes",
        "ProtectSystem": "strict",
        "ProtectHome": "yes",
        "PrivateTmp": "yes",
        "Restart": "always",
    }
    for key, value in expected.items():
        assert service.get(key) == value, key
    # OTA writes the modules and .ota-prev into the agent directory; everything else stays read-only.
    assert unit_values(unit, "Service", "ReadWritePaths") == ["/opt/ac-control/rpi_agent"]
    # /dev/serial0, /dev/gpiochip* and the sysfs GPIO fallback must stay reachable.
    for key in ("PrivateDevices", "DevicePolicy", "ProtectKernelTunables"):
        assert key not in service, key


def test_ota_restore_copies_backup_when_import_fails(tmp_path: Path) -> None:
    """An agent that no longer imports gets the files saved in .ota-prev back."""
    agent: Path = make_agent_tree(
        tmp_path,
        {"__init__.py": '"""Agent."""\n', "server.py": "import module_missing_on_this_python\n"},
        {"__init__.py": '"""Agent."""\n', "server.py": 'VERSION = "previous"\n'},
    )
    result: subprocess.CompletedProcess[str] = run_ota_restore_step(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (agent / "server.py").read_text(encoding="utf-8") == 'VERSION = "previous"\n'
    assert "restoring" in result.stderr


def test_ota_restore_leaves_importable_agent_alone(tmp_path: Path) -> None:
    """A working agent is never replaced by its backup."""
    agent: Path = make_agent_tree(
        tmp_path,
        {"__init__.py": '"""Agent."""\n', "server.py": 'VERSION = "current"\n'},
        {"__init__.py": '"""Agent."""\n', "server.py": 'VERSION = "previous"\n'},
    )
    result: subprocess.CompletedProcess[str] = run_ota_restore_step(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (agent / "server.py").read_text(encoding="utf-8") == 'VERSION = "current"\n'


@pytest.mark.parametrize("backup", [None, {}], ids=["no-backup-dir", "empty-backup-dir"])
def test_ota_restore_never_blocks_start_without_backup(tmp_path: Path, backup: dict[str, str] | None) -> None:
    """With nothing to restore the step succeeds and changes nothing."""
    agent: Path = make_agent_tree(
        tmp_path, {"__init__.py": '"""Agent."""\n', "server.py": "import module_missing_on_this_python\n"}, backup
    )
    result: subprocess.CompletedProcess[str] = run_ota_restore_step(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (agent / "server.py").read_text(encoding="utf-8") == "import module_missing_on_this_python\n"


def test_ota_restore_accepts_the_real_agent_modules(tmp_path: Path) -> None:
    """The real agent package imports standalone, so the check does not roll it back."""
    source_dir: Path = REPO_ROOT / "src" / "ac_control" / "rpi_agent"
    modules: dict[str, str] = {path.name: path.read_text(encoding="utf-8") for path in source_dir.glob("*.py")}
    agent: Path = make_agent_tree(tmp_path, modules, {"server.py": 'VERSION = "previous"\n'})
    result: subprocess.CompletedProcess[str] = run_ota_restore_step(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (agent / "server.py").read_text(encoding="utf-8") == modules["server.py"]


class WatchdogHarness:
    """Runs the Wi-Fi watchdog's ExecStart with stub ip, ping, nmcli, logger and sleep commands."""

    def __init__(self, tmp_path: Path) -> None:
        """Create the stub commands and default network state.

        Args:
            tmp_path: Scratch directory for stubs, state and the failure counter.

        """
        self.state: Path = tmp_path / "state"
        self.bin_dir: Path = tmp_path / "bin"
        self.run_dir: Path = tmp_path / "run"
        for directory in (self.state, self.bin_dir, self.run_dir):
            directory.mkdir()
        write_script(
            self.bin_dir / "ip",
            'echo "ip $*" >> "$STUB_STATE/calls"\n'
            'case "$*" in\n'
            '  "link show wlan0") exit "$(cat "$STUB_STATE/link_rc")" ;;\n'
            '  *"route show default dev wlan0"*) cat "$STUB_STATE/wlan0_route" ;;\n'
            '  *"route show default"*) cat "$STUB_STATE/all_routes" ;;\n'
            '  "neigh show "*) cat "$STUB_STATE/neigh" ;;\n'
            '  "link set wlan0 "*) ;;\n'
            '  *) echo "unexpected: ip $*" >&2; exit 2 ;;\n'
            "esac\n",
        )
        write_script(
            self.bin_dir / "ping", 'echo "ping $*" >> "$STUB_STATE/calls"\nexit "$(cat "$STUB_STATE/ping_rc")"\n'
        )
        for name in ("nmcli", "logger", "sleep"):
            write_script(self.bin_dir / name, f'echo "{name} $*" >> "$STUB_STATE/calls"\n')
        self.configure(link_ok=True, wlan0_route=GATEWAY_ROUTE, all_routes=GATEWAY_ROUTE, ping_ok=True, neigh="")
        values: list[str] = unit_values(parse_unit(WATCHDOG_UNIT), "Service", "ExecStart")
        assert len(values) == 1
        _, argv = exec_argv(values[0])
        self.argv: list[str] = [arg.replace("/run/", f"{self.run_dir}/") for arg in argv]

    def configure(self, *, link_ok: bool, wlan0_route: str, all_routes: str, ping_ok: bool, neigh: str) -> None:
        """Set what the stub commands report.

        Args:
            link_ok: Whether `ip link show wlan0` finds the interface.
            wlan0_route: Output of `ip -4 route show default dev wlan0`.
            all_routes: Output of `ip route show default`.
            ping_ok: Whether ping gets replies.
            neigh: Output of `ip neigh show <gateway> dev wlan0`.

        """
        (self.state / "link_rc").write_text("0" if link_ok else "1", encoding="utf-8")
        (self.state / "wlan0_route").write_text(wlan0_route, encoding="utf-8")
        (self.state / "all_routes").write_text(all_routes, encoding="utf-8")
        (self.state / "ping_rc").write_text("0" if ping_ok else "1", encoding="utf-8")
        (self.state / "neigh").write_text(neigh, encoding="utf-8")

    def run(self) -> list[str]:
        """Run one watchdog check.

        Returns:
            The stub command calls made during this check.

        """
        calls: Path = self.state / "calls"
        calls.write_text("", encoding="utf-8")
        env: dict[str, str] = {"PATH": f"{self.bin_dir}:/usr/bin:/bin", "STUB_STATE": str(self.state)}
        result: subprocess.CompletedProcess[str] = subprocess.run(
            self.argv, env=env, capture_output=True, text=True, timeout=30, check=False
        )
        assert result.returncode == 0, result.stderr
        assert "unexpected" not in result.stderr, result.stderr
        return calls.read_text(encoding="utf-8").splitlines()

    def cycle_runs(self, count: int) -> list[int]:
        """Run `count` checks in a row.

        Args:
            count: Number of checks.

        Returns:
            The 1-based check numbers that restarted the radio.

        """
        return [number for number in range(1, count + 1) if "nmcli radio wifi off" in self.run()]


def test_watchdog_leaves_a_healthy_link_alone(tmp_path: Path) -> None:
    """A gateway that answers ping never triggers a radio restart."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    calls: list[str] = harness.run()
    assert any(call.startswith("ping") and call.endswith("192.168.1.1") for call in calls)
    assert harness.cycle_runs(5) == []


def test_watchdog_accepts_gateway_that_drops_ping_but_answers_arp(tmp_path: Path) -> None:
    """A gateway that ignores ICMP but is REACHABLE at layer 2 is a working link."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    harness.configure(
        link_ok=True,
        wlan0_route=GATEWAY_ROUTE,
        all_routes=GATEWAY_ROUTE,
        ping_ok=False,
        neigh="192.168.1.1 lladdr 02:00:00:00:00:01 REACHABLE\n",
    )
    assert harness.cycle_runs(6) == []


def test_watchdog_waits_for_three_failures_then_backs_off(tmp_path: Path) -> None:
    """A dead gateway restarts the radio on the third failed check, then every 15 checks."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    harness.configure(
        link_ok=True, wlan0_route=GATEWAY_ROUTE, all_routes=GATEWAY_ROUTE, ping_ok=False, neigh="192.168.1.1 FAILED\n"
    )
    assert harness.cycle_runs(33) == [3, 18, 33]


def test_watchdog_success_resets_the_failure_count(tmp_path: Path) -> None:
    """Two failures, a success and two more failures never restart the radio."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    for ping_ok in (False, False, True, False, False):
        harness.configure(
            link_ok=True, wlan0_route=GATEWAY_ROUTE, all_routes=GATEWAY_ROUTE, ping_ok=ping_ok, neigh="FAILED\n"
        )
        assert "nmcli radio wifi off" not in harness.run()


def test_watchdog_checks_only_the_wlan0_route(tmp_path: Path) -> None:
    """A default route on another interface is never pinged in place of the Wi-Fi gateway."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    harness.configure(
        link_ok=True,
        wlan0_route="",
        all_routes="default via 10.0.0.1 dev usb0 proto dhcp metric 100\n",
        ping_ok=True,
        neigh="",
    )
    calls: list[str] = harness.run()
    assert not any(call.startswith("ping") for call in calls)
    assert harness.cycle_runs(2) == [2]


def test_watchdog_ignores_a_corrupt_failure_count(tmp_path: Path) -> None:
    """A garbage counter file counts as zero failures."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    harness.configure(link_ok=True, wlan0_route="", all_routes="", ping_ok=False, neigh="")
    (harness.run_dir / "ac-wifi-watchdog.failures").write_text("abc\n", encoding="utf-8")
    assert "nmcli radio wifi off" not in harness.run()
    assert (harness.run_dir / "ac-wifi-watchdog.failures").read_text(encoding="utf-8").strip() == "1"


def test_watchdog_does_nothing_without_wlan0(tmp_path: Path) -> None:
    """A Pi without wlan0 has nothing to restart."""
    harness: WatchdogHarness = WatchdogHarness(tmp_path)
    harness.configure(link_ok=False, wlan0_route="", all_routes="", ping_ok=False, neigh="")
    assert harness.cycle_runs(4) == []


def cmdline_sed_expression() -> str:
    """Extract the sed program that rpi-bootstrap.sh applies to cmdline.txt.

    Returns:
        The sed script between the single quotes.

    """
    text: str = (DEPLOY_DIR / "rpi-bootstrap.sh").read_text(encoding="utf-8")
    match: re.Match[str] | None = re.search(r"""^sed -i -E '([^']+)' "\$CMDLINE_TXT"$""", text, re.MULTILINE)
    assert match is not None
    return match.group(1)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("console=serial0,115200 console=tty1 root=PARTUUID=1-02 rootwait", "console=tty1 root=PARTUUID=1-02 rootwait"),
        ("console=ttyAMA0,115200n8 console=tty1 root=x", "console=tty1 root=x"),
        ("console=serial0 console=tty1 root=x", "console=tty1 root=x"),
        ("console=tty1 root=x console=ttyS0,115200", "console=tty1 root=x"),
        ("root=x console=serial1,9600 quiet", "root=x quiet"),
        ("console=tty1 root=x quiet", "console=tty1 root=x quiet"),
    ],
)
def test_bootstrap_removes_every_serial_console(before: str, after: str) -> None:
    """The cmdline.txt edit removes serial consoles in every form and is idempotent."""
    expression: str = cmdline_sed_expression()
    once: str = subprocess.run(
        ["sed", "-E", expression], input=before + "\n", capture_output=True, text=True, check=True, timeout=10
    ).stdout
    assert once == after + "\n"
    twice: str = subprocess.run(
        ["sed", "-E", expression], input=once, capture_output=True, text=True, check=True, timeout=10
    ).stdout
    assert twice == once


class BootstrapHarness:
    """Runs the real rpi-bootstrap.sh, top to bottom, against a scratch boot partition.

    The copy that runs differs from deploy/rpi-bootstrap.sh in two ways only: its absolute /boot, /etc and /opt
    paths point into a scratch root, and its root check passes. apt-get, systemctl, usermod, install, chmod, sudo
    and id are stubs that log their calls. A wrapper hands GNU sed's `-i` to BSD sed as `-i ''` where the system
    sed is BSD sed (macOS); GNU sed runs unchanged.
    """

    def __init__(self, tmp_path: Path, config: str, cmdline: str) -> None:
        """Create the scratch Pi, the script copy and the stubs.

        Args:
            tmp_path: Scratch directory.
            config: Initial config.txt contents, written byte for byte.
            cmdline: Initial cmdline.txt contents, written byte for byte.

        """
        self.root: Path = tmp_path.resolve() / "pi"
        boot: Path = self.root / "boot" / "firmware"
        boot.mkdir(parents=True)
        (self.root / "etc" / "sudoers.d").mkdir(parents=True)
        self.config_txt: Path = boot / "config.txt"
        self.cmdline_txt: Path = boot / "cmdline.txt"
        self.config_txt.write_bytes(config.encode())
        self.cmdline_txt.write_bytes(cmdline.encode())
        self.setup: Path = tmp_path.resolve() / "setup"
        (self.setup / "deploy").mkdir(parents=True)
        make_source_agent(self.setup / "rpi_agent")
        text: str = (DEPLOY_DIR / "rpi-bootstrap.sh").read_text(encoding="utf-8")
        text = replaced_once(text, "(( EUID != 0 ))", "(( 0 != 0 ))")
        text = re.sub(r"(?<![\w.-])/(?=(?:boot|etc|opt)\b)", f"{self.root}/", text)
        assert f'BOOT_DIR="{self.root}/boot/firmware"' in text
        assert f"> {self.root}/etc/sudoers.d/ac-rpi-agent" in text
        self.script: Path = self.setup / "deploy" / "rpi-bootstrap.sh"
        self.script.write_text(text, encoding="utf-8")
        self.bin_dir: Path = tmp_path / "bin"
        self.bin_dir.mkdir()
        for name in ("apt-get", "systemctl", "usermod", "install", "chmod", "sudo"):
            write_script(self.bin_dir / name, f'echo "{name} $*" >> "$STUB_LOG"\n')
        write_script(
            self.bin_dir / "id",
            'echo "id $*" >> "$STUB_LOG"\ncase "$*" in\n  pi) ;;\n  "-gn pi") echo pi ;;\n  *) exit 1 ;;\nesac\n',
        )
        real_sed: str | None = shutil.which("sed")
        assert real_sed is not None
        write_script(
            self.bin_dir / "sed",
            f'if [ "$1" = -i ] && ! "{real_sed}" --version >/dev/null 2>&1; then\n'
            f'  shift\n  exec "{real_sed}" -i "" "$@"\nfi\nexec "{real_sed}" "$@"\n',
        )
        self.log: Path = tmp_path / "calls.log"

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        """Run the script once with only PATH, the stub log and `env` in its environment.

        Args:
            **env: Extra environment variables, such as AC_PI_ALL_CORES.

        Returns:
            The completed process.

        """
        self.log.write_text("", encoding="utf-8")
        environment: dict[str, str] = {
            "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "STUB_LOG": str(self.log),
            **env,
        }
        return subprocess.run(
            ["bash", str(self.script)], env=environment, capture_output=True, text=True, timeout=60, check=False
        )

    def config(self) -> str:
        """Return config.txt as it is now.

        Returns:
            The file's text, line endings included.

        """
        return self.config_txt.read_bytes().decode()

    def cmdline(self) -> str:
        """Return cmdline.txt as it is now.

        Returns:
            The file's text, line endings included.

        """
        return self.cmdline_txt.read_bytes().decode()

    def calls(self) -> list[str]:
        """Return the stub calls of the last run.

        Returns:
            One entry per call.

        """
        return self.log.read_text(encoding="utf-8").splitlines()

    def run_twice(self, **env: str) -> subprocess.CompletedProcess[str]:
        """Run the script twice and check that the second run changes neither boot file.

        Args:
            **env: Extra environment variables, such as AC_PI_ALL_CORES.

        Returns:
            The first run.

        """
        first: subprocess.CompletedProcess[str] = self.run(**env)
        assert first.returncode == 0, first.stderr
        config, cmdline = self.config(), self.cmdline()
        second: subprocess.CompletedProcess[str] = self.run(**env)
        assert second.returncode == 0, second.stderr
        assert (self.config(), self.cmdline()) == (config, cmdline)
        return first

    def expected_calls(self) -> list[str]:
        """List the stub calls a successful run makes, unchanged by the low-power steps.

        Returns:
            The calls in order.

        """
        agent: Path = self.setup / "rpi_agent"
        systemd: Path = self.setup / "deploy" / "systemd"
        return [
            "id pi",
            "systemctl disable hciuart.service serial-getty@ttyAMA0.service serial-getty@ttyS0.service",
            "apt-get update -qq",
            "apt-get install -y -qq python3-serial python3-gpiozero rsync",
            "usermod -aG dialout,gpio pi",
            f"chmod 0440 {self.root}/etc/sudoers.d/ac-rpi-agent",
            f"install -d -o root -g root -m 0755 {self.root}/opt/ac-control",
            "id -gn pi",
            f"install -d -o pi -g pi -m 0755 {self.root}/opt/ac-control/rpi_agent",
            f"sudo -u pi install -m 0644 {agent}/__init__.py {agent}/server.py {self.root}/opt/ac-control/rpi_agent/",
            f"install -o root -g root -m 0644 {systemd}/ac-rpi-agent.service {systemd}/ac-wifi-watchdog.service"
            f" {systemd}/ac-wifi-watchdog.timer {self.root}/etc/systemd/system/",
            "systemctl daemon-reload",
            "systemctl enable ac-rpi-agent.service ac-wifi-watchdog.timer",
        ]


def replaced_once(text: str, old: str, new: str) -> str:
    """Replace the single occurrence of `old` in `text`.

    Args:
        text: Text to edit.
        old: Substring that must occur exactly once.
        new: Replacement.

    Returns:
        The edited text.

    """
    assert text.count(old) == 1, old
    return text.replace(old, new)


# A stock-style Raspberry Pi OS Lite (Bookworm) config.txt: the three power options at the top in their shipped
# state, overlays, and model sections that end in [all].
STOCK_CONFIG: str = """\
# For more options and information see
# http://rptl.io/configtxt
# Some settings may impact device functionality. See link above for details

# Uncomment some or all of these to enable the optional hardware interfaces
#dtparam=i2c_arm=on
#dtparam=i2s=on
#dtparam=spi=on

# Enable audio (loads snd_bcm2835)
dtparam=audio=on

# Additional overlays and parameters are documented
# /boot/firmware/overlays/README

# Automatically load overlays for detected cameras
camera_auto_detect=1

# Automatically load overlays for detected DSI displays
display_auto_detect=1

# Automatically load initramfs files, if found
auto_initramfs=1

# Enable DRM VC4 V3D driver
dtoverlay=vc4-kms-v3d
max_framebuffers=2

# Don't have the firmware create an initial video= setting in cmdline.txt.
# Use the kernel's default instead.
disable_fw_kms_setup=1

# Run in 64-bit mode
arm_64bit=1

# Disable compensation for displays with overscan
disable_overscan=1

# Run as fast as firmware / board allows
arm_boost=1

[cm4]
# Enable host mode on the 2711 built-in XHCI USB controller.
# This line should be removed if the legacy DWC2 controller is required
# (e.g. for USB device mode) or if USB support is not required.
otg_mode=1

[cm5]
dtoverlay=dwc2,dr_mode=host

[all]
"""
STOCK_CMDLINE: str = (
    "console=serial0,115200 console=tty1 root=PARTUUID=4e639091-02 rootfstype=ext4 fsck.repair=yes rootwait"
    " cfg80211.ieee80211_regdom=US\n"
)
UART_LINES: str = "enable_uart=1\ndtoverlay=disable-bt\n"
POWER_LINES: str = "dtparam=audio=off\ncamera_auto_detect=0\ndisplay_auto_detect=0\n"
# The stock config.txt after the script: the three power options rewritten in place, the UART lines appended.
SET_UP_CONFIG: str = (
    replaced_once(
        replaced_once(
            replaced_once(STOCK_CONFIG, "\ndtparam=audio=on\n", "\ndtparam=audio=off\n"),
            "\ncamera_auto_detect=1\n",
            "\ncamera_auto_detect=0\n",
        ),
        "\ndisplay_auto_detect=1\n",
        "\ndisplay_auto_detect=0\n",
    )
    + UART_LINES
)
SET_UP_CMDLINE: str = "console=tty1 root=PARTUUID=4e639091-02 rootwait maxcpus=1\n"
ONE_CORE_DONE: str = (
    "[8/8] Setup complete. The Pi now runs on one CPU core to keep its draw low on the indoor unit's supply."
    " Reboot it once ('sudo reboot') for the one-core limit and the UART, audio, camera and display changes"
    " to take effect."
)
ALL_CORES_DONE: str = (
    "[8/8] Setup complete. AC_PI_ALL_CORES=1 was set, so no CPU core limit was added: power this Pi from its own"
    " supply, never from the indoor unit. Reboot it once ('sudo reboot') for the UART, audio, camera and display"
    " changes to take effect."
)


@pytest.mark.parametrize("env", [{}, {"AC_PI_ALL_CORES": "0"}, {"AC_PI_ALL_CORES": ""}], ids=["unset", "0", "empty"])
def test_bootstrap_sets_up_a_stock_pi_for_low_power(env: dict[str, str], tmp_path: Path) -> None:
    """A stock Bookworm Pi gets one core, no audio, camera or display detection, and the usual UART setup."""
    harness: BootstrapHarness = BootstrapHarness(tmp_path, STOCK_CONFIG, STOCK_CMDLINE)
    result: subprocess.CompletedProcess[str] = harness.run_twice(**env)
    assert harness.config() == SET_UP_CONFIG
    assert harness.cmdline() == (
        "console=tty1 root=PARTUUID=4e639091-02 rootfstype=ext4 fsck.repair=yes rootwait"
        " cfg80211.ieee80211_regdom=US maxcpus=1\n"
    )
    lines: list[str] = result.stdout.splitlines()
    assert (
        f"[3/8] Limiting Linux to one CPU core (maxcpus=1 in {harness.cmdline_txt}) to keep the Pi's draw low..."
        in lines
    )
    assert lines[-1] == ONE_CORE_DONE
    assert "AC_PI_ALL_CORES" not in result.stdout
    # Everything else the script did before the low-power steps is unchanged.
    assert (harness.root / "etc" / "sudoers.d" / "ac-rpi-agent").read_text(encoding="utf-8") == (
        "pi ALL=(root) NOPASSWD: /bin/systemctl restart ac-rpi-agent.service,"
        " /usr/bin/systemctl restart ac-rpi-agent.service\n"
    )
    assert harness.calls() == harness.expected_calls()


def test_bootstrap_leaves_a_set_up_pi_alone(tmp_path: Path) -> None:
    """Files that already have every setting come out byte for byte the same, and config.txt is not rewritten."""
    config: str = "# Set up earlier.\n" + POWER_LINES + UART_LINES
    harness: BootstrapHarness = BootstrapHarness(tmp_path, config, SET_UP_CMDLINE)
    inode: int = harness.config_txt.stat().st_ino
    result: subprocess.CompletedProcess[str] = harness.run_twice()
    assert (harness.config(), harness.cmdline()) == (config, SET_UP_CMDLINE)
    assert harness.config_txt.stat().st_ino == inode
    assert not list(harness.config_txt.parent.glob("*.ac-control-new"))
    assert result.stdout.splitlines()[-1] == ONE_CORE_DONE


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param("root=x rootwait\n", "root=x rootwait maxcpus=1\n", id="newline"),
        pytest.param("root=x rootwait", "root=x rootwait maxcpus=1", id="no-newline"),
        pytest.param("root=x rootwait  \n", "root=x rootwait maxcpus=1\n", id="trailing-spaces"),
        pytest.param("root=x rootwait\n\n", "root=x rootwait maxcpus=1\n\n", id="blank-second-line"),
        pytest.param("console=tty1 maxcpus=4 root=x rootwait\n", "console=tty1 root=x rootwait maxcpus=1\n", id="4"),
        pytest.param("root=x rootwait maxcpus=4", "root=x rootwait maxcpus=1", id="4-at-end-no-newline"),
        pytest.param("maxcpus=1 maxcpus=4 root=x\n", "root=x maxcpus=1\n", id="1-and-4"),
        pytest.param("console=tty1 maxcpus=1 root=x maxcpus=1\n", "console=tty1 root=x maxcpus=1\n", id="1-twice"),
        pytest.param("console=tty1 maxcpus=1 root=x rootwait\n", "console=tty1 maxcpus=1 root=x rootwait\n", id="set"),
        pytest.param("root=x rootwait maxcpus=1", "root=x rootwait maxcpus=1", id="set-no-newline"),
        pytest.param(
            "console=serial0,115200 console=tty1 root=x maxcpus=2\n", "console=tty1 root=x maxcpus=1\n", id="console"
        ),
    ],
)
def test_bootstrap_puts_maxcpus_1_on_the_cmdline_once(before: str, after: str, tmp_path: Path) -> None:
    """The single cmdline.txt line ends up with maxcpus=1 exactly once; a line that already has only it is kept."""
    config: str = POWER_LINES + UART_LINES
    harness: BootstrapHarness = BootstrapHarness(tmp_path, config, before)
    harness.run_twice()
    assert harness.cmdline() == after
    assert harness.config() == config


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(
            "dtparam=audio=on\ncamera_auto_detect=1\ndisplay_auto_detect=1\n" + UART_LINES,
            POWER_LINES + UART_LINES,
            id="other-values",
        ),
        pytest.param(
            "  dtparam=audio\ncamera_auto_detect=0\ncamera_auto_detect=1\ndisplay_auto_detect=1\ndtparam=audio=on\n"
            + UART_LINES,
            POWER_LINES + UART_LINES,
            id="no-value-spaces-and-duplicates",
        ),
        pytest.param(
            "#dtparam=audio=on\n# camera_auto_detect=1\n#display_auto_detect=1\n" + UART_LINES,
            "#dtparam=audio=on\n# camera_auto_detect=1\n#display_auto_detect=1\n"
            + UART_LINES
            + "dtoverlay=\n"
            + POWER_LINES,
            id="commented-out",
        ),
        pytest.param(
            "arm_boost=1\n",
            "arm_boost=1\n" + UART_LINES + "dtoverlay=\n" + POWER_LINES,
            id="absent-after-the-uart-lines",
        ),
        pytest.param(
            UART_LINES + "dtoverlay=\n",
            UART_LINES + "dtoverlay=\n" + POWER_LINES,
            id="absent-overlay-scope-already-ended",
        ),
        pytest.param(
            "dtparam=audio=on\n[pi4]\ndtparam=audio=on\ncamera_auto_detect=1\n[cm4]\notg_mode=1\n"
            "display_auto_detect=1\n[none]\ncamera_auto_detect=1\n[all]\n" + UART_LINES,
            "dtparam=audio=off\n[pi4]\n[cm4]\notg_mode=1\n[none]\n[all]\n"
            + UART_LINES
            + "camera_auto_detect=0\ndisplay_auto_detect=0\n",
            id="inside-model-sections",
        ),
        pytest.param(
            "[pi4]\narm_boost=1\n[ALL]\ndtparam=audio=on\ncamera_auto_detect=1\ndisplay_auto_detect=1\n" + UART_LINES,
            "[pi4]\narm_boost=1\n[ALL]\n" + POWER_LINES + UART_LINES,
            id="under-all",
        ),
        pytest.param(
            "dtparam=audio=on\ncamera_auto_detect=1\n" + UART_LINES + "[pi02]\ndisplay_auto_detect=1\n",
            "dtparam=audio=off\ncamera_auto_detect=0\n" + UART_LINES + "[pi02]\n[all]\ndisplay_auto_detect=0\n",
            id="file-ends-in-a-model-section",
        ),
        pytest.param(
            "dtparam=audio=on\r\ncamera_auto_detect=1\r\ndisplay_auto_detect=1\r\nenable_uart=1\r\n"
            "dtoverlay=disable-bt\r\n",
            "dtparam=audio=off\r\ncamera_auto_detect=0\r\ndisplay_auto_detect=0\r\nenable_uart=1\r\n"
            "dtoverlay=disable-bt\r\n",
            id="crlf",
        ),
        pytest.param(
            "dtparam=audio=on\ncamera_auto_detect=1\n" + UART_LINES + "display_auto_detect=1",
            POWER_LINES.replace("display_auto_detect=0\n", "") + UART_LINES + "display_auto_detect=0\n",
            id="no-final-newline",
        ),
        # Rewriting a parameter list would drop its other parameters; the appended line comes later and wins.
        pytest.param(
            "dtparam=audio=on,i2c_arm=on\n" + UART_LINES,
            "dtparam=audio=on,i2c_arm=on\n" + UART_LINES + "dtoverlay=\n" + POWER_LINES,
            id="parameter-list-kept",
        ),
    ],
)
def test_bootstrap_sets_each_power_option_once_for_every_model(before: str, after: str, tmp_path: Path) -> None:
    """Audio, camera and display detection are set once each where they apply to every Pi model."""
    harness: BootstrapHarness = BootstrapHarness(tmp_path, before, SET_UP_CMDLINE)
    harness.run_twice()
    assert harness.config() == after
    assert harness.cmdline() == SET_UP_CMDLINE


def test_bootstrap_opt_out_keeps_every_core(tmp_path: Path) -> None:
    """AC_PI_ALL_CORES=1 skips only the one-core limit and says so."""
    harness: BootstrapHarness = BootstrapHarness(tmp_path, STOCK_CONFIG, STOCK_CMDLINE)
    result: subprocess.CompletedProcess[str] = harness.run_twice(AC_PI_ALL_CORES="1")
    assert harness.cmdline() == (
        "console=tty1 root=PARTUUID=4e639091-02 rootfstype=ext4 fsck.repair=yes rootwait cfg80211.ieee80211_regdom=US\n"
    )
    assert harness.config() == SET_UP_CONFIG
    lines: list[str] = result.stdout.splitlines()
    assert (
        f"[3/8] Skipping the one-core limit in {harness.cmdline_txt}: AC_PI_ALL_CORES=1 is set,"
        " so every CPU core stays on."
    ) in lines
    assert lines[-1] == ALL_CORES_DONE
    assert "one CPU core" not in result.stdout
    assert "earlier run" not in result.stdout
    assert harness.calls() == harness.expected_calls()


def test_bootstrap_opt_out_reports_an_earlier_core_limit(tmp_path: Path) -> None:
    """The opt-out leaves a maxcpus= value from an earlier run in place and tells the user to delete it."""
    config: str = POWER_LINES + UART_LINES
    harness: BootstrapHarness = BootstrapHarness(tmp_path, config, SET_UP_CMDLINE)
    result: subprocess.CompletedProcess[str] = harness.run_twice(AC_PI_ALL_CORES="1")
    assert (harness.config(), harness.cmdline()) == (config, SET_UP_CMDLINE)
    assert (
        f"      {harness.cmdline_txt} already has maxcpus=1 from an earlier run. Delete it by hand to start every core."
    ) in result.stdout.splitlines()
    assert result.stdout.splitlines()[-1] == ALL_CORES_DONE


@pytest.mark.parametrize("value", ["yes", "true", "2", " 1"])
def test_bootstrap_refuses_an_unclear_opt_out(value: str, tmp_path: Path) -> None:
    """Any AC_PI_ALL_CORES value but 1, 0 or empty stops the script before it changes anything."""
    harness: BootstrapHarness = BootstrapHarness(tmp_path, STOCK_CONFIG, STOCK_CMDLINE)
    result: subprocess.CompletedProcess[str] = harness.run(AC_PI_ALL_CORES=value)
    assert result.returncode == 1
    assert "AC_PI_ALL_CORES must be 1" in result.stderr
    assert (harness.config(), harness.cmdline()) == (STOCK_CONFIG, STOCK_CMDLINE)
    assert harness.calls() == ["id pi"]


@pytest.mark.parametrize("path", WEBUI_UNITS, ids=["ac-control", "ac-control-home"])
def test_webui_unit_sandbox_keeps_the_home_directory_writable(path: Path) -> None:
    """The WebUI unit is sandboxed in ways `make start` (uv sync under $HOME) tolerates."""
    service: dict[str, str] = dict(parse_unit(path)["Service"])
    expected: dict[str, str] = {
        "NoNewPrivileges": "yes",
        "PrivateTmp": "yes",
        "ProtectSystem": "full",
        "RestrictSUIDSGID": "yes",
        "ProtectKernelTunables": "yes",
        "ProtectControlGroups": "yes",
        # Gunicorn's graceful timeout is 30 seconds.
        "TimeoutStopSec": "35",
    }
    for key, value in expected.items():
        assert service.get(key) == value, key
    # The checkout, its .venv, the uv cache and the SQLite database live in the user's home.
    assert "ProtectHome" not in service
    assert service["ExecStart"] == "/usr/bin/make start"


def test_webui_units_stay_aligned() -> None:
    """The public and home-repo WebUI units run the same service."""
    public, home = (parse_unit(path) for path in WEBUI_UNITS)
    assert public["Service"] == home["Service"]
    assert public["Install"] == home["Install"]


def stub_bin(tmp_path: Path) -> Path:
    """Create stub uv, sudo, ssh, mktemp and rsync commands that log their calls.

    The rsync stub maps `host:/path` to `$STUB_REMOTE/path` (and `host:path` to `$STUB_REMOTE/home/path`)
    and then runs the real rsync, so the exclude and delete rules really apply. The ssh stub only logs,
    except for the agent import check, which it runs in `$STUB_REMOTE/home` with `$STUB_PYTHON` standing in
    for the Pi's /usr/bin/python3. The mktemp stub creates its file in `$TMPDIR`, which macOS mktemp ignores.

    Args:
        tmp_path: Scratch directory.

    Returns:
        The directory holding the stubs.

    """
    bin_dir: Path = tmp_path / "bin"
    bin_dir.mkdir()
    write_script(
        bin_dir / "uv", 'echo "uv $*" >> "$STUB_LOG"\ncase "$*" in *--print-dir*) echo "$STUB_AGENT_DIR" ;; esac\n'
    )
    write_script(
        bin_dir / "sudo",
        'echo "sudo $*" >> "$STUB_LOG"\n'
        'case "$1" in\n'
        '  install) cp "$4" "$STUB_UNIT" ;;\n'
        '  tee) cat > "$STUB_UNIT" ;;\n'
        "esac\n",
    )
    write_script(
        bin_dir / "ssh",
        'echo "ssh $*" >> "$STUB_LOG"\n'
        "for remote do :; done\n"
        'case "$remote" in\n'
        '  *"/usr/bin/python3 "*"import rpi_agent.server"*)\n'
        '    cd "$STUB_REMOTE/home" || exit 255\n'
        '    exec sh -c "${remote%%/usr/bin/python3*}\\"$STUB_PYTHON\\"${remote#*/usr/bin/python3}" ;;\n'
        "esac\n",
    )
    real_mktemp: str | None = shutil.which("mktemp")
    if real_mktemp is not None:
        write_script(
            bin_dir / "mktemp",
            f'path="$("{real_mktemp}" "$TMPDIR/tmp.XXXXXXXX")" || exit 1\n'
            'echo "mktemp $path" >> "$STUB_LOG"\n'
            'echo "$path"\n',
        )
    real_rsync: str | None = shutil.which("rsync")
    if real_rsync is not None:
        write_script(
            bin_dir / "rsync",
            'echo "rsync $*" >> "$STUB_LOG"\n'
            "for arg do\n"
            "  shift\n"
            '  case "$arg" in\n'
            "    -*) ;;\n"
            '    *:/*) arg="$STUB_REMOTE/${arg#*:/}" ;;\n'
            '    *:*) arg="$STUB_REMOTE/home/${arg#*:}" ;;\n'
            "  esac\n"
            '  set -- "$@" "$arg"\n'
            "done\n"
            f'exec "{real_rsync}" "$@"\n',
        )
    return bin_dir


def run_make(checkout: Path, tmp_path: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run make in `checkout` with the stub commands first on PATH.

    Args:
        checkout: Directory holding the Makefile.
        tmp_path: Scratch directory holding `bin/`, the call log and temporary files.
        *args: Target and variable assignments.
        **env: Extra environment variables for the stubs.

    Returns:
        The completed make process.

    """
    environment: dict[str, str] = clean_env(
        PATH=f"{tmp_path / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        STUB_LOG=str(tmp_path / "calls.log"),
        STUB_PYTHON=sys.executable,
        TMPDIR=str(tmp_path),
        **env,
    )
    return subprocess.run(
        ["make", "--no-print-directory", *args],
        cwd=checkout,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def logged_calls(tmp_path: Path) -> list[str]:
    """Read the stub call log.

    Args:
        tmp_path: Scratch directory holding calls.log.

    Returns:
        One entry per stub call.

    """
    log: Path = tmp_path / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def copy_webui_checkout(makefile: Path, unit_rel: str, checkout: Path) -> None:
    """Copy a Makefile and its WebUI unit template into a scratch checkout.

    Args:
        makefile: Makefile to copy.
        unit_rel: Path of the unit template relative to the Makefile.
        checkout: Destination checkout directory.

    """
    (checkout / unit_rel).parent.mkdir(parents=True)
    shutil.copy(makefile, checkout / "Makefile")
    shutil.copy(makefile.parent / unit_rel, checkout / unit_rel)


@pytest.mark.skipif(os.geteuid() == 0, reason="install-service refuses to run as root")
@pytest.mark.parametrize(("makefile", "unit_rel"), WEBUI_MAKEFILES)
def test_install_service_renders_and_installs_the_unit(makefile: Path, unit_rel: str, tmp_path: Path) -> None:
    """A checkout path with a space renders correctly and is installed with sudo install."""
    stub_bin(tmp_path)
    checkout: Path = tmp_path / "home checkout"
    copy_webui_checkout(makefile, unit_rel, checkout)
    rendered: Path = tmp_path / "rendered.service"
    result: subprocess.CompletedProcess[str] = run_make(checkout, tmp_path, "install-service", STUB_UNIT=str(rendered))
    assert result.returncode == 0, result.stdout + result.stderr
    text: str = rendered.read_text(encoding="utf-8")
    assert f"WorkingDirectory={checkout.resolve()}\n" in text
    assert f'Environment="PATH={tmp_path / "bin"}:' in text
    assert re.search(r"@[A-Z_]+@", text) is None
    calls: list[str] = logged_calls(tmp_path)
    install: list[str] = [call for call in calls if call.startswith("sudo install -m 0644 ")]
    assert len(install) == 1
    assert "sudo systemctl restart ac-webui.service" in calls
    # The temporary render is removed once it has been installed.
    assert f"mktemp {install[0].split()[4]}" in calls
    assert not list(tmp_path.glob("tmp.*"))


@pytest.mark.skipif(os.geteuid() == 0, reason="install-service refuses to run as root")
@pytest.mark.parametrize(("makefile", "unit_rel"), WEBUI_MAKEFILES)
@pytest.mark.parametrize(
    "dirname",
    ["R&D", "a|b", "100%", "back\\slash", "new\nline"],
    ids=["amp", "pipe", "percent", "backslash", "newline"],
)
def test_install_service_refuses_paths_it_cannot_render(
    makefile: Path, unit_rel: str, dirname: str, tmp_path: Path
) -> None:
    """A path that sed or systemd would reinterpret stops before anything is installed."""
    stub_bin(tmp_path)
    checkout: Path = tmp_path / dirname
    copy_webui_checkout(makefile, unit_rel, checkout)
    rendered: Path = tmp_path / "rendered.service"
    result: subprocess.CompletedProcess[str] = run_make(checkout, tmp_path, "install-service", STUB_UNIT=str(rendered))
    assert result.returncode != 0
    # Refused by the path check itself, not by a later sed or systemd error.
    assert "Cannot render the unit" in result.stderr
    assert not rendered.exists()
    assert not [call for call in logged_calls(tmp_path) if call.startswith("sudo ")]
    assert not list(tmp_path.glob("tmp.*"))


@pytest.mark.skipif(os.geteuid() == 0, reason="install-service refuses to run as root")
@pytest.mark.parametrize(("makefile", "unit_rel"), WEBUI_MAKEFILES)
@pytest.mark.parametrize("sed_body", ["exit 4\n", "exit 0\n"], ids=["sed-fails", "sed-renders-nothing"])
def test_install_service_installs_nothing_when_the_render_fails(
    makefile: Path, unit_rel: str, sed_body: str, tmp_path: Path
) -> None:
    """A failed or empty render stops before sudo and leaves no temporary file behind."""
    stub_bin(tmp_path)
    write_script(tmp_path / "bin" / "sed", sed_body)
    checkout: Path = tmp_path / "checkout"
    copy_webui_checkout(makefile, unit_rel, checkout)
    rendered: Path = tmp_path / "rendered.service"
    result: subprocess.CompletedProcess[str] = run_make(checkout, tmp_path, "install-service", STUB_UNIT=str(rendered))
    assert result.returncode != 0
    assert not rendered.exists()
    calls: list[str] = logged_calls(tmp_path)
    assert not [call for call in calls if call.startswith("sudo ")]
    assert any(call.startswith("mktemp ") for call in calls)
    assert not list(tmp_path.glob("tmp.*"))


def make_remote_agent(tmp_path: Path) -> Path:
    """Create the fake Pi's agent directory with an OTA backup and a stale module.

    Args:
        tmp_path: Scratch directory; the fake Pi lives in `remote/`.

    Returns:
        The fake /opt/ac-control/rpi_agent directory.

    """
    agent: Path = tmp_path / "remote" / "opt" / "ac-control" / "rpi_agent"
    (agent / ".ota-prev").mkdir(parents=True)
    (tmp_path / "remote" / "home").mkdir()
    (agent / ".ota-prev" / "server.py").write_text('VERSION = "backup"\n', encoding="utf-8")
    # A different size from the new module, so rsync's size-and-mtime check always sees a change.
    (agent / "server.py").write_text('VERSION = "older"\n', encoding="utf-8")
    (agent / "stale.py").write_text('"""Removed upstream."""\n', encoding="utf-8")
    return agent


def make_source_agent(directory: Path, server: str = 'VERSION = "new"\n') -> None:
    """Create a minimal agent package to deploy.

    Args:
        directory: Package directory to create.
        server: Source of its server.py.

    """
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text('"""Agent."""\n', encoding="utf-8")
    (directory / "server.py").write_text(server, encoding="utf-8")


def run_agent_deploy(target: str, tmp_path: Path, server: str) -> subprocess.CompletedProcess[str]:
    """Run `make deploy-rpi` (public checkout) or `make deploy-nodes` (home repo) against a fake Pi.

    Args:
        target: "deploy-rpi" or "deploy-nodes".
        tmp_path: Scratch directory; the fake Pi lives in `remote/`.
        server: Source of the server.py being deployed.

    Returns:
        The completed make process.

    """
    stub_bin(tmp_path)
    remote: str = str(tmp_path / "remote")
    checkout: Path = tmp_path / "checkout"
    if target == "deploy-rpi":
        make_source_agent(checkout / "src" / "ac_control" / "rpi_agent", server)
        shutil.copytree(SYSTEMD_DIR, checkout / "deploy" / "systemd")
        shutil.copy(REPO_ROOT / "Makefile", checkout / "Makefile")
        return run_make(checkout, tmp_path, "deploy-rpi", "RPI_HOST=pi@node", STUB_REMOTE=remote)
    installed: Path = tmp_path / "site-packages" / "ac_control" / "rpi_agent"
    make_source_agent(installed, server)
    checkout.mkdir()
    shutil.copy(EXAMPLE_HOME / "Makefile", checkout / "Makefile")
    return run_make(
        checkout, tmp_path, "deploy-nodes", "RPI_NODES=pi@node", STUB_REMOTE=remote, STUB_AGENT_DIR=str(installed)
    )


def call_index(calls: list[str], prefix: str, text: str) -> int:
    """Return the position of the first logged call that starts with `prefix` and contains `text`.

    Args:
        calls: Logged stub calls.
        prefix: Command name and space, such as "ssh ".
        text: Text the call must contain.

    Returns:
        The index of the call.

    """
    return next(index for index, call in enumerate(calls) if call.startswith(prefix) and text in call)


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_ssh_deploy_keeps_the_ota_backup(target: str, tmp_path: Path) -> None:
    """An SSH deploy checks the staged code, replaces the agent and never deletes .ota-prev on the Pi."""
    agent: Path = make_remote_agent(tmp_path)
    result: subprocess.CompletedProcess[str] = run_agent_deploy(target, tmp_path, 'VERSION = "new"\n')
    assert result.returncode == 0, result.stdout + result.stderr
    assert (agent / "server.py").read_text(encoding="utf-8") == 'VERSION = "new"\n'
    assert not (agent / "stale.py").exists()
    assert (agent / ".ota-prev" / "server.py").read_text(encoding="utf-8") == 'VERSION = "backup"\n'
    staged: Path = tmp_path / "remote" / "home" / ".ac-control-setup" / "rpi_agent"
    assert (staged / "server.py").read_text(encoding="utf-8") == 'VERSION = "new"\n'
    assert not (staged / "__pycache__").exists()
    calls: list[str] = logged_calls(tmp_path)
    check: int = call_index(calls, "ssh ", "import rpi_agent.server")
    assert call_index(calls, "rsync ", ".ac-control-setup/") < check
    assert check < call_index(calls, "rsync ", ":/opt/ac-control/rpi_agent/")
    assert check < call_index(calls, "ssh ", "systemctl restart ac-rpi-agent.service")


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
@pytest.mark.parametrize("target", DEPLOY_TARGETS)
def test_ssh_deploy_refuses_an_agent_that_does_not_import(target: str, tmp_path: Path) -> None:
    """Code the Pi's Python cannot import is never installed, so the unit cannot roll back to an older backup."""
    agent: Path = make_remote_agent(tmp_path)
    result: subprocess.CompletedProcess[str] = run_agent_deploy(
        target, tmp_path, "import module_missing_on_this_python\n"
    )
    assert result.returncode != 0
    assert "does not import with /usr/bin/python3 on pi@node" in result.stderr
    # The installed agent, its stale module and the OTA backup are untouched, and nothing restarted.
    assert (agent / "server.py").read_text(encoding="utf-8") == 'VERSION = "older"\n'
    assert (agent / "stale.py").exists()
    assert (agent / ".ota-prev" / "server.py").read_text(encoding="utf-8") == 'VERSION = "backup"\n'
    calls: list[str] = logged_calls(tmp_path)
    assert any(call.startswith("ssh ") and "import rpi_agent.server" in call for call in calls)
    assert not [call for call in calls if "/opt/ac-control" in call or "systemctl" in call]


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
def test_bootstrap_rpi_copies_the_installer_without_tests(tmp_path: Path) -> None:
    """`make bootstrap-rpi` ships the bootstrap script and agent, not the deploy tests."""
    stub_bin(tmp_path)
    checkout: Path = tmp_path / "checkout"
    make_source_agent(checkout / "src" / "ac_control" / "rpi_agent")
    shutil.copytree(DEPLOY_DIR, checkout / "deploy", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO_ROOT / "Makefile", checkout / "Makefile")
    shutil.copy(REPO_ROOT / "requirements-rpi.txt", checkout / "requirements-rpi.txt")
    (tmp_path / "remote" / "home").mkdir(parents=True)
    result: subprocess.CompletedProcess[str] = run_make(
        checkout, tmp_path, "bootstrap-rpi", "RPI_HOST=pi@node", STUB_REMOTE=str(tmp_path / "remote")
    )
    assert result.returncode == 0, result.stdout + result.stderr
    setup: Path = tmp_path / "remote" / "home" / ".ac-control-setup"
    assert (setup / "deploy" / "rpi-bootstrap.sh").is_file()
    assert (setup / "deploy" / "systemd" / "ac-rpi-agent.service").is_file()
    assert (setup / "rpi_agent" / "server.py").is_file()
    assert not (setup / "deploy" / "tests").exists()
    assert "ssh -t pi@node cd .ac-control-setup && sudo bash deploy/rpi-bootstrap.sh" in logged_calls(tmp_path)


def test_update_rpi_os_runs_full_upgrade_and_reminds_about_reboot(tmp_path: Path) -> None:
    """OS updates use full-upgrade and tell the operator that a reboot is still needed."""
    stub_bin(tmp_path)
    shutil.copy(REPO_ROOT / "Makefile", tmp_path / "Makefile")
    result: subprocess.CompletedProcess[str] = run_make(tmp_path, tmp_path, "update-rpi-os", "RPI_HOST=pi@node")
    assert result.returncode == 0, result.stdout + result.stderr
    ssh_calls: list[str] = [call for call in logged_calls(tmp_path) if call.startswith("ssh ")]
    assert ssh_calls == [
        "ssh -t pi@node sudo apt-get update && sudo apt-get full-upgrade -y"
        " && sudo systemctl restart ac-rpi-agent.service"
    ]
    assert "REBOOT=1" in result.stdout


def test_update_rpi_os_can_reboot_the_node(tmp_path: Path) -> None:
    """REBOOT=1 schedules a reboot only after the upgrade succeeded."""
    stub_bin(tmp_path)
    shutil.copy(REPO_ROOT / "Makefile", tmp_path / "Makefile")
    result: subprocess.CompletedProcess[str] = run_make(
        tmp_path, tmp_path, "update-rpi-os", "RPI_HOST=pi@node", "REBOOT=1"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    ssh_calls: list[str] = [call for call in logged_calls(tmp_path) if call.startswith("ssh ")]
    assert ssh_calls == ["ssh -t pi@node sudo apt-get update && sudo apt-get full-upgrade -y && sudo shutdown -r +1"]


class UniqueKeyLoader(yaml.SafeLoader):
    """PyYAML's safe loader, made to refuse a key that appears twice in one mapping, as GitHub does.

    PyYAML keeps the last of two repeated keys without a word, while GitHub refuses the whole workflow
    ("'with' is already defined"). A test that read the workflow with PyYAML's own loader could pass on a file that
    GitHub never runs.

    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        """Build a mapping, or refuse it when a key repeats.

        Args:
            node: The mapping's node.
            deep: Whether to build the values at once.

        Returns:
            The mapping.

        Raises:
            ConstructorError: A key appears more than once in the mapping.

        """
        keys: list[Any] = [self.construct_object(key_node, deep=deep) for key_node, _ in node.value]
        repeated: list[str] = sorted({str(key) for key in keys if keys.count(key) > 1})
        if repeated:
            raise ConstructorError(None, None, f"repeated keys {repeated}", node.start_mark)
        return super().construct_mapping(node, deep=deep)


def load_workflow(path: Path) -> dict[Any, Any]:
    """Parse one GitHub workflow file, refusing a repeated key.

    Args:
        path: The workflow file.

    Returns:
        Its parsed YAML.

    """
    # A subclass of PyYAML's safe loader: it builds plain data only.
    workflow: Any = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)  # nosec B506
    assert isinstance(workflow, dict), path
    return workflow


def load_workflows() -> dict[str, dict[Any, Any]]:
    """Parse every GitHub workflow file.

    Returns:
        Workflow file name to its parsed YAML.

    """
    return {path.name: load_workflow(path) for path in sorted(WORKFLOWS_DIR.glob("*.yml"))}


@pytest.mark.parametrize(
    ("old", "new", "where", "kept"),
    [
        pytest.param(
            "actions/checkout@v7\n        with:\n          # Full history",
            "actions/checkout@v7\n        with:\n          fetch-depth: 1\n        with:\n          # Full history",
            ("jobs", "ci", "steps", 0, "with"),
            {"fetch-depth": 0},
            id="two-with-blocks",
        ),
        pytest.param(
            "permissions:\n  contents: read\n",
            "permissions:\n  contents: read\n\npermissions:\n  contents: write\n",
            ("permissions",),
            {"contents": "write"},
            id="two-permissions-blocks",
        ),
    ],
)
def test_workflow_loader_refuses_a_repeated_key(
    old: str, new: str, where: tuple[str | int, ...], kept: dict[str, Any], tmp_path: Path
) -> None:
    """A scratch copy of `ci.yml` that gives a key twice is refused; PyYAML's own loader keeps the second silently.

    Args:
        old: Text of `ci.yml` to replace, which appears once.
        new: The same text with one key given twice.
        where: The keys and indexes that lead to the repeated key's value.
        kept: The value PyYAML's own loader keeps for it: the second.
        tmp_path: Folder for the scratch copy.

    """
    text: str = (WORKFLOWS_DIR / "ci.yml").read_text(encoding="utf-8")
    assert text.count(old) == 1
    scratch: Path = tmp_path / "ci.yml"
    scratch.write_text(text.replace(old, new), encoding="utf-8")
    repeated: str | int = where[-1]
    with pytest.raises(ConstructorError, match=re.escape(f"repeated keys ['{repeated}']")):
        load_workflow(scratch)
    value: Any = yaml.safe_load(scratch.read_text(encoding="utf-8"))
    for key in where:
        value = value[key]
    assert value == kept


def workflow_triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    """Return a workflow's `on:` mapping.

    Args:
        workflow: Parsed workflow.

    Returns:
        Event name to its configuration.

    """
    # PyYAML follows YAML 1.1, which reads the bare key `on` as the boolean True.
    triggers: Any = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict)
    return triggers


def find_job(name: str) -> tuple[dict[Any, Any], dict[str, Any]]:
    """Find a job by id across all workflows.

    Args:
        name: Job id.

    Returns:
        The workflow and the job.

    """
    matches: list[tuple[dict[Any, Any], dict[str, Any]]] = [
        (workflow, workflow["jobs"][name]) for workflow in load_workflows().values() if name in workflow["jobs"]
    ]
    assert len(matches) == 1
    return matches[0]


def substitute(text: str, context: dict[str, str]) -> str:
    """Replace `${{ expr }}` with values from `context`, as the Actions runner does.

    Args:
        text: Script or value containing expressions.
        context: Expression to value.

    Returns:
        The text with expressions replaced.

    """

    def lookup(match: re.Match[str]) -> str:
        """Return the value of one expression.

        Args:
            match: The expression match.

        Returns:
            Its value.

        """
        assert match.group(1) in context, match.group(1)
        return context[match.group(1)]

    return re.sub(r"\$\{\{\s*(.+?)\s*\}\}", lookup, text)


def condition_holds(condition: str, context: dict[str, str]) -> bool:
    """Evaluate the simple `github.event_name` conditions the workflows use.

    Args:
        condition: The `if:` expression.
        context: Expression to value.

    Returns:
        Whether the job or step runs.

    """
    match: re.Match[str] | None = re.fullmatch(r"(github\.[\w.]+)\s*(==|!=)\s*'([^']*)'", condition.strip())
    assert match is not None, condition
    equal: bool = context[match.group(1)] == match.group(3)
    return equal if match.group(2) == "==" else not equal


def run_job(job: dict[str, Any], context: dict[str, str], repo: Path, tmp_path: Path) -> bool:
    """Run a job's shell steps in `repo` like the Actions runner (bash -e, expressions substituted).

    Args:
        job: Parsed job.
        context: Expression values for this event.
        repo: Checked-out repository.
        tmp_path: Scratch directory for step scripts.

    Returns:
        Whether every step passed.

    """
    if "if" in job and not condition_holds(job["if"], context):
        return True
    for index, step in enumerate(job["steps"]):
        if "uses" in step or ("if" in step and not condition_holds(step["if"], context)):
            continue
        script: Path = tmp_path / f"step-{index}.sh"
        script.write_text(substitute(step["run"], context), encoding="utf-8")
        env: dict[str, str] = clean_env(HOME=str(tmp_path))
        env.update({key: substitute(str(value), context) for key, value in step.get("env", {}).items()})
        result: subprocess.CompletedProcess[str] = subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", str(script)],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            return False
    return True


class CommitRepo:
    """A scratch git repository for exercising the commit convention job."""

    def __init__(self, path: Path) -> None:
        """Create the repository with one conforming root commit.

        Args:
            path: Directory to initialise.

        """
        self.path: Path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")
        self.base: str = self.commit("Issue #1: Initial commit")

    def git(self, *args: str) -> str:
        """Run git without the user's configuration.

        Args:
            *args: Git arguments.

        Returns:
            Stripped standard output.

        """
        env: dict[str, str] = clean_env(HOME=str(self.path), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        config: list[str] = ["-c", "user.name=CI", "-c", "user.email=ci@localhost", "-c", "commit.gpgsign=false"]
        result: subprocess.CompletedProcess[str] = subprocess.run(
            ["git", *config, *args], cwd=self.path, env=env, capture_output=True, text=True, check=True, timeout=30
        )
        return result.stdout.strip()

    def commit(self, subject: str) -> str:
        """Add an empty commit.

        Args:
            subject: Commit subject.

        Returns:
            The new commit SHA.

        """
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def merge_side_branch(self, subject: str) -> str:
        """Merge a conforming side branch into the current branch with a real merge commit.

        Args:
            subject: Merge commit subject.

        Returns:
            The merge commit SHA.

        """
        self.git("checkout", "-q", "-b", "side", self.base)
        self.commit("Issue #2: Side work")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", subject, "side")
        return self.git("rev-parse", "HEAD")


def pull_request_context(title: str, base: str, head: str) -> dict[str, str]:
    """Build the expression values of a pull_request event.

    Args:
        title: PR title.
        base: Base commit SHA.
        head: Head commit SHA.

    Returns:
        Expression to value.

    """
    return {
        "github.event_name": "pull_request",
        "github.event.pull_request.title": title,
        "github.event.pull_request.base.sha": base,
        "github.event.pull_request.head.sha": head,
        "github.event.before": "",
        "github.sha": head,
    }


def push_context(before: str, after: str) -> dict[str, str]:
    """Build the expression values of a push event.

    Args:
        before: Previous branch tip.
        after: New branch tip.

    Returns:
        Expression to value.

    """
    return {
        "github.event_name": "push",
        "github.event.pull_request.title": "",
        "github.event.pull_request.base.sha": "",
        "github.event.pull_request.head.sha": "",
        "github.event.before": before,
        "github.sha": after,
    }


def test_commit_convention_reruns_when_a_pr_title_is_edited() -> None:
    """Renaming a PR re-runs the check, and pushes to the default branch are checked too."""
    workflow, _ = find_job("commit-convention")
    triggers: dict[str, Any] = workflow_triggers(workflow)
    assert {"opened", "synchronize", "reopened", "edited"} <= set(triggers["pull_request"]["types"])
    assert "main" in triggers["push"]["branches"]


def test_commit_convention_says_it_checks_the_form_only() -> None:
    """The workflow's opening comment says what the check does: it matches the form and does not look the issue up."""
    lines: list[str] = (WORKFLOWS_DIR / "commit-convention.yml").read_text(encoding="utf-8").splitlines()
    opening: str = " ".join(line.removeprefix("# ") for line in lines[:2])
    assert opening.startswith(
        'Every commit subject and PR title must follow "Issue #N: <summary>" (the check matches the form; it does not '
        "ask GitHub whether the issue exists). "
    )


def test_commit_convention_accepts_issue_commits_and_real_merges(tmp_path: Path) -> None:
    """Conforming commits plus a real merge commit pass."""
    repo: CommitRepo = CommitRepo(tmp_path / "repo")
    repo.commit("Issue #3: Add a check")
    head: str = repo.merge_side_branch("Merge branch 'side'")
    _, job = find_job("commit-convention")
    assert run_job(job, pull_request_context("Issue #3: Add a check", repo.base, head), repo.path, tmp_path)


@pytest.mark.parametrize("subject", ["Merge everything into one module", "Fix stuff", "Issue #4:"])
def test_commit_convention_rejects_nonconforming_commits(subject: str, tmp_path: Path) -> None:
    """Ordinary commits, including ones whose subject starts with "Merge", must follow the rule."""
    repo: CommitRepo = CommitRepo(tmp_path / "repo")
    head: str = repo.commit(subject)
    _, job = find_job("commit-convention")
    assert not run_job(job, pull_request_context("Issue #4: Tidy up", repo.base, head), repo.path, tmp_path)


def test_commit_convention_checks_the_pr_title(tmp_path: Path) -> None:
    """The PR title, which becomes the squash-merge subject, must follow the rule."""
    repo: CommitRepo = CommitRepo(tmp_path / "repo")
    head: str = repo.commit("Issue #5: Add a feature")
    _, job = find_job("commit-convention")
    assert not run_job(job, pull_request_context("Fix stuff", repo.base, head), repo.path, tmp_path)
    assert not run_job(job, pull_request_context("$(touch pwned) Issue #5: x", repo.base, head), repo.path, tmp_path)
    assert not (repo.path / "pwned").exists()


def test_commit_convention_checks_pushed_commits(tmp_path: Path) -> None:
    """Direct pushes to the default branch are checked; a new branch with no old tip is skipped."""
    repo: CommitRepo = CommitRepo(tmp_path / "repo")
    good: str = repo.commit("Issue #6: Good change")
    bad: str = repo.commit("Fix stuff")
    _, job = find_job("commit-convention")
    assert run_job(job, push_context(repo.base, good), repo.path, tmp_path)
    assert not run_job(job, push_context(good, bad), repo.path, tmp_path)
    assert run_job(job, push_context(ZERO_SHA, bad), repo.path, tmp_path)


def test_ci_runs_standalone_agent_tests_on_pi_pythons() -> None:
    """CI runs the Django-free agent tests on Python 3.11 and 3.13 without installing the project."""
    workflow: dict[Any, Any] = load_workflows()["ci.yml"]
    jobs: list[dict[str, Any]] = [
        job
        for job in workflow["jobs"].values()
        if any("unittest discover -s tests/pi_standalone" in step.get("run", "") for step in job["steps"])
    ]
    assert len(jobs) == 1
    job: dict[str, Any] = jobs[0]
    assert {"3.11", "3.13"} <= set(job["strategy"]["matrix"]["python"])
    runs: list[str] = [step["run"] for step in job["steps"] if "run" in step]
    test_run: str = next(run for run in runs if "tests/pi_standalone" in run)
    assert "--no-project" in test_run
    assert "--python ${{ matrix.python }}" in test_run
    assert not any("uv sync" in run or "pip install" in run for run in runs)


def test_ci_checks_out_full_history_where_the_checkout_is_installed_as_a_git_source() -> None:
    """The `ci` job's checkout fetches every commit; the Pi agent job keeps checkout's default of one.

    `actions/checkout` makes a shallow clone by default. The home-service step installs the checkout as a Git source
    (`file://$GITHUB_WORKSPACE`), and Git does not hand out a shallow clone's commits that way, so `uv lock` fails.

    """
    workflow: dict[Any, Any] = load_workflows()["ci.yml"]
    checkout_inputs: dict[str, list[dict[str, Any]]] = {
        job_id: [
            step.get("with", {}) for step in job["steps"] if str(step.get("uses", "")).startswith("actions/checkout@")
        ]
        for job_id, job in workflow["jobs"].items()
    }
    assert checkout_inputs == {"ci": [{"fetch-depth": 0}], "pi-agent-standalone": [{}]}
    installs_checkout: list[str] = [
        job_id
        for job_id, job in workflow["jobs"].items()
        if any("file://$GITHUB_WORKSPACE" in step.get("run", "") for step in job["steps"])
    ]
    assert installs_checkout == ["ci"]


def test_ci_points_the_starter_at_the_checkout_and_stops_if_nothing_was_replaced() -> None:
    """The home-service step swaps the starter's Git source for the checkout, and fails when the swap changed nothing.

    `sed` exits 0 when its search string matches nothing. The starter would then keep its public address, and the step
    would install the public repository's default branch instead of the commit under test. So the search string is the
    starter's Git source, and the command right after the `sed` looks for the checkout's address in the file. The step
    keeps GitHub's default shell, `bash -e`, and no command of it turns `-e` off (`set +e`, `set +o errexit`), so a
    `grep` that finds nothing ends it.

    """
    workflow: dict[Any, Any] = load_workflows()["ci.yml"]
    job: dict[str, Any] = workflow["jobs"]["ci"]
    steps: list[dict[str, Any]] = [step for step in job["steps"] if "file://$GITHUB_WORKSPACE" in step.get("run", "")]
    assert len(steps) == 1
    assert "shell" not in steps[0]
    assert "defaults" not in job
    assert "defaults" not in workflow
    commands: list[str] = [
        line.strip() for line in steps[0]["run"].splitlines() if line.strip() and not line.strip().startswith("#")
    ]
    # A `set` that turns errexit off: `set +e` and any `+` cluster with an `e` in it, or `+o errexit`, wherever the
    # `set` stands in the line (first, or after `;`, `&&` or `|`).
    errexit_off: re.Pattern[str] = re.compile(r"(?:^|[;&|]\s*)set\b[^;&|]*?\s\+(?:[a-zA-Z]*e[a-zA-Z]*\b|o\s+errexit\b)")
    probes: tuple[str, ...] = ("set +e", "set +o errexit", "set -x +ex", "a && set +e", "set -euo pipefail", "set +x")
    assert [errexit_off.search(probe) is not None for probe in probes] == [True, True, True, True, False, False]
    assert [line for line in commands if line == "set +e" or "set +o errexit" in line or errexit_off.search(line)] == []
    swaps: list[int] = [
        index for index, line in enumerate(commands) if line.startswith("sed ") and "$GITHUB_WORKSPACE" in line
    ]
    assert len(swaps) == 1
    swap: re.Match[str] | None = re.fullmatch(
        r'sed -i "s\|([^|]+)\|file://\$GITHUB_WORKSPACE\|" pyproject\.toml', commands[swaps[0]]
    )
    assert swap is not None, commands[swaps[0]]
    starter: dict[str, Any] = tomllib.loads((EXAMPLE_HOME / "pyproject.toml").read_text(encoding="utf-8"))
    assert swap.group(1) == starter["tool"]["uv"]["sources"]["ac-control"]["git"]
    assert swap.group(1) == "https://github.com/mxlei01/ac-control.git"
    assert commands[swaps[0] + 1] == 'grep -Fq "file://$GITHUB_WORKSPACE" pyproject.toml'


def test_website_holds_the_guide_alone(tmp_path: Path) -> None:
    """The site's first page is the committed guide, byte for byte, and nothing else is uploaded."""
    job: dict[str, Any] = load_workflows()["pages.yml"]["jobs"]["build"]
    assert set(job) == {"runs-on", "timeout-minutes", "steps"}
    assert [(str(step.get("uses", "")).partition("@")[0], sorted(step)) for step in job["steps"]] == [
        ("actions/checkout", ["uses"]),
        ("", ["name", "run"]),
        ("actions/upload-pages-artifact", ["uses", "with"]),
    ]
    assert job["steps"][2]["with"] == {"path": "site"}
    guide: Path = Path("docs/hardware/ac-control-soldering-and-setup-guide.html")
    checkout: Path = tmp_path / "checkout"
    (checkout / guide).parent.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / guide, checkout / guide)
    (checkout / "README.md").write_text("not part of the site\n", encoding="utf-8")
    assert run_job(job, {}, checkout, tmp_path)
    site: Path = checkout / "site"
    assert [path.relative_to(site).as_posix() for path in sorted(site.rglob("*"))] == ["index.html"]
    assert (site / "index.html").read_bytes() == (REPO_ROOT / guide).read_bytes()


def test_only_master_publishes_the_website() -> None:
    """A pull request never publishes, one job may write to GitHub Pages, and a failed deployment is not hidden."""
    workflow: dict[Any, Any] = load_workflows()["pages.yml"]
    assert workflow_triggers(workflow) == {
        "push": {
            "branches": ["master"],
            "paths": ["docs/hardware/ac-control-soldering-and-setup-guide.html", ".github/workflows/pages.yml"],
        },
        "workflow_dispatch": None,
    }
    assert workflow["concurrency"] == {"group": "pages", "cancel-in-progress": False}
    assert list(workflow["jobs"]) == ["build", "deploy"]
    assert {key: value for key, value in workflow["jobs"]["deploy"].items() if key != "timeout-minutes"} == {
        "needs": "build",
        "runs-on": "ubuntu-latest",
        "permissions": {"pages": "write", "id-token": "write"},
        "environment": {"name": "github-pages", "url": "${{ steps.deployment.outputs.page_url }}"},
        "steps": [{"id": "deployment", "uses": "actions/deploy-pages@v5"}],
    }
    for name, other in load_workflows().items():
        assert other["permissions"] == {"contents": "read"}, name
        writers: list[str] = [job_id for job_id, job in other["jobs"].items() if "permissions" in job]
        assert writers == (["deploy"] if name == "pages.yml" else []), name


def test_workflow_actions_run_on_node24() -> None:
    """Every action is pinned to a release built for the Node 24 runtime."""
    minimum_major: dict[str, int] = {
        "actions/checkout": 5,
        "astral-sh/setup-uv": 7,
        "actions/upload-pages-artifact": 5,
        "actions/deploy-pages": 5,
    }
    seen: set[str] = set()
    for workflow in load_workflows().values():
        for job in workflow["jobs"].values():
            for step in job["steps"]:
                action, _, ref = str(step.get("uses", "")).partition("@")
                if action in minimum_major:
                    major: re.Match[str] | None = re.match(r"v(\d+)", ref)
                    assert major is not None, step["uses"]
                    assert int(major.group(1)) >= minimum_major[action], step["uses"]
                    seen.add(action)
    assert seen == set(minimum_major)


def test_feature_request_template_front_matter() -> None:
    """The template's description survives YAML parsing and its checklist includes bandit."""
    text: str = (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "feature_request.md").read_text(encoding="utf-8")
    front_matter: dict[str, Any] = yaml.safe_load(text.split("---")[1])
    assert front_matter["about"].endswith('(referenced by "Issue #N: <summary>" commits)')
    assert "`make bandit`" in text


def test_bug_report_template_asks_for_the_version_and_the_serial_speed() -> None:
    """The template names the parts a report can be about, and asks for the version and the speed the unit answered.

    The hardware block asks for each thing once: the version or commit has one line, and nothing else asks for the
    commit again.

    """
    text: str = (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.md").read_text(encoding="utf-8")
    front_matter: dict[str, Any] = yaml.safe_load(text.split("---")[1])
    assert front_matter["about"] == "Report a CN105 hardware, Pi agent, enclosure or WebUI issue"
    assert text.count("## Hardware / Environment Context\n") == 1
    start: int = text.index("## Hardware / Environment Context\n")
    end: int = text.find("\n## ", start)
    block: str = text[start:] if end == -1 else text[start : end + 1]
    assert block.splitlines() == [
        "## Hardware / Environment Context",
        "",
        "- Mitsubishi Unit Model:",
        "- Raspberry Pi Zero Model / OS:",
        "- ac-control version (or commit):",
        "- Serial speed (2400 or 9600):",
    ]
    assert text.lower().count("commit") == 1


def test_starter_webui_unit_names_no_particular_host() -> None:
    """The starter's WebUI unit says what it is for any always-on Ubuntu host, not for one kind of virtual machine."""
    lines: list[str] = WEBUI_UNITS[1].read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# systemd unit for the WebUI on an always-on Ubuntu host."
    assert lines[1] == "# Installed via `make install-service` (renders @USER@ / @GROUP@ / @REPO_DIR@ / @UV_DIR@)."


def load_pyproject() -> dict[str, Any]:
    """Parse the project's pyproject.toml.

    Returns:
        The parsed TOML document.

    """
    return tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_gunicorn_floor_supports_disabling_the_control_socket() -> None:
    """`--no-control-socket` exists from Gunicorn 25.1.0, so older releases must not resolve."""
    webui: list[str] = load_pyproject()["project"]["optional-dependencies"]["webui"]
    requirement: str = next(item for item in webui if item.startswith("gunicorn"))
    specifier: SpecifierSet = SpecifierSet(requirement.removeprefix("gunicorn"))
    assert not specifier.contains("25.0.3")
    assert specifier.contains("25.1.0")


def test_every_ci_job_has_a_time_limit() -> None:
    """A hung step ends the job instead of holding the runner for GitHub's 6-hour default."""
    for name, workflow in load_workflows().items():
        for job_id, job in workflow["jobs"].items():
            minutes: Any = job.get("timeout-minutes")
            assert isinstance(minutes, int), f"{name}:{job_id}"
            assert 1 <= minutes <= 30, f"{name}:{job_id}"


def test_pytest_fails_a_deadlocked_test_instead_of_hanging(tmp_path: Path) -> None:
    """The project's pytest settings stop a test that takes a lock twice and report it as a timeout."""
    configured: Any = load_pyproject()["tool"]["pytest"]["ini_options"]["timeout"]
    assert isinstance(configured, int)
    assert 10 <= configured <= 300
    test_file: Path = tmp_path / "test_deadlock.py"
    test_file.write_text(
        '"""Deadlock probe."""\n\nimport threading\n\n\n'
        "def test_lock_taken_twice() -> None:\n"
        '    """Block forever on a non-reentrant lock."""\n'
        "    lock = threading.Lock()\n"
        "    lock.acquire()\n"
        "    lock.acquire()\n",
        encoding="utf-8",
    )
    # A 1-second limit stands in for the configured one so the probe ends quickly.
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(REPO_ROOT / "pyproject.toml"),
            "--rootdir",
            str(tmp_path),
            "-p",
            "no:cacheprovider",
            "-p",
            "no:django",
            "-o",
            "timeout=1",
            str(test_file),
        ],
        cwd=tmp_path,
        env=clean_env(PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Timeout (>1.0s) from pytest-timeout" in result.stdout + result.stderr
    assert "1 failed" in result.stdout


def test_bandit_skips_only_the_subprocess_import_check() -> None:
    """Shell=True, assert and urlopen findings are not skipped project-wide."""
    assert load_pyproject()["tool"]["bandit"]["skips"] == ["B404"]


@pytest.mark.parametrize(
    ("filename", "flagged"),
    [
        ("src/ac_control/rpi_agent/_probe.py", True),
        ("tests/pi_standalone/test_probe.py", True),
        ("src/ac_control/webui/_probe.py", False),
    ],
)
def test_ruff_holds_agent_code_to_python_311(filename: str, flagged: bool) -> None:
    """Ruff rejects Python 3.12+ syntax in the Pi agent and its standalone tests only."""
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--stdin-filename", filename, "-"],
        cwd=REPO_ROOT,
        input='"""Probe."""\n\ntype Alias = int\n',
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if flagged:
        assert result.returncode != 0
        assert "Python 3.11" in result.stdout
    else:
        assert result.returncode == 0, result.stdout
