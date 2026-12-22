"""HTTP client for communicating with Raspberry Pi Zero 2 W CN105 node agents.

Talks to each Raspberry Pi Zero 2 W over HTTP (`http://<host>:<port>/api/...`).
Supports Over-The-Air (OTA) code updates so you never need to physically remove
or USB-connect the Raspberry Pi Zero 2 W to a Mac to update `rpi_agent`.

For development, a unit on `127.0.0.1`/`localhost` whose agent refuses the connection can
be served by an in-process simulator. That fallback is controlled by
`AC_FALLBACK_SIMULATOR` (`1`/`0`) and defaults to on only when Django `DEBUG` is on
(`ac-control-webui --dev`); timeouts and bad replies never fall back.

Requests suit the agent's HTTP checks: `urllib` sends no `Origin` header, every body is sent
as `application/json`, and the `Host` header is the unit's `host` from `units.yaml` (an IP
address, a `.local`/`.lan` style name, or a name listed in the Pi's `RPI_AGENT_ALLOWED_HOSTS`).
An agent whose indoor unit does not answer on CN105 is reported as reachable with its link
down and the agent's reason, both for a `200` state reply with `connected: false` and for the
`503` the agent sends when it cannot run a command. Such a reply never replaces the stored AC
settings: the agent's cached values were not confirmed by the indoor unit, so the last confirmed
settings and their `last_synced_at` time are kept. The agent's `202` reply (the unit acknowledged
a command, but its settings could not be read back) is handled the same way, and the command log
records the command as applied but not confirmed, naming the requested power for a toggle. When
the unit did answer the read-backs but still reported other settings, the link is up: the card
shows the settings the unit reported and the agent's reason, never the requested settings. When
the only part left unconfirmed is a wide vane the unit does not report, the log says so instead of
advising a refresh, and the card shows no wide vane (the agent reports it as empty text). The agent's
`502` (the unit answered a command with response code `0xFF` and its read-back did not show it) is
stored like any other HTTP error, with the agent's reason.

A reading the agent lists in `state.unanswered` (`room_temp`, `operating`: its value in the agent is not
the unit's answer to the agent's most recent request for it, because that request got no valid reply or
has not been sent since the agent started) is not stored: the card keeps the last value stored, which is
a placeholder if the unit has never reported one. After any confirmed reply (a state poll or a successful
command) that lists such a reading and leaves no error to show, the card says which reading the unit did
not answer, in the place where it shows the link's notes (`last_error`); that note does not make a
successful command count as failed (`is_unanswered_note`). A failed command shows its own failure. A
successful OTA push clears any other stored error but leaves that note, since the push tells nothing of the readings.

Timeouts: 2.5 s for cheap reads, 11 s for commands that make the agent talk to the indoor unit
(settings, toggle), 9 s for refresh polls and 5 s for OTA pushes, for each read; connecting is given up
after 4 s at most (`CONNECT_TIMEOUT_SECONDS`). The agent paces CN105 like the reference implementations
(frames at least 1 s apart), which is what the longer two cover. The calls ignore proxy variables: the
Pis are on the home network.
Refresh Status, Sync Home Config and `poll_units` (`fetch_units_state`) and OTA Update All
(`push_units_ota_update`) ask the agents in parallel: only the HTTP calls run in a small thread pool;
every database read and write stays in the calling thread, in the units' order, and the WebUI handles one
request at a time (`webui.wsgi`), so SQLite has one writer. Every call, or round of calls, also has a deadline as
a whole (`_ask_in_time`, `_poll_deadline`), because a socket timeout bounds each connect and read but neither a slow
name lookup nor a reply that trickles in. A call given up then sends nothing any more (`_AgentCall`).

A reply is stored field by field (`update_fields`), so it never writes back the unit's configuration
(`host`, `enabled`, ...), which a config sync may have changed while the call waited. The result of a poll
is dropped when the unit's settings were confirmed after the poll had started, by a command sent from
another process, say: the newer row stands.
"""

from __future__ import annotations

import contextlib
import http.client
import itertools
import json
import logging
import os
import socket
import threading
import urllib.error
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Sequence

from django.conf import settings
from django.utils import timezone

from ac_control.ac_manager.models import DEFAULT_TARGET_TEMP_STEP, ACUnit, CommandLog
from ac_control.rpi_agent.cn105 import READING_WORDS
from ac_control.rpi_agent.ota import collect_agent_bundle, compute_agent_version
from ac_control.rpi_agent.server import AgentRuntime

logger: logging.Logger = logging.getLogger(__name__)

# Cached replies: the agent answers them without CN105 traffic and without waiting for its pacing.
DEFAULT_TIMEOUT_SECONDS: float = 2.5
# The agent keeps CN105 frames at least 1 s apart and waits 2 s after opening its port. Figures below count the
# frames' time on the wire at 2400 baud, with prompt replies (0.25 s) or replies just inside the 1 s read timeout.
# Its longest command is a toggle on a reopened port whose power read hits a serial I/O error, so the port is
# opened and settled twice: settle, handshake, failed read, settle, handshake, SET and two read-backs, about
# 8.4 s, or 9.9 s with late replies. 11 s leaves about 1.1 s there for Wi-Fi and HTTP on the Pi (2 s when the
# power read just goes unanswered: 7.5 s or 9.0 s). A lost read-back is read again within the same two reads. A
# command sent before the agent has decoded a settings reply first asks for one (one more frame, 1 s); that stays
# below the toggle above, which has no such request when its power read hits the I/O error.
# The budget assumes no other client's transaction is running on the same agent: a command that waits behind
# one (`make poll` or `make ota-update` on the VM, say) takes longer, a toggle behind a refresh about 7.4 s on an
# idle link and 9.4 s on a reopened port, 11.5 s with late replies, so it can time out although the agent still
# carries it out.
COMMAND_TIMEOUT_SECONDS: float = 11.0
# The longest refresh is a reopened port, handshake and three requests: about 5.4 s, or 6.7 s with late replies;
# 9 s leaves over 2 s. A refresh after 10 s without CN105 traffic, the usual case, takes about 3.4 s (4.7 s). A
# room-temperature or compressor-status request the unit does not answer costs its 1 s read timeout and the refresh
# goes on, which stays within the late-reply figures.
REFRESH_TIMEOUT_SECONDS: float = 9.0
OTA_TIMEOUT_SECONDS: float = 5.0
# A Pi on the home network accepts a connection at once, so one that has not after 4 s is off or out of reach. The
# timeouts above still apply to each read, and to connecting where they are shorter.
CONNECT_TIMEOUT_SECONDS: float = 4.0
# Refresh Status, Sync, `poll_units` and OTA Update All ask up to this many agents at once, each with its own
# timeout. Up to 8 units usually take as long as the slowest one, about 9 s at most when an agent is silent.
MAX_PARALLEL_POLLS: int = 8
# The socket timeout covers each connect and each read, not a whole call: an agent that sends its reply a byte at
# a time, or a slow name lookup, can hold a call far longer. So the poll as a whole also has a deadline: one
# socket timeout per round of `MAX_PARALLEL_POLLS` units plus this margin, and never more than
# `MAX_POLL_SECONDS`. That cap leaves room for the database and the reply within the 30 s that a stopping Gunicorn
# gives a running request and the 40 s the dashboard waits; Gunicorn itself never ends a request for taking too
# long. A unit whose agent has not answered by then is stored as timed out; its pool thread is left to finish on
# its own. OTA Update All has a deadline of the same kind, with connecting counted in.
POLL_DEADLINE_MARGIN_SECONDS: float = 1.0
MAX_POLL_SECONDS: float = 25.0
LOG_SUMMARY_MAX_LENGTH: int = 255

# Columns every agent reply sets.
REPLY_FIELDS: tuple[str, ...] = (
    "is_online",
    "cn105_connected",
    "mock_mode",
    "led_state",
    "agent_version",
    "running_version",
    "last_error",
    "updated_at",
)
# Columns a reply sets only when the indoor unit (or a simulator) confirmed the state it carries.
CONFIRMED_FIELDS: tuple[str, ...] = (
    "power",
    "mode",
    "target_temp",
    "target_temp_step",
    "fan_speed",
    "vane",
    "wide_vane",
    "last_synced_at",
)

_LOCAL_SIMULATORS: Dict[str, AgentRuntime] = {}
# The development server handles requests on several threads; two of them must not create the same simulator.
_LOCAL_SIMULATORS_LOCK: threading.Lock = threading.Lock()


def _connect_timeout(timeout: float) -> float:
    """Return how long a call with the given socket timeout may take to connect.

    Args:
        timeout: The call's socket timeout in seconds.

    Returns:
        `CONNECT_TIMEOUT_SECONDS`, or the call's own timeout when that is shorter.

    """
    return min(CONNECT_TIMEOUT_SECONDS, timeout)


class _AgentCall:
    """One agent call on a pool thread that can be given up: from then on it sends nothing, and its connection is cut.

    Without that, a command stuck in a slow name lookup would reach the Pi after a newer one, and a Pi that never
    ends its reply would keep the thread, and with it a command's exit or the server's stop.
    """

    # The call that the current pool thread is making, for `_AgentConnection`.
    running: threading.local = threading.local()

    def __init__(self, ask: Callable[[], _PollReply]) -> None:
        """Wrap a call.

        Args:
            ask: The call; network only.

        """
        self._ask: Callable[[], _PollReply] = ask
        self._lock: threading.Lock = threading.Lock()
        self._given_up: bool = False
        self._connection: Optional[socket.socket] = None

    def __call__(self) -> _PollReply:
        """Make the call.

        Returns:
            The agent's reply, or the exception that stopped the call.

        """
        self.running.call = self
        try:
            return self._ask()
        finally:
            self.running.call = None
            with self._lock:
                if self._connection is not None:
                    self._connection.close()
                    self._connection = None

    def connected(self, connection: socket.socket) -> None:
        """Take note of the call's connection before the request goes out on it.

        Args:
            connection: The connected socket.

        Raises:
            TimeoutError: If the call has been given up meanwhile.

        """
        with self._lock:
            if self._given_up:
                raise TimeoutError("given up before the request was sent")
            # A descriptor of its own, so that `give_up` never touches one the thread has closed.
            self._connection = connection.dup()

    def give_up(self) -> None:
        """Let the call send nothing any more and end a read that is still waiting; no effect on a finished call."""
        with self._lock:
            self._given_up = True
            if self._connection is not None:
                with contextlib.suppress(OSError):
                    self._connection.shutdown(socket.SHUT_RDWR)


class _AgentConnection(http.client.HTTPConnection):
    """HTTP connection that gives up connecting early and then waits the call's full timeout for each read."""

    def connect(self) -> None:
        """Connect within `_connect_timeout`, then give the socket the call's own timeout."""
        timeout: Any = self.timeout
        self.timeout = _connect_timeout(timeout)
        try:
            super().connect()
        finally:
            self.timeout = timeout
        self.sock.settimeout(timeout)
        call: Optional[_AgentCall] = getattr(_AgentCall.running, "call", None)
        if call is not None:
            call.connected(self.sock)


class _AgentHTTPHandler(urllib.request.HTTPHandler):
    """Open `http://` URLs on an `_AgentConnection`; `do_open` still wraps a failure to connect in `URLError`."""

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """Send the request on an `_AgentConnection`.

        Args:
            req: The request.

        Returns:
            The agent's response.

        """
        return self.do_open(_AgentConnection, req)


# The empty ProxyHandler keeps `http_proxy` and the like from sending these calls through a proxy.
_AGENT_OPENER: urllib.request.OpenerDirector = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _AgentHTTPHandler
)


class PollDeadlineError(TimeoutError):
    """Raised in place of an agent's reply that was not complete when a whole round of calls ran out of time."""

    def __init__(self, seconds: float, started: bool = True) -> None:
        """Store the deadline, and whether the agent was asked at all before it ran out.

        Args:
            seconds: The round's deadline in seconds.
            started: False for a unit whose call was still queued (more units than pool threads) when the
                deadline ran out, so that its agent was never asked.

        """
        reason: str = "no complete reply" if started else "not asked"
        super().__init__(f"{reason} within {seconds:g} s")
        self.seconds: float = seconds
        self.started: bool = started


def _get_local_simulator(unit: ACUnit) -> AgentRuntime:
    """Return or create an in-process simulated `AgentRuntime` for a unit.

    Args:
        unit: Target `ACUnit` model instance.

    Returns:
        Simulated `AgentRuntime` instance for local development.

    """
    with _LOCAL_SIMULATORS_LOCK:
        if unit.slug not in _LOCAL_SIMULATORS:
            runtime: AgentRuntime = AgentRuntime(
                node_name=unit.slug,
                serial_port=unit.serial_port,
                led_pin=unit.led_gpio,
                mock=True,
            )
            runtime.cn105.apply_settings(
                power=unit.power,
                mode=unit.mode,
                target_temp=unit.target_temp,
                fan_speed=unit.fan_speed,
                vane=unit.vane,
                # A unit that does not report its wide vane is stored with empty text; the simulator keeps its own.
                wide_vane=unit.wide_vane or None,
            )
            _LOCAL_SIMULATORS[unit.slug] = runtime
        return _LOCAL_SIMULATORS[unit.slug]


def _simulator_fallback_enabled() -> bool:
    """Read `AC_FALLBACK_SIMULATOR`, defaulting to Django's `DEBUG` flag.

    Returns:
        True if the local simulator may stand in for a loopback agent.

    """
    raw: str = os.environ.get("AC_FALLBACK_SIMULATOR", "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes")
    return bool(settings.DEBUG)


def _is_connection_refused(exc: BaseException) -> bool:
    """Check whether an exception means nothing listens on the agent port.

    Args:
        exc: Exception raised while contacting the agent.

    Returns:
        True for a refused connection, raw or wrapped in `URLError`.

    """
    if isinstance(exc, urllib.error.HTTPError):
        return False
    reason: Any = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, ConnectionRefusedError)


def _allow_local_fallback(unit: ACUnit, exc: BaseException) -> bool:
    """Check whether the local simulator may answer for the given unit after `exc`.

    Args:
        unit: Target `ACUnit` model instance.
        exc: Exception raised while contacting the agent.

    Returns:
        True if the unit points to localhost, the connection was refused, and the fallback is
        enabled (`AC_FALLBACK_SIMULATOR`, or `DEBUG` when unset).

    """
    return unit.host in ("127.0.0.1", "localhost") and _is_connection_refused(exc) and _simulator_fallback_enabled()


def _http_json(
    method: str,
    url: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Send an HTTP request with optional JSON body and parse the JSON response.

    Args:
        method: HTTP verb (`GET` or `POST`).
        url: Full target URL on the Raspberry Pi Zero 2 W agent.
        payload: Optional dictionary to serialize as request JSON.
        timeout: Timeout of each read in seconds; connecting is given up after `_connect_timeout(timeout)`.

    Returns:
        Parsed JSON response dictionary.

    Raises:
        ValueError: If the reply is not a JSON object.

    """
    data: Optional[bytes] = None
    headers: Dict[str, str] = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with _AGENT_OPENER.open(req, timeout=timeout) as resp:
        raw: str = resp.read().decode("utf-8")
    parsed: Any = json.loads(raw) if raw else {}
    if not isinstance(parsed, dict):
        raise ValueError("agent reply is not a JSON object")
    return parsed


def _http_error_body(exc: urllib.error.HTTPError) -> Dict[str, Any]:
    """Read the JSON body of an agent's HTTP error reply.

    Args:
        exc: HTTP error raised by `_http_json`.

    Returns:
        Decoded body, or an empty dictionary when it is missing or not a JSON object.

    """
    try:
        raw: bytes = exc.read() or b""
    except Exception:
        raw = b""
    # Release the error response's socket now rather than at garbage collection.
    with contextlib.suppress(Exception):
        exc.close()
    try:
        parsed: Any = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _describe_unreachable(unit: ACUnit, exc: BaseException, timeout: float, action: str) -> str:
    """Explain why an agent did not give a usable reply.

    Args:
        unit: Unit that was contacted.
        exc: Exception raised while contacting the agent.
        timeout: Socket timeout that applied, in seconds.
        action: Short name of the attempted action, for a deadline that ran out.

    Returns:
        Human-readable reason that keeps timeouts, refused connections and bad replies apart.

    """
    target: str = f"{unit.host}:{unit.port}"
    if isinstance(exc, PollDeadlineError):
        name: str = action if action.startswith("OTA") else action.lower()
        deadline: str = f"{name}'s {exc.seconds:g} s deadline"
        if not exc.started:
            return f"Not asked: the {deadline} ran out before {target} could be asked"
        return f"Timed out at {target}: no complete reply within the {deadline}"
    # urllib wraps errors raised while connecting in URLError and lets read errors through.
    reason: Any = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ConnectionRefusedError):
        return f"Unreachable at {target} (connection refused: no agent listening)"
    if isinstance(reason, TimeoutError) and isinstance(exc, urllib.error.URLError):
        return f"Unreachable at {target} (connection timed out after {_connect_timeout(timeout):g} s)"
    if isinstance(reason, TimeoutError):
        return f"Timed out at {target}: the agent accepted the connection but sent no reply within {timeout:g} s"
    if isinstance(exc, ValueError):
        return f"Invalid reply from {target}: {exc}"
    return f"Unreachable at {target} ({reason})"


def _record_failure(
    unit: ACUnit, exc: BaseException, action: str, timeout: float, body: Optional[Dict[str, Any]] = None
) -> str:
    """Store a failed agent call on the unit and return the error text.

    An HTTP error means the agent answered, so the unit stays online and the agent's JSON
    `error` text is kept. Anything else marks the unit offline with its CN105 link and
    simulator flags cleared.

    Args:
        unit: Unit that was contacted.
        exc: Exception raised while contacting the agent.
        action: Short name of the attempted action (`Poll`, `Command`, ...).
        timeout: Socket timeout that applied, in seconds.
        body: The HTTP error reply's body when it was already read (a poll reads it on its pool thread,
            inside the poll's deadline); None to read it here.

    Returns:
        Error text stored in `unit.last_error`.

    """
    if isinstance(exc, urllib.error.HTTPError):
        if body is None:
            body = _http_error_body(exc)
        reason: str = str(body.get("error") or exc.reason or exc)
        unit.is_online = True
        state: Any = body.get("state")
        if isinstance(state, dict) and "connected" in state:
            unit.cn105_connected = bool(state.get("connected"))
            unit.mock_mode = bool(state.get("mock_mode", unit.mock_mode))
        elif exc.code == 503:
            # The agent answers 503 while its CN105 serial port is unavailable.
            unit.cn105_connected = False
        if exc.code == 503:
            # The Pi answered, so this is the indoor unit's link (or its UART), not the network.
            error: str = (
                f"{action} failed: the agent at {unit.host}:{unit.port} is reachable, "
                f"but the indoor unit's CN105 link is down: {reason}"
            )
        else:
            error = f"{action} failed: agent at {unit.host}:{unit.port} answered HTTP {exc.code}: {reason}"
    else:
        unit.is_online = False
        unit.cn105_connected = False
        unit.mock_mode = False
        error = f"{action} failed: {_describe_unreachable(unit, exc, timeout, action)}"
    unit.last_error = error
    unit.save(update_fields=["is_online", "cn105_connected", "mock_mode", "last_error", "updated_at"])
    return error


def _log(unit: ACUnit, source: str, summary: str, success: bool) -> None:
    """Add a `CommandLog` entry, shortening the summary to the column size.

    Args:
        unit: Unit the entry belongs to.
        source: Audit log source tag.
        summary: Description of the event.
        success: Whether the action succeeded.

    """
    CommandLog.objects.create(unit=unit, source=source, summary=summary[:LOG_SUMMARY_MAX_LENGTH], success=success)


def _link_down_error(state: Dict[str, Any]) -> str:
    """Describe a CN105 link the agent reports as down.

    Args:
        state: The agent's `state` object.

    Returns:
        Error text naming the agent's own reason (`link_error`) when it gives one.

    """
    reason: str = str(state.get("link_error") or "the indoor unit is not answering")
    return f"Pi reachable, but the CN105 link to the indoor unit is down: {reason}"


def describe_restart(ota_result: Dict[str, Any]) -> str:
    """Summarise whether an OTA push restarted the agent, and why not when it did not.

    Args:
        ota_result: Successful OTA result (the agent's `/api/ota/update` reply).

    Returns:
        `agent restarting`, or `agent NOT restarted: <reason>`.

    """
    if ota_result.get("restarting") is True:
        return "agent restarting"
    reason: str = str(ota_result.get("restart_skipped_reason") or "the agent gave no reason")
    return f"agent NOT restarted: {reason}"


def _state_confirmed(unit: ACUnit) -> bool:
    """Check whether the unit's last agent reply carried AC state the indoor unit (or a simulator) confirmed.

    Args:
        unit: Unit updated from an agent reply.

    Returns:
        True if the CN105 link is up or the agent is simulated.

    """
    return unit.cn105_connected or unit.mock_mode


def _unanswered_readings(state: Dict[str, Any]) -> List[str]:
    """Return the readings an agent's state lists as unanswered.

    Args:
        state: The agent's `state` object.

    Returns:
        The known names from `state["unanswered"]`, in its order; empty for agents older than 0.1.6, which
        do not send the field, and for a value that is not a list.

    """
    raw: Any = state.get("unanswered")
    if not isinstance(raw, list):
        return []
    return [name for name in raw if isinstance(name, str) and name in READING_WORDS]


def _unanswered_note(readings: Sequence[str]) -> str:
    """Say on the card which readings the indoor unit did not answer, and what the value shown for them is.

    The words hold when the unit has never answered: the card then shows a placeholder.

    Args:
        readings: Names from `_unanswered_readings`, at least one.

    Returns:
        Text such as `The indoor unit did not answer the agent's last room temperature (0x03) request (or has
        not been asked for it since the agent started); the room temperature shown is the last one stored, or a
        placeholder if the unit has never reported one (the CN105 link is up)`.

    """
    one: bool = len(readings) == 1
    requests: str = " or ".join(READING_WORDS[name] for name in readings)
    shown: str = " and ".join(READING_WORDS[name].split(" (", 1)[0] for name in readings)
    request_word, pronoun, value, placeholder, reported = (
        ("request", "it", "is the last one", "a placeholder", "one")
        if one
        else ("requests", "them", "are the last ones", "placeholders", "them")
    )
    return (
        f"The indoor unit did not answer the agent's last {requests} {request_word} (or has not been asked for "
        f"{pronoun} since the agent started); the {shown} shown {value} stored, or {placeholder} if the unit has "
        f"never reported {reported} (the CN105 link is up)"
    )


def is_unanswered_note(text: str) -> bool:
    """Check whether a unit's `last_error` is only the note naming unanswered readings, not an error.

    Args:
        text: A unit's `last_error`.

    Returns:
        True if `text` is exactly a note `_unanswered_note` writes, for any one or two of the readings in any order.

    """
    return any(
        text == _unanswered_note(list(readings))
        for count in range(1, len(READING_WORDS) + 1)
        for readings in itertools.permutations(READING_WORDS, count)
    )


def _setpoint_step(state: Dict[str, Any]) -> float:
    """Return the setpoint step an agent reports for its indoor unit.

    Args:
        state: The agent's `state` object.

    Returns:
        `state["target_temp_step"]` when it is 0.5 or 1.0; else 0.5, as for an agent that does not send it.

    """
    step: Any = state.get("target_temp_step")
    if isinstance(step, (int, float)) and not isinstance(step, bool) and step in (0.5, 1.0):
        return float(step)
    return DEFAULT_TARGET_TEMP_STEP


def _applied_unconfirmed(data: Dict[str, Any]) -> bool:
    """Check whether an agent reply is its `202` for a command the unit acknowledged but did not confirm.

    Args:
        data: Decoded agent reply.

    Returns:
        True if the reply has `applied` true and `confirmed` false.

    """
    return data.get("applied") is True and data.get("confirmed") is False


def _unconfirmed_note(data: Dict[str, Any]) -> str:
    """Say in the command log why an agent's `202` was not confirmed, and whether a refresh can tell more.

    Args:
        data: The agent's decoded `202` reply.

    Returns:
        `sent; this unit does not report its wide vane` when every unconfirmed field is one the unit's
        settings reply does not carry (no refresh can show it), else `applied, not confirmed: refresh
        before retrying` (also for agents older than 0.1.4, which do not list the fields).

    """
    unconfirmed: Any = data.get("unconfirmed")
    unreported: Any = data.get("unreported")
    if isinstance(unconfirmed, list) and isinstance(unreported, list) and unconfirmed:
        if set(map(str, unconfirmed)) <= set(map(str, unreported)):
            words: str = " or ".join(str(name).replace("_", " ") for name in unreported)
            return f"sent; this unit does not report its {words}"
    return "applied, not confirmed: refresh before retrying"


def _keep_unconfirmed_reason(unit: ACUnit, data: Dict[str, Any]) -> None:
    """Keep the agent's reason on the card after its `202` for a command the unit did not confirm.

    With the CN105 link down the card already names the link's reason. When the unit answered both
    read-backs but still reported other settings, the link is up and the stored settings are what the
    unit reported, so without this the card (and the dashboard's reply) would look like a success. The
    reason also replaces a note naming unanswered readings: the command did not succeed, so that note is
    not what the card shows.

    Args:
        unit: Unit just updated from the `202` reply.
        data: The agent's decoded `202` reply.

    """
    if unit.last_error and not is_unanswered_note(unit.last_error):
        return
    unit.last_error = str(data.get("error") or "The command was applied but the indoor unit did not confirm it")
    unit.save(update_fields=["last_error", "updated_at"])


def _apply_agent_response_to_unit(unit: ACUnit, data: Dict[str, Any]) -> ACUnit:
    """Update and save an `ACUnit` record from an agent's JSON status payload.

    The AC settings and `last_synced_at` change only when the reply is confirmed (CN105 link up,
    or a simulator). A real agent whose link is down reports cached values the indoor unit never
    confirmed, so the last confirmed settings are kept and only the link state, versions, GPIO
    telemetry and the agent's reason are stored. A reading a confirmed reply lists in `state.unanswered`
    keeps the value stored before, and the card names it (`_unanswered_note`) in place of an empty
    `last_error`; a `202`'s reason replaces that note afterwards (`_keep_unconfirmed_reason`).
    Only the columns the reply set are written: the row's other columns may have changed since `unit` was read.

    Args:
        unit: `ACUnit` instance to update.
        data: Decoded JSON response from `/api/state` or `/api/toggle`.

    Returns:
        Saved `ACUnit` instance.

    """
    state: Dict[str, Any] = data.get("state", {})
    # Only `led_state` is read: other keys (such as a 0.1.2 agent's button fields) are ignored, and a
    # missing or non-object `gpio` counts as empty instead of marking a reachable Pi as unreachable.
    raw_gpio: Any = data.get("gpio")
    gpio: Dict[str, Any] = raw_gpio if isinstance(raw_gpio, dict) else {}

    unit.cn105_connected = bool(state.get("connected", False))
    unit.mock_mode = bool(state.get("mock_mode", False))
    confirmed: bool = _state_confirmed(unit)
    unanswered: List[str] = _unanswered_readings(state) if confirmed else []
    changed: List[str] = [*REPLY_FIELDS]
    if confirmed:
        changed.extend(CONFIRMED_FIELDS)
        unit.power = state.get("power", unit.power)
        unit.mode = state.get("mode", unit.mode)
        unit.target_temp = float(state.get("target_temp", unit.target_temp))
        unit.target_temp_step = _setpoint_step(state)
        # The agent keeps an unanswered reading at its last value, which is its default if the unit never
        # answered it (or not since the agent started); the value stored here is the better last one.
        if "room_temp" not in unanswered:
            unit.room_temp = float(state.get("room_temp", unit.room_temp))
            changed.append("room_temp")
        unit.fan_speed = str(state.get("fan_speed", unit.fan_speed))
        unit.vane = str(state.get("vane", unit.vane))
        unit.wide_vane = str(state.get("wide_vane", unit.wide_vane))
        if "operating" not in unanswered:
            unit.operating = bool(state.get("operating", False))
            changed.append("operating")
        # The card's age describes the settings shown, so it moves only with confirmed state.
        unit.last_synced_at = timezone.now()
    else:
        # Nothing is known about the compressor while the indoor unit does not answer.
        unit.operating = False
        changed.append("operating")

    unit.led_state = bool(gpio.get("led_state", unit.power == "ON"))
    # agent_version is the code on the Pi's disk; running_version is the code its process loaded.
    unit.agent_version = str(data.get("agent_version", unit.agent_version or compute_agent_version()))
    # Older agents do not report it; empty means unknown.
    unit.running_version = str(data.get("running_version") or "")

    unit.is_online = True
    # A reachable agent whose indoor unit does not answer keeps the agent's reason on the card; a confirmed reply
    # names the readings it lists as unanswered there, or clears it.
    if not confirmed:
        unit.last_error = _link_down_error(state)
    else:
        unit.last_error = _unanswered_note(unanswered) if unanswered else ""
    unit.save(update_fields=changed)
    return unit


@dataclass
class _PollReply:
    """What one agent answered to a poll or an OTA push: its JSON object, or the exception that stopped the call.

    For an HTTP error reply, `error_body` holds its decoded JSON body, read on the pool thread.
    """

    data: Dict[str, Any] = field(default_factory=dict)
    error: Optional[Exception] = None
    error_body: Optional[Dict[str, Any]] = None


def _poll_timeout(refresh: bool) -> float:
    """Return the socket timeout of a state poll.

    Args:
        refresh: Whether the agent is asked to query CN105 first.

    Returns:
        `REFRESH_TIMEOUT_SECONDS` for a refresh, else `DEFAULT_TIMEOUT_SECONDS`.

    """
    return REFRESH_TIMEOUT_SECONDS if refresh else DEFAULT_TIMEOUT_SECONDS


def _ask_agent(method: str, url: str, timeout: float, payload: Optional[Dict[str, Any]] = None) -> _PollReply:
    """Send one agent a request; network only, so it may run on a pool thread.

    It never touches the database or a model instance: the caller stores the reply in its own thread.

    Args:
        method: HTTP verb.
        url: The agent's URL.
        timeout: Socket timeout in seconds.
        payload: Request body, if any.

    Returns:
        The decoded reply, or the exception raised while fetching it.

    """
    try:
        return _PollReply(data=_http_json(method, url, payload=payload, timeout=timeout))
    except urllib.error.HTTPError as exc:
        # Read the error body here, inside the round's deadline, not later on the request's thread: urllib
        # raises as soon as the status line and headers arrive, and a body that stalls would hold that thread.
        return _PollReply(error=exc, error_body=_http_error_body(exc))
    except Exception as exc:
        return _PollReply(error=exc)


def _store_poll_reply(unit: ACUnit, reply: _PollReply, refresh: bool, started: datetime) -> ACUnit:
    """Store one agent's poll reply on its unit, or the failure, in the calling thread.

    Nothing is stored when the unit's settings were confirmed after the poll had started (a command or a poll of
    another process): the reply or failure may be older than what the row holds.

    Args:
        unit: The unit that was polled.
        reply: What its agent answered.
        refresh: Whether the agent was asked to query CN105 first (also for the simulator fallback).
        started: When the poll was started.

    Returns:
        Updated `ACUnit` instance, or the newer row as it is stored.

    """
    newer: Optional[ACUnit] = ACUnit.objects.filter(pk=unit.pk, last_synced_at__gt=started).first()
    # A time still to come was stored before the clock was set back (a VM's, at start-up) and tells nothing.
    if newer is not None and newer.last_synced_at is not None and newer.last_synced_at <= timezone.now():
        return newer
    failure: Optional[Exception] = reply.error
    if failure is None:
        try:
            return _apply_agent_response_to_unit(unit, reply.data)
        except Exception as exc:
            # A reply that cannot be stored (a field of the wrong type, say) counts as an invalid reply.
            failure = exc
    if _allow_local_fallback(unit, failure):
        sim: AgentRuntime = _get_local_simulator(unit)
        return _apply_agent_response_to_unit(unit, sim.get_payload(refresh=refresh))
    _record_failure(unit, failure, "Poll", _poll_timeout(refresh), body=reply.error_body)
    return unit


def _state_url(unit: ACUnit, refresh: bool) -> str:
    """Return a unit's agent state URL.

    Args:
        unit: Unit to poll.
        refresh: Whether to ask the agent to query CN105 first.

    Returns:
        `http://<host>:<port>/api/state`, with `?refresh=1` for a refresh.

    """
    qs: str = "?refresh=1" if refresh else ""
    return f"http://{unit.host}:{unit.port}/api/state{qs}"


def fetch_unit_state(unit: ACUnit, refresh: bool = True) -> ACUnit:
    """Poll a Raspberry Pi Zero 2 W node for its current CN105 and GPIO state.

    Args:
        unit: `ACUnit` instance to poll.
        refresh: Whether to ask the agent to query CN105 over UART before responding.

    Returns:
        Updated `ACUnit` instance.

    """
    started: datetime = timezone.now()
    timeout: float = _poll_timeout(refresh)
    reply: _PollReply = _ask_in_time(partial(_ask_agent, "GET", _state_url(unit, refresh), timeout), timeout)
    return _store_poll_reply(unit, reply, refresh, started)


def fetch_units_state(units: Sequence[ACUnit], refresh: bool = True) -> List[ACUnit]:
    """Poll several nodes at once and store their replies in order, as `fetch_unit_state` does for one.

    The HTTP calls run on up to `MAX_PARALLEL_POLLS` pool threads, each with its own timeout, so the
    whole poll takes about as long as the slowest agent, and never longer than its deadline
    (`_poll_deadline`): an agent whose reply is not complete by then is stored as timed out, and its
    connection is cut; a unit whose call had not started is stored as not asked.
    The pool threads fetch the JSON, including an HTTP error reply's body, so nothing waits on the
    network afterwards. Every database read and write (storing a reply, a failure, the simulator
    fallback) happens in the calling thread, unit by unit in the order given.

    Args:
        units: Units to poll, in the order their results are stored and returned.
        refresh: Whether to ask each agent to query CN105 over UART before responding.

    Returns:
        The updated units, in the order given.

    """
    if not units:
        return []
    started: datetime = timezone.now()
    timeout: float = _poll_timeout(refresh)
    calls: List[Callable[[], _PollReply]] = [
        partial(_ask_agent, "GET", _state_url(unit, refresh), timeout) for unit in units
    ]
    replies: List[_PollReply] = _ask_at_once(calls, _poll_deadline(len(units), timeout))
    return [_store_poll_reply(unit, reply, refresh, started) for unit, reply in zip(units, replies)]


def _ask_at_once(calls: Sequence[Callable[[], _PollReply]], deadline: float) -> List[_PollReply]:
    """Run agent calls on up to `MAX_PARALLEL_POLLS` pool threads and give up on the unfinished at the deadline.

    Args:
        calls: The calls, at least one; network only.
        deadline: How long all of them together may take, in seconds.

    Returns:
        One reply per call, in the order given (`_finished_reply`).

    """
    agent_calls: List[_AgentCall] = [_AgentCall(call) for call in calls]
    pool: ThreadPoolExecutor = ThreadPoolExecutor(
        max_workers=min(MAX_PARALLEL_POLLS, len(calls)), thread_name_prefix="agent-call"
    )
    try:
        futures: List[Future[_PollReply]] = [pool.submit(call) for call in agent_calls]
        wait(futures, timeout=deadline)
        # Never wait here for a call that is still running, and drop the calls that have not started.
        pool.shutdown(wait=False, cancel_futures=True)
        return [_finished_reply(future, deadline) for future in futures]
    finally:
        for call in agent_calls:
            call.give_up()


def _ask_in_time(call: Callable[[], _PollReply], timeout: float) -> _PollReply:
    """Make one agent call and give up when it takes too long as a whole, the name lookup included.

    Args:
        call: The call; network only.
        timeout: Its socket timeout in seconds.

    Returns:
        The agent's reply; a `PollDeadlineError` when it is not complete after the time to connect, one full read
        timeout and `POLL_DEADLINE_MARGIN_SECONDS`.

    """
    (reply,) = _ask_at_once([call], _connect_timeout(timeout) + timeout + POLL_DEADLINE_MARGIN_SECONDS)
    return reply


def _finished_reply(future: Future[_PollReply], deadline: float) -> _PollReply:
    """Give one call's reply once the round's deadline has passed and its pool has been shut down.

    Args:
        future: The call's future.
        deadline: The round's deadline in seconds.

    Returns:
        The agent's reply; else a `PollDeadlineError`, marked not started when the call was still queued
        (`shutdown(cancel_futures=True)` cancels only calls that never started).

    """
    if future.cancelled():
        return _PollReply(error=PollDeadlineError(deadline, started=False))
    if not future.done():
        return _PollReply(error=PollDeadlineError(deadline))
    return future.result()


def _poll_deadline(count: int, timeout: float) -> float:
    """Return how long a poll of, or an OTA push to, several agents may take in all.

    Args:
        count: Number of units asked.
        timeout: Time allowed for each call.

    Returns:
        One `timeout` per round of `MAX_PARALLEL_POLLS` units plus `POLL_DEADLINE_MARGIN_SECONDS`, at most
        `MAX_POLL_SECONDS`.

    """
    rounds: int = -(-count // MAX_PARALLEL_POLLS)
    return min(rounds * timeout + POLL_DEADLINE_MARGIN_SECONDS, MAX_POLL_SECONDS)


def _simulate_command(unit: ACUnit, changes: Dict[str, Any], summary: str, source: str) -> ACUnit:
    """Apply a command to the unit's local simulator, answering bad input like a real agent.

    Args:
        unit: Target `ACUnit` instance.
        changes: Control fields to apply.
        summary: Audit log summary of the command.
        source: Audit log source tag.

    Returns:
        Updated `ACUnit` instance.

    """
    sim: AgentRuntime = _get_local_simulator(unit)
    try:
        sim.cn105.apply_settings(
            power=changes.get("power"),
            mode=changes.get("mode"),
            target_temp=changes.get("target_temp"),
            fan_speed=changes.get("fan_speed"),
            vane=changes.get("vane"),
            wide_vane=changes.get("wide_vane"),
        )
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        # A real agent rejects such input with HTTP 400 and stays online; do the same here.
        unit.is_online = True
        unit.last_error = f"Command failed: simulator for {unit.host}:{unit.port} rejected it: {exc}"
        unit.save(update_fields=["is_online", "last_error", "updated_at"])
        _log(unit, f"{source} (sim)", f"{summary} (FAILED: {exc})", False)
        return unit
    updated: ACUnit = _apply_agent_response_to_unit(unit, sim.get_payload(refresh=False))
    _log(updated, f"{source} (sim)", summary, True)
    return updated


def send_unit_command(
    unit: ACUnit,
    changes: Dict[str, Any],
    source: str = "webui",
) -> ACUnit:
    """Send a state update command to the Raspberry Pi Zero 2 W agent.

    Args:
        unit: Target `ACUnit` instance.
        changes: Dictionary of control fields (`power`, `mode`, `target_temp`, etc.).
        source: Audit log source tag (`webui`, `schedule`).

    Returns:
        Updated `ACUnit` instance.

    """
    url: str = f"http://{unit.host}:{unit.port}/api/state"
    summary_parts: list[str] = [f"{k}={v}" for k, v in changes.items() if v is not None]
    summary: str = ", ".join(summary_parts) or "state update"

    reply: _PollReply = _ask_in_time(
        partial(_ask_agent, "POST", url, COMMAND_TIMEOUT_SECONDS, changes), COMMAND_TIMEOUT_SECONDS
    )
    data: Dict[str, Any] = reply.data
    try:
        if reply.error is not None:
            raise reply.error
        updated: ACUnit = _apply_agent_response_to_unit(unit, data)
    except Exception as exc:
        if _allow_local_fallback(unit, exc):
            return _simulate_command(unit, changes, summary, source)
        error: str = _record_failure(unit, exc, "Command", COMMAND_TIMEOUT_SECONDS, body=reply.error_body)
        _log(unit, source, f"{summary} (FAILED: {error})", False)
        return unit
    if _applied_unconfirmed(data):
        # HTTP 202: most likely applied, but the unit's read-back did not show it; the card shows why.
        _keep_unconfirmed_reason(updated, data)
        _log(updated, source, f"{summary} ({_unconfirmed_note(data)})", False)
        return updated
    if not _state_confirmed(updated):
        # The agent answered, but the indoor unit did not confirm anything.
        _log(updated, source, f"{summary} (FAILED: {updated.last_error})", False)
        return updated
    _log(updated, source, summary, True)
    return updated


def _post_agent_toggle(unit: ACUnit, source: str, action: str) -> ACUnit:
    """Ask the agent to toggle power from the indoor unit's own power state (`POST /api/toggle`).

    The agent reads the unit's settings (`0x02`) before it toggles, so a change made with the IR
    remote is respected; the WebUI's stored power may be stale.

    Args:
        unit: Target `ACUnit` instance.
        source: Audit log source tag.
        action: Short action name used in error messages.

    Returns:
        Updated `ACUnit` instance.

    """
    url: str = f"http://{unit.host}:{unit.port}/api/toggle"
    # No body: the agent accepts a bodiless POST (Content-Length: 0).
    reply: _PollReply = _ask_in_time(partial(_ask_agent, "POST", url, COMMAND_TIMEOUT_SECONDS), COMMAND_TIMEOUT_SECONDS)
    data: Dict[str, Any] = reply.data
    try:
        if reply.error is not None:
            raise reply.error
        updated: ACUnit = _apply_agent_response_to_unit(unit, data)
    except Exception as exc:
        if _allow_local_fallback(unit, exc):
            sim: AgentRuntime = _get_local_simulator(unit)
            sim.cn105.toggle_power()
            updated = _apply_agent_response_to_unit(unit, sim.get_payload(refresh=False))
            _log(updated, f"{source} (sim)", f"Toggled power -> {updated.power}", True)
            return updated
        error: str = _record_failure(unit, exc, action, COMMAND_TIMEOUT_SECONDS, body=reply.error_body)
        # The error already starts with "Toggle failed:".
        _log(unit, source, error, False)
        return unit
    if _applied_unconfirmed(data):
        # HTTP 202: the stored power is the last confirmed one, so name the power the agent sent.
        _keep_unconfirmed_reason(updated, data)
        requested: Any = data.get("requested")
        power: str = str(requested.get("power") or "?") if isinstance(requested, dict) else "?"
        _log(updated, source, f"Toggled power -> {power} ({_unconfirmed_note(data)})", False)
        return updated
    if not _state_confirmed(updated):
        # The agent answered, but the indoor unit did not confirm a new power state.
        _log(updated, source, f"{action} failed: {updated.last_error}", False)
        return updated
    _log(updated, source, f"Toggled power -> {updated.power}", True)
    return updated


def toggle_unit_power(unit: ACUnit, source: str = "webui") -> ACUnit:
    """Toggle power `ON` or `OFF` on the Raspberry Pi Zero 2 W agent, starting from the indoor unit's state.

    The agent decides the new power after reading the unit (`POST /api/toggle`), so a WebUI row
    made stale by the IR remote cannot send the unit's current power again.

    Args:
        unit: Target `ACUnit` instance.
        source: Audit log source label.

    Returns:
        Updated `ACUnit` instance.

    """
    return _post_agent_toggle(unit, source, "Toggle")


def push_unit_ota_update(unit: ACUnit, restart: bool = True) -> Dict[str, Any]:
    """Push the local `rpi_agent/*.py` code bundle Over-The-Air (OTA) to a Raspberry Pi Zero 2 W node.

    Args:
        unit: Target `ACUnit` to update over Wi-Fi HTTP.
        restart: Whether the remote Raspberry Pi Zero 2 W should restart its daemon after applying.

    Returns:
        The push's result (`_store_ota_reply`).

    """
    bundle: Dict[str, Any] = collect_agent_bundle()
    call: Callable[[], _PollReply] = partial(_ask_agent_ota, _ota_url(unit), bundle, restart)
    return _store_ota_reply(unit, _ask_in_time(call, OTA_TIMEOUT_SECONDS), bundle)


def push_units_ota_update(units: Sequence[ACUnit], restart: bool = True) -> Dict[str, Dict[str, Any]]:
    """Push the local code bundle to several nodes at once and store the results in order.

    As in `fetch_units_state`, only the HTTP calls run on pool threads, and the push as a whole has a deadline.
    A push still running then is stored as failed although its Pi may yet install the bundle; the next poll
    shows the version the Pi has.

    Args:
        units: Units to update, in the order their results are stored.
        restart: Whether each agent should restart after applying.

    Returns:
        Unit slug -> the push's result (`_store_ota_reply`), for every unit.

    """
    if not units:
        return {}
    bundle: Dict[str, Any] = collect_agent_bundle()
    calls: List[Callable[[], _PollReply]] = [partial(_ask_agent_ota, _ota_url(unit), bundle, restart) for unit in units]
    # Connecting counts too, so that an agent that accepts late still has its whole read timeout.
    call_seconds: float = _connect_timeout(OTA_TIMEOUT_SECONDS) + OTA_TIMEOUT_SECONDS
    replies: List[_PollReply] = _ask_at_once(calls, _poll_deadline(len(units), call_seconds))
    return {unit.slug: _store_ota_reply(unit, reply, bundle) for unit, reply in zip(units, replies)}


def _ota_url(unit: ACUnit) -> str:
    """Return a unit's agent OTA URL.

    Args:
        unit: Unit to update.

    Returns:
        `http://<host>:<port>/api/ota/update`.

    """
    return f"http://{unit.host}:{unit.port}/api/ota/update"


def _ask_agent_ota(url: str, bundle: Dict[str, Any], restart: bool) -> _PollReply:
    """Send one agent the code bundle; network only, so it may run on a pool thread.

    Args:
        url: The agent's OTA URL.
        bundle: What `collect_agent_bundle` returned.
        restart: Whether the agent should restart after applying.

    Returns:
        The decoded reply, or the exception raised while pushing.

    """
    return _ask_agent("POST", url, OTA_TIMEOUT_SECONDS, payload={"files": bundle["files"], "restart": restart})


def _store_ota_reply(unit: ACUnit, reply: _PollReply, bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Store and log what one agent answered to an OTA push, or the failure, in the calling thread.

    A successful push clears the card's stored error, except a note naming readings the indoor unit did not answer
    (`is_unanswered_note`), which stays until a refresh shows the readings again.

    Args:
        unit: The unit whose agent was sent the bundle.
        reply: What its agent answered.
        bundle: The bundle that was sent.

    Returns:
        Dictionary with `ok`, `new_version`, `updated_files`, `restarting` and
        `restart_skipped_reason` (why the agent did not restart, empty when it does), or
        `ok: false` and `error` (including the agent's own reason, such as a syntax error in a
        bundled file).

    """
    res: Dict[str, Any] = reply.data
    if reply.error is not None:
        if _allow_local_fallback(unit, reply.error):
            sim: AgentRuntime = _get_local_simulator(unit)
            unit = _apply_agent_response_to_unit(unit, sim.get_payload(refresh=False))
            unit.agent_version = str(bundle["version"])
            unit.save(update_fields=["agent_version", "updated_at"])
            sim_result: Dict[str, Any] = {
                "ok": True,
                "updated_files": list(bundle["files"].keys()),
                "previous_version": bundle["version"],
                "new_version": bundle["version"],
                "restarting": False,
                "restart_skipped_reason": (
                    f"no agent listens at {unit.host}:{unit.port}; the local simulator stood in, "
                    "so nothing was installed"
                ),
            }
            _log(
                unit,
                "ota (sim)",
                f"OTA update simulated ({len(bundle['files'])} files -> version {bundle['version']}); "
                f"{describe_restart(sim_result)}",
                True,
            )
            return sim_result
        error: str = _record_failure(unit, reply.error, "OTA update", OTA_TIMEOUT_SECONDS, body=reply.error_body)
        _log(unit, "ota", f"OTA update FAILED: {error}", False)
        return {"ok": False, "error": error}

    if res.get("ok") is False:
        error = f"OTA update failed: agent at {unit.host}:{unit.port} reported: {res.get('error') or 'ok=false'}"
        unit.is_online = True
        unit.last_error = error
        unit.save(update_fields=["is_online", "last_error", "updated_at"])
        _log(unit, "ota", error, False)
        return {**res, "ok": False, "error": error}

    new_ver: str = str(res.get("new_version", bundle["version"]))
    unit.agent_version = new_ver
    # A restarting agent loads the new files; until the next poll its running version is unknown.
    unit.running_version = "" if res.get("restarting") is True else str(res.get("running_version") or "")
    unit.is_online = True
    # An OTA reply says nothing of the indoor unit: a note naming readings it did not answer stays on the card beside
    # the values it explains (a restarted agent lists both readings again until a refresh asks); any other error goes.
    if not is_unanswered_note(unit.last_error):
        unit.last_error = ""
    # last_synced_at is left alone: an OTA reply carries no AC state, so it is not a poll.
    unit.save(update_fields=["agent_version", "running_version", "is_online", "last_error", "updated_at"])
    # An agent that already has every file as sent installs none of them.
    files: str = f"{len(bundle['files'])} files" + (", already installed" if res.get("updated_files") == [] else "")
    _log(
        unit,
        "ota",
        f"OTA update pushed ({files} -> version {new_ver}); {describe_restart(res)}",
        True,
    )
    return res
