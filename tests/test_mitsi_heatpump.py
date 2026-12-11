"""Check `ac_control.mitsi.HeatPump`: connecting, the read loop, decoding, the history, wanted state, timing and `main`.

The heat pump runs on a `ScriptedPort` (reads return what the test fed, writes are recorded) and a `FakeClock`, so
nothing waits. Literal frames are real captures (MQMitsi's README, MitsubishiCN105ESPHome/MitsubishiCN105ESPHome)
or what the saved `mitsi.py` wrote, as quoted in `tests/pi_standalone/test_cn105_minisplitpi_frames.py`; synthetic
frames get the reference checksum from `tests/mitsi_support.py`.

"""

from __future__ import annotations

import copy
import logging
import runpy
import subprocess
import sys
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

import ac_control.mitsi
from ac_control.mitsi import HeatPump, Packet, mitsi, open_serial
from tests.mitsi_support import (
    REPORTED,
    FakeClock,
    ScriptedPort,
    StubSerialModule,
    make_frame,
    room_reply,
    settings_reply,
)

CONNECT: bytes = bytes.fromhex("fc5a013002ca01a8")
INFO_02: bytes = bytes.fromhex("fc42013010" + "02" + "00" * 15 + "7b")
INFO_03: bytes = bytes.fromhex("fc42013010" + "03" + "00" * 15 + "7a")
# MQMitsi README.md: replies of a real unit, printed as "HP Packet: <type> : <data> : <checksum>".
README_CONNECT_ACK: bytes = bytes.fromhex("fc7a01300100" + "54")
README_ROOM_20: bytes = bytes.fromhex("fc62013010" + "0300000a0000a8" + "00" * 9 + "a8")
README_SETTINGS_ON_COOL_20: bytes = bytes.fromhex("fc62013010" + "02000001030b0000000003a800000000" + "a1")
README_ROOM_21: bytes = bytes.fromhex("fc62013010" + "0300000b0000aa" + "00" * 9 + "a5")
README_SETTINGS_OFF_COOL_22: bytes = bytes.fromhex("fc62013010" + "0200000003090000000003ac00000000" + "a0")
# MQMitsi README.md, mqmitsi after {"power": "ON", "temp": "18.0"} with power already ON.
README_SENT_18_C: bytes = bytes.fromhex("fc41013010" + "0104000000" + "0d" + "00" * 10 + "6c")
# MitsubishiCN105ESPHome/MitsubishiCN105ESPHome real captures
# (tests/pi_standalone/test_cn105_reference_frames.py names each one).
ECHAVET_FAN2_SWING: bytes = bytes.fromhex("fc62013010" + "02000001011a03070000" + "03ab00000000" + "87")
ECHAVET_OFF_AUTO_22_VANE_1: bytes = bytes.fromhex("fc62013010" + "02000000080900010000" + "03ac00000000" + "9a")
# Synthetic 0x06 status replies whose byte sums end in 0xFF and 0x00: checksums 0xFD and 0xFC.
STATUS_CHECKSUM_FD: bytes = bytes.fromhex("fc62013010" + "0600005901" + "00" * 11 + "fd")
STATUS_CHECKSUM_FC: bytes = bytes.fromhex("fc62013010" + "0600005a01" + "00" * 11 + "fc")
# Synthetic: mode byte 0x09 (HEAT with the i-see bit), which mitsi.py cannot decode.
ISEE_HEAT_21_5: bytes = bytes.fromhex("fc62013010" + "02000001091a0000000003ab00000000" + "89")

# What the saved mitsi.py decoded from the README's settings replies and the MitsubishiCN105ESPHome captures
# (to_dict()).
DECODED: list[tuple[bytes, dict[str, object]]] = [
    (
        README_SETTINGS_ON_COOL_20,
        {"power": "ON", "mode": "COOL", "temp": 20, "fan": "AUTO", "vane": "AUTO", "dir": "|"},
    ),
    (
        README_SETTINGS_OFF_COOL_22,
        {"power": "OFF", "mode": "COOL", "temp": 22, "fan": "AUTO", "vane": "AUTO", "dir": "|"},
    ),
    (ECHAVET_FAN2_SWING, {"power": "ON", "mode": "HEAT", "temp": 21.5, "fan": "2", "vane": "SWING", "dir": "|"}),
    (ECHAVET_OFF_AUTO_22_VANE_1, {"power": "OFF", "mode": "AUTO", "temp": 22, "fan": "AUTO", "vane": "1", "dir": "|"}),
]

# Set packets the saved mitsi.py wrote for one change from the state {"power": "OFF", "mode": "COOL", "temp": 22,
# "fan": "AUTO", "vane": "AUTO", "dir": "|", "room_temp": 20} updated with `current`, after set(wanted).
MITSI_SET_FRAMES: list[tuple[dict[str, Any], dict[str, object], str]] = [
    ({}, {"power": "ON"}, "fc41013010010100010000000000000000000000007b"),
    ({"power": "ON"}, {"power": "OFF"}, "fc41013010010100000000000000000000000000007c"),
    ({}, {"mode": "HEAT"}, "fc41013010010200000100000000000000000000007a"),
    ({}, {"mode": "DRY"}, "fc410130100102000002000000000000000000000079"),
    ({}, {"mode": "FAN"}, "fc410130100102000007000000000000000000000074"),
    ({}, {"mode": "AUTO"}, "fc410130100102000008000000000000000000000073"),
    ({"mode": "HEAT"}, {"mode": "COOL"}, "fc410130100102000003000000000000000000000078"),
    ({}, {"temp": "16"}, "fc4101301001040000000f000000000000000000006a"),
    ({}, {"temp": "16.5"}, "fc4101301001040000001f000000000000000000005a"),
    ({}, {"temp": "18"}, "fc4101301001040000000d000000000000000000006c"),
    ({}, {"temp": "21.5"}, "fc4101301001040000001a000000000000000000005f"),
    ({"temp": 24}, {"temp": "22"}, "fc410130100104000000090000000000000000000070"),
    ({}, {"temp": "22.5"}, "fc410130100104000000190000000000000000000060"),
    ({}, {"temp": "24"}, "fc410130100104000000070000000000000000000072"),
    ({}, {"temp": "30.5"}, "fc410130100104000000110000000000000000000068"),
    ({}, {"temp": "31"}, "fc410130100104000000000000000000000000000079"),
    ({}, {"temp": "31.5"}, "fc410130100104000000100000000000000000000069"),
    ({}, {"fan": "QUIET"}, "fc410130100108000000000100000000000000000074"),
    ({}, {"fan": "1"}, "fc410130100108000000000200000000000000000073"),
    ({}, {"fan": "2"}, "fc410130100108000000000300000000000000000072"),
    ({}, {"fan": "3"}, "fc410130100108000000000500000000000000000070"),
    ({}, {"fan": "4"}, "fc41013010010800000000060000000000000000006f"),
    ({"fan": "2"}, {"fan": "AUTO"}, "fc410130100108000000000000000000000000000075"),
    ({}, {"vane": "1"}, "fc41013010011000000000000100000000000000006c"),
    ({}, {"vane": "2"}, "fc41013010011000000000000200000000000000006b"),
    ({}, {"vane": "3"}, "fc41013010011000000000000300000000000000006a"),
    ({}, {"vane": "4"}, "fc410130100110000000000004000000000000000069"),
    ({}, {"vane": "5"}, "fc410130100110000000000005000000000000000068"),
    ({}, {"vane": "SWING"}, "fc410130100110000000000007000000000000000066"),
    ({"vane": "3"}, {"vane": "AUTO"}, "fc41013010011000000000000000000000000000006d"),
    ({}, {"dir": "<<"}, "fc4101301001800000000000000000010000000000fc"),
    ({}, {"dir": "<"}, "fc4101301001800000000000000000020000000000fb"),
    ({"dir": ">"}, {"dir": "|"}, "fc4101301001800000000000000000030000000000fa"),
    ({}, {"dir": ">"}, "fc4101301001800000000000000000040000000000f9"),
    ({}, {"dir": ">>"}, "fc4101301001800000000000000000050000000000f8"),
    ({}, {"dir": "<>"}, "fc4101301001800000000000000000080000000000f5"),
    ({}, {"dir": "SWING"}, "fc41013010018000000000000000000c0000000000f1"),
    (
        {},
        {"power": "ON", "mode": "HEAT", "temp": "21.5", "fan": "2", "vane": "SWING"},
        "fc41013010011f0001011a0307000000000000000038",
    ),
    (
        {},
        {"power": "ON", "mode": "COOL", "temp": "24", "fan": "QUIET", "vane": "1"},
        "fc41013010011d000100070101000000000000000056",
    ),
    (
        {},
        {"power": "ON", "mode": "HEAT", "temp": "20.5", "fan": "4", "vane": "5", "dir": "<<"},
        "fc41013010019f0001011b06050000010000000000b5",
    ),
]
MITSI_CURRENT: dict[str, Any] = {
    "power": "OFF",
    "mode": "COOL",
    "temp": 22,
    "fan": "AUTO",
    "vane": "AUTO",
    "dir": "|",
    "room_temp": 20,
}


@pytest.fixture
def clock() -> FakeClock:
    """Return a clock at 1000 s.

    Returns:
        The clock.

    """
    return FakeClock()


@pytest.fixture
def port() -> ScriptedPort:
    """Return a port with nothing to read.

    Returns:
        The port.

    """
    return ScriptedPort()


@pytest.fixture
def heat_pump(port: ScriptedPort, clock: FakeClock) -> HeatPump:
    """Return a heat pump connected to the scripted port, with the connect frame already taken off the record.

    Args:
        port: The scripted port.
        clock: The fake clock.

    Returns:
        The heat pump.

    """
    hp: HeatPump = HeatPump("/dev/ttyAMA0", serial_factory=lambda name: port, clock=clock, sleep=clock.sleep)
    hp.connect()
    port.written.clear()
    port.written_types.clear()
    return hp


@pytest.fixture
def mitsi_logger() -> Iterator[logging.Logger]:
    """Give the module's logger back as it was after a test that runs `main()`, which adds a handler.

    Yields:
        The logger.

    """
    logger: logging.Logger = logging.getLogger("ac_control.mitsi.mitsi")
    level: int = logger.level
    handlers: list[logging.Handler] = list(logger.handlers)
    yield logger
    logger.setLevel(level)
    for handler in logger.handlers[:]:
        if handler not in handlers:
            logger.removeHandler(handler)


def drain(hp: HeatPump, port: ScriptedPort) -> int:
    """Call `loop()` until everything fed has been read.

    Args:
        hp: The heat pump.
        port: Its port.

    Returns:
        The number of `loop()` calls.

    """
    calls: int = 0
    while port.rx:
        hp.loop()
        calls += 1
    return calls


def messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the messages logged, in order.

    Args:
        caplog: The captured log.

    Returns:
        The messages.

    """
    return [record.getMessage() for record in caplog.records]


def test_a_new_heat_pump_knows_nothing_yet() -> None:
    """Every reported attribute is None, the state is dirty, and nothing has been sent or received."""
    hp: HeatPump = HeatPump()
    assert HeatPump.reported_attributes == ("power", "mode", "temp", "fan", "vane", "dir", "room_temp")
    assert hp.to_dict() == dict.fromkeys(REPORTED)
    assert list(hp.to_dict()) == list(REPORTED)
    assert hp.port is None
    assert hp.dirty is True
    assert hp.valid is False
    assert (hp.info_packet_index, hp.last_send, hp.current_packet) == (0, 0, None)
    assert (hp.packet_history, hp.wanted_state) == ({}, {})
    assert hp.start_packet.bytes == list(CONNECT)
    assert [packet.bytes for packet in hp.info_packets] == [list(INFO_02), list(INFO_03)]
    assert not hasattr(hp, "ser")
    assert hp.serial_factory is open_serial
    # The default clock and sleep look `time.time` and `time.sleep` up at each call, as the original does.
    with mock.patch("time.time", return_value=12.5), mock.patch("time.sleep") as patched_sleep:
        assert hp.clock() == 12.5
        hp.sleep(2)
    assert patched_sleep.call_args_list == [mock.call(2)]


def test_keywords_set_reported_attributes_except_room_temp() -> None:
    """Reported attributes can be given as keywords; others are ignored. Kept defect: `room_temp` is reset to None."""
    hp: HeatPump = HeatPump("/dev/ttyAMA0", **MITSI_CURRENT, colour="red")
    assert hp.to_dict() == {**MITSI_CURRENT, "room_temp": None}
    assert hp.port == "/dev/ttyAMA0"
    assert not hasattr(hp, "colour")
    assert hp.valid is False


def test_dirty_is_set_when_a_reported_attribute_changes_value(heat_pump: HeatPump) -> None:
    """Only a change of value of a reported attribute sets `dirty`; an equal value (22 and 22.0) does not.

    Args:
        heat_pump: The heat pump.

    """
    heat_pump.temp = 22
    heat_pump.dirty = False
    heat_pump.temp = 22.0
    heat_pump.info_packet_index = 1
    heat_pump.wanted_state = {"power": "ON"}
    assert heat_pump.dirty is False
    heat_pump.temp = 23
    assert heat_pump.dirty is True
    heat_pump.dirty = False
    heat_pump.room_temp = 20
    assert heat_pump.dirty is True


def test_to_dict_from_dict_and_valid() -> None:
    """`from_dict` sets the reported attributes it is given true values for; `valid` once none is None."""
    hp: HeatPump = HeatPump()
    hp.dirty = False
    hp.from_dict({"power": "ON", "mode": "", "temp": 0, "fan": None, "colour": "red"})
    assert hp.to_dict() == {**dict.fromkeys(REPORTED), "power": "ON"}
    assert hp.dirty is True
    assert not hasattr(hp, "colour")
    hp.from_dict({**MITSI_CURRENT, "power": "ON"})
    assert hp.to_dict() == {**MITSI_CURRENT, "power": "ON"}
    assert hp.valid is True
    hp.vane = None
    assert hp.valid is False


def test_connect_opens_the_port_and_sends_the_connect_frame(port: ScriptedPort) -> None:
    """`connect()` opens the named port with the factory and writes the connect frame once, as a `bytearray`.

    Args:
        port: The scripted port.

    """
    opened: list[str] = []

    def factory(name: str) -> ScriptedPort:
        """Record the name and hand out the port.

        Args:
            name: The device.

        Returns:
            The port.

        """
        opened.append(name)
        return port

    hp: HeatPump = HeatPump("/dev/ttyAMA0", serial_factory=factory)
    hp.connect()
    assert opened == ["/dev/ttyAMA0"]
    assert hp.ser is port
    assert port.written == [CONNECT]
    assert port.written_types == [bytearray]
    assert port.read_sizes == []


@pytest.mark.parametrize("name", [None, ""])
def test_connect_without_a_port_does_nothing(name: str | None) -> None:
    """Without a port name nothing is opened, and `loop()` then fails as in the original: there is no `ser`.

    Args:
        name: No port.

    """

    def factory(device: str) -> ScriptedPort:
        """Fail: nothing may be opened.

        Args:
            device: The device.

        Raises:
            AssertionError: Always.

        """
        raise AssertionError(device)

    hp: HeatPump = HeatPump(name, serial_factory=factory)
    hp.connect()
    assert not hasattr(hp, "ser")
    with pytest.raises(AttributeError):
        hp.loop()


def test_open_serial_opens_the_port_as_the_original(monkeypatch: pytest.MonkeyPatch) -> None:
    """`open_serial` calls `serial.Serial(port, 2400, parity=serial.PARITY_EVEN, timeout=0)` as `connect()` did.

    Args:
        monkeypatch: Puts a stand-in `serial` module in place.

    """
    stub: StubSerialModule = StubSerialModule()
    monkeypatch.setitem(sys.modules, "serial", stub)
    assert open_serial("/dev/ttyAMA0") is stub.port
    assert stub.opened == [(("/dev/ttyAMA0", 2400), {"parity": "E", "timeout": 0})]
    hp: HeatPump = HeatPump("/dev/serial0")
    hp.connect()
    assert stub.opened[-1] == (("/dev/serial0", 2400), {"parity": "E", "timeout": 0})
    assert stub.port.written == [CONNECT]


def test_open_serial_needs_pyserial_only_when_called(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without pyserial, opening a port fails with `ImportError`; everything else does not need it.

    Args:
        monkeypatch: Hides pyserial.

    """
    monkeypatch.setitem(sys.modules, "serial", None)
    with pytest.raises(ImportError):
        open_serial("/dev/ttyAMA0")
    hp: HeatPump = HeatPump("/dev/ttyAMA0")
    with pytest.raises(ImportError):
        hp.connect()


def test_the_package_imports_without_pyserial() -> None:
    """A fresh interpreter with pyserial blocked imports the package and builds frames; no module imports pyserial."""
    code: str = (
        "import sys\n"
        "sys.modules['serial'] = None\n"
        "import ac_control.mitsi, ac_control.mitsi.mitsi, ac_control.mitsi.mitsi_lookup\n"
        "print(ac_control.mitsi.HeatPump().start_packet)\n"
        "print(sys.modules['serial'])\n"
    )
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["0xfc,0x5a,0x01,0x30,0x02,0xca,0x01,0xa8", "None"]


def test_loop_reads_at_most_22_bytes(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """Each `loop()` reads once, up to 22 bytes, and leaves the rest for the next call.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    port.feed(README_SETTINGS_ON_COOL_20 + README_ROOM_20)
    heat_pump.loop()
    assert port.read_sizes == [22]
    assert len(port.rx) == 22
    assert heat_pump.room_temp is None
    heat_pump.loop()
    assert port.read_sizes == [22, 22]
    assert heat_pump.room_temp == 20


@pytest.mark.parametrize(("frame", "expected"), DECODED)
def test_settings_replies_decode_like_the_original(
    heat_pump: HeatPump, port: ScriptedPort, frame: bytes, expected: dict[str, object]
) -> None:
    """Real settings replies give what the saved `mitsi.py` gave from them.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        frame: A real settings reply.
        expected: What the original decoded.

    """
    port.feed(frame)
    drain(heat_pump, port)
    assert heat_pump.to_dict() == {**expected, "room_temp": None}
    assert {key: type(value) for key, value in heat_pump.to_dict().items()} == {
        key: type(value) for key, value in {**expected, "room_temp": None}.items()
    }


def test_the_readme_session_decodes_and_logs_as_the_readme_shows(
    heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture
) -> None:
    """The README's replies, in its order, log the README's lines and leave the README's state.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the debug log.

    """
    caplog.set_level(logging.DEBUG, logger="ac_control.mitsi.mitsi")
    port.feed(README_CONNECT_ACK + README_ROOM_21 + README_SETTINGS_OFF_COOL_22 + README_ROOM_21)
    drain(heat_pump, port)
    logged: list[str] = [message for message in messages(caplog) if not message.startswith("No packet")]
    assert logged == [
        "HP Packet: 0x7a : 00 : 0x54",
        "Temp Packet: 21",
        "HP Packet: 0x62 : 03,00,00,0b,00,00,aa,00,00,00,00,00,00,00,00,00 : 0xa5",
        "Set Packet: [('power', 'OFF'), ('mode', 'COOL'), ('temp', 22), ('fan', 'AUTO'), ('vane', 'AUTO'), "
        "('dir', '|')]",
        "HP Packet: 0x62 : 02,00,00,00,03,09,00,00,00,00,03,ac,00,00,00,00 : 0xa0",
        "Temp Packet: 21",
    ]
    assert heat_pump.to_dict() == {**MITSI_CURRENT, "room_temp": 21}
    assert heat_pump.valid is True


def test_room_temperature_reply(heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture) -> None:
    """Data byte 3 of a `0x03` reply is the room temperature (10 + byte), whole degrees; byte 6 is not read.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the miss.

    """
    port.feed(README_ROOM_20)
    drain(heat_pump, port)
    assert heat_pump.room_temp == 20
    port.feed(room_reply(room=0x1F, byte6=0xAF))
    drain(heat_pump, port)
    assert heat_pump.room_temp == 41
    port.feed(room_reply(room=0x20))
    drain(heat_pump, port)
    assert heat_pump.room_temp is None
    assert messages(caplog)[-1] == "Failed to lookup 32 from ROOM_TEMP"


def test_an_unknown_settings_byte_sets_its_attribute_to_none(
    heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture
) -> None:
    """Mode byte 0x09 (the i-see bit on HEAT): `mode` becomes None and the miss is logged; the rest decodes.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the miss.

    """
    heat_pump.mode = "COOL"
    port.feed(ISEE_HEAT_21_5)
    drain(heat_pump, port)
    assert heat_pump.to_dict() == {
        "power": "ON",
        "mode": None,
        "temp": 21.5,
        "fan": "AUTO",
        "vane": "AUTO",
        "dir": "|",
        "room_temp": None,
    }
    assert "Failed to lookup 9 from MODE" in messages(caplog)


def test_a_frame_split_across_reads_is_put_together(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """The frame being received is kept between `loop()` calls, down to one byte per call.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    port.feed(README_SETTINGS_ON_COOL_20[:7])
    heat_pump.loop()
    assert heat_pump.current_packet is not None
    assert heat_pump.current_packet.bytes == list(README_SETTINGS_ON_COOL_20[:7])
    assert heat_pump.current_packet.data_len == 0x10
    assert heat_pump.power is None
    for byte in README_SETTINGS_ON_COOL_20[7:]:
        port.feed([byte])
        heat_pump.loop()
    assert heat_pump.current_packet is None
    assert heat_pump.power == "ON"


def test_back_to_back_frames_in_one_read(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """A frame that starts in the same read as the end of another is read too.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    port.feed(README_CONNECT_ACK + README_ROOM_21 + README_SETTINGS_ON_COOL_20)
    assert drain(heat_pump, port) == 3
    assert sorted(heat_pump.packet_history) == [0x00, 0x02, 0x03]
    assert heat_pump.to_dict() == {
        "power": "ON",
        "mode": "COOL",
        "temp": 20,
        "fan": "AUTO",
        "vane": "AUTO",
        "dir": "|",
        "room_temp": 21,
    }


def test_noise_between_frames_ends_the_loop_call(
    heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture
) -> None:
    """Kept defect: a byte between frames that is not 0xFC ends `loop()` at once.

    The rest of that read is lost, and nothing is sent in that call even when it is time to send. Here a noise byte
    after the connect reply costs the settings reply that follows it in the same read, and its tail in the next.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the debug log.

    """
    caplog.set_level(logging.DEBUG, logger="ac_control.mitsi.mitsi")
    port.feed(README_CONNECT_ACK + b"\x00" + README_SETTINGS_ON_COOL_20)
    heat_pump.loop()
    assert 0x00 in heat_pump.packet_history
    assert messages(caplog)[-1] == "No packet!"
    assert len(port.rx) == 8
    assert port.written == []
    heat_pump.loop()
    assert port.rx == bytearray()
    assert port.written == []
    assert heat_pump.power is None
    assert 0x02 not in heat_pump.packet_history
    heat_pump.loop()
    assert port.written == [INFO_02]


def test_an_invalid_checksum_drops_the_frame(
    heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture
) -> None:
    """A complete frame with a wrong checksum is logged at INFO and dropped; the next frame is read normally.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the log.

    """
    caplog.set_level(logging.INFO, logger="ac_control.mitsi.mitsi")
    port.feed(README_SETTINGS_ON_COOL_20[:-1] + b"\xa2")
    heat_pump.loop()
    assert heat_pump.current_packet is None
    assert messages(caplog) == ["HP Packet Invalid"]
    port.feed(README_ROOM_20)
    drain(heat_pump, port)
    assert heat_pump.power is None
    assert sorted(heat_pump.packet_history) == [0x03]
    assert heat_pump.current_packet is None


def test_correction_a_0xfc_inside_a_frame_is_data(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """Correction 2: a reply holding 0xFC after its start byte is read whole; the original restarts and loses it.

    The status reply's checksum is 0xFC; the settings reply carries 0xFC in data byte 11 (not decoded).

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    settings: bytes = settings_reply(power=0x01, mode=0x01, temp=0x1A, byte11=0xFC)
    assert 0xFC in settings[1:]
    port.feed(STATUS_CHECKSUM_FC + settings)
    drain(heat_pump, port)
    assert heat_pump.packet_history[0x06].bytes == list(STATUS_CHECKSUM_FC)
    assert heat_pump.packet_history[0x02].bytes == list(settings)
    assert (heat_pump.power, heat_pump.mode, heat_pump.temp) == ("ON", "HEAT", 21.5)


def test_correction_a_frame_cut_short_by_another_runs_into_it(
    heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture
) -> None:
    """The cost of correction 2: a frame cut short is no longer dropped at the next 0xFC.

    The cut frame takes bytes of the next until its announced length is reached, fails its checksum and is dropped;
    the rest of the next frame is then noise. The original would have started again at the second 0xFC and read the
    second frame.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the log.

    """
    caplog.set_level(logging.DEBUG, logger="ac_control.mitsi.mitsi")
    port.feed(README_SETTINGS_ON_COOL_20[:10] + README_ROOM_20)
    drain(heat_pump, port)
    assert "HP Packet Invalid" in messages(caplog)
    assert heat_pump.packet_history == {}
    assert heat_pump.to_dict() == dict.fromkeys(REPORTED)


def test_correction_a_checksum_of_0xfd_to_0xff_is_valid(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """Correction 1 on receipt: the status reply with checksum 0xFD is kept; the original drops it as invalid.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    port.feed(STATUS_CHECKSUM_FD)
    drain(heat_pump, port)
    assert heat_pump.packet_history[0x06].bytes == list(STATUS_CHECKSUM_FD)


def test_packet_history_keeps_the_last_frame_per_data_byte_0(
    heat_pump: HeatPump, port: ScriptedPort, caplog: pytest.LogCaptureFixture
) -> None:
    """A frame is logged only when it differs from the last one with the same data byte 0, and then replaces it.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        caplog: Captures the debug log.

    """
    caplog.set_level(logging.DEBUG, logger="ac_control.mitsi.mitsi")
    port.feed(README_ROOM_20 + README_ROOM_20 + README_ROOM_21 + README_ROOM_21)
    drain(heat_pump, port)
    packets: list[str] = [message for message in messages(caplog) if message.startswith("HP Packet")]
    assert packets == [
        "HP Packet: 0x62 : 03,00,00,0a,00,00,a8,00,00,00,00,00,00,00,00,00 : 0xa8",
        "HP Packet: 0x62 : 03,00,00,0b,00,00,aa,00,00,00,00,00,00,00,00,00 : 0xa5",
    ]
    assert list(heat_pump.packet_history) == [0x03]
    stored: Packet = heat_pump.packet_history[0x03]
    assert stored.bytes == list(README_ROOM_21)
    assert stored.valid


def test_frames_are_decoded_by_data_byte_0_whatever_their_type(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """Kept as in the original: the type and the header bytes `0x01 0x30` are not checked.

    A `0x61` frame whose data byte 0 is 0x02 is decoded as settings, a frame with header `0x02 0x31` is accepted,
    and the connect reply (`0x7A`, data `00`) and a set reply (`0x61`, data `00`) share history slot 0.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    odd_type: bytes = make_frame(0x61, list(README_SETTINGS_ON_COOL_20[5:-1]))
    odd_header: bytes = make_frame(0x62, list(README_ROOM_21[5:-1]), header=(0x02, 0x31))
    set_ack: bytes = make_frame(0x61, [0x00] * 16)
    port.feed(odd_type + odd_header + README_CONNECT_ACK + set_ack)
    drain(heat_pump, port)
    assert (heat_pump.power, heat_pump.temp, heat_pump.room_temp) == ("ON", 20, 21)
    assert heat_pump.packet_history[0x00].bytes == list(set_ack)
    assert heat_pump.packet_history[0x02].type == 0x61


@pytest.mark.parametrize(
    "frame",
    [
        make_frame(0x7A, []),
        make_frame(0x62, [0x02, 0x00, 0x00, 0x01]),
        make_frame(0x62, [0x02] + [0x00] * 9),
        make_frame(0x62, [0x03, 0x00, 0x00]),
    ],
    ids=["no data", "settings, 4 data bytes", "settings, 10 data bytes", "room, 3 data bytes"],
)
def test_a_frame_too_short_to_decode_raises_index_error(heat_pump: HeatPump, port: ScriptedPort, frame: bytes) -> None:
    """Kept defect: a valid frame too short for its decoding raises `IndexError` out of `loop()`.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        frame: The short frame.

    """
    port.feed(frame)
    with pytest.raises(IndexError):
        heat_pump.loop()


def test_after_a_frame_too_short_to_decode_the_next_0xfc_starts_afresh(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """The frame whose decoding raised stays current; bytes after it extend it, and the next 0xFC starts afresh.

    The original does the same (it restarts at every 0xFC). The port's correction 2 keeps a 0xFC as data only
    inside the length a frame's header announced, so the stale frame does not swallow the replies that follow.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    short: bytes = make_frame(0x62, [0x03, 0x00, 0x00])
    port.feed(short)
    with pytest.raises(IndexError):
        heat_pump.loop()
    assert heat_pump.current_packet is not None
    assert heat_pump.current_packet.bytes == list(short)
    port.feed(b"\x00\x13" + README_ROOM_21)
    drain(heat_pump, port)
    assert heat_pump.room_temp == 21
    assert heat_pump.current_packet is None
    assert heat_pump.packet_history[0x03].bytes == list(README_ROOM_21)


def test_info_requests_alternate_more_than_a_second_apart(
    heat_pump: HeatPump, port: ScriptedPort, clock: FakeClock
) -> None:
    """The first `loop()` sends at once; then a request goes out only once more than 1 s has passed, 0x02 then 0x03.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        clock: The fake clock.

    """
    heat_pump.loop()
    assert port.written == [INFO_02]
    assert (heat_pump.last_send, heat_pump.info_packet_index) == (1000.0, 1)
    clock.advance(1.0)
    heat_pump.loop()
    assert port.written == [INFO_02]
    clock.advance(0.25)
    heat_pump.loop()
    assert port.written == [INFO_02, INFO_03]
    assert (heat_pump.last_send, heat_pump.info_packet_index) == (1001.25, 0)
    for _ in range(4):
        clock.advance(1.5)
        heat_pump.loop()
    assert port.written == [INFO_02, INFO_03, INFO_02, INFO_03, INFO_02, INFO_03]
    assert port.written_types == [bytearray] * 6
    assert clock.sleeps == []


def test_set_merges_into_the_wanted_state(heat_pump: HeatPump) -> None:
    """`set()` adds to the wanted state and overwrites what it names again; it sends nothing itself.

    Args:
        heat_pump: The heat pump.

    """
    heat_pump.set({"power": "ON", "temp": "22"})
    heat_pump.set({"temp": "23"})
    assert heat_pump.wanted_state == {"power": "ON", "temp": "23"}
    assert heat_pump.power is None


def test_a_wanted_change_is_sent_until_the_unit_reports_it(
    heat_pump: HeatPump, port: ScriptedPort, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    """The MQMitsi README's command: the set packet goes out, then the settings request after a 1 s sleep.

    It goes out again more than a second later while the unit still reports the old temperature, and once the unit
    reports 18 C the wanted state is cleared and the info requests carry on.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        clock: The fake clock.
        caplog: Captures the debug log.

    """
    caplog.set_level(logging.DEBUG, logger="ac_control.mitsi.mitsi")
    port.feed(README_SETTINGS_ON_COOL_20)
    heat_pump.loop()
    assert port.written == [INFO_02]
    heat_pump.set({"power": "ON", "temp": "18.0"})
    clock.advance(0.5)
    heat_pump.loop()
    assert port.written == [INFO_02]
    clock.advance(0.75)
    heat_pump.loop()
    assert port.written == [INFO_02, README_SENT_18_C, INFO_02]
    assert clock.sleeps == [1]
    assert (heat_pump.last_send, heat_pump.info_packet_index) == (1002.25, 1)
    assert "Sending packet: 0x41 : 01,04,00,00,00,0d,00,00,00,00,00,00,00,00,00,00 : 0x6c" in messages(caplog)
    assert heat_pump.temp == 20
    clock.advance(1.5)
    heat_pump.loop()
    assert port.written[3:] == [README_SENT_18_C, INFO_02]
    assert heat_pump.wanted_state == {"power": "ON", "temp": "18.0"}
    port.feed(make_frame(0x62, settings_data_for_18()))
    clock.advance(1.5)
    heat_pump.loop()
    assert heat_pump.temp == 18
    assert heat_pump.wanted_state == {}
    assert port.written[5:] == [INFO_03]
    assert clock.sleeps == [1, 1]


def settings_data_for_18() -> list[int]:
    """Return the README settings reply's data with the set temperature at 18 C (byte 5 0x0D, byte 11 0xA4).

    Returns:
        The data bytes.

    """
    data: list[int] = list(README_SETTINGS_ON_COOL_20[5:-1])
    data[5], data[11] = 0x0D, 0xA4
    return data


def test_a_wanted_value_outside_its_table_raises_until_cleared(
    heat_pump: HeatPump, port: ScriptedPort, clock: FakeClock
) -> None:
    """Kept defect: a wanted name the table lacks raises out of every `loop()` that is due to send; nothing is sent.

    Args:
        heat_pump: The heat pump.
        port: Its port.
        clock: The fake clock.

    """
    port.feed(README_SETTINGS_ON_COOL_20)
    heat_pump.loop()
    heat_pump.set({"mode": "cool"})
    for _ in range(2):
        clock.advance(1.5)
        with pytest.raises(KeyError, match="cool"):
            heat_pump.loop()
    assert port.written == [INFO_02]
    heat_pump.wanted_state = {"temp": "warm"}
    with pytest.raises(ValueError, match="could not convert"):
        heat_pump.loop()
    heat_pump.wanted_state = {}
    heat_pump.loop()
    assert port.written == [INFO_02, INFO_03]


def test_the_wanted_copy_leaves_the_heat_pump_alone(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """Working out a wanted change changes neither the reported attributes nor `dirty`.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    port.feed(README_SETTINGS_ON_COOL_20)
    heat_pump.loop()
    heat_pump.dirty = False
    heat_pump.set({"mode": "HEAT", "fan": "QUIET"})
    heat_pump.clock = lambda: 2000.0
    heat_pump.loop()
    assert (heat_pump.mode, heat_pump.fan, heat_pump.dirty) == ("COOL", "AUTO", False)
    assert port.written[-2:] == [make_frame(0x41, [0x01, 0x0A, 0x00, 0x00, 0x01, 0x00, 0x01] + [0x00] * 9), INFO_02]


@pytest.mark.parametrize(("current", "wanted", "frame"), MITSI_SET_FRAMES)
def test_diff_gives_the_set_packet_the_original_wrote(
    current: dict[str, Any], wanted: dict[str, object], frame: str
) -> None:
    """For each change, `diff()` builds the frame the saved `mitsi.py` wrote for it.

    Args:
        current: Changes to the base state before the command.
        wanted: The command, as `set()` is given it.
        frame: What the original wrote, in hex.

    """
    hp: HeatPump = HeatPump(**{**MITSI_CURRENT, **current})
    other: HeatPump = copy.copy(hp)
    other.from_dict(wanted)
    packet: Packet | None = hp.diff(other)
    assert packet is not None
    assert bytes(packet.bytes).hex() == frame


def test_diff_flags_only_what_differs() -> None:
    """Nothing different gives None; a None or false `other` gives None; a false wanted `temp` is not compared."""
    hp: HeatPump = HeatPump(**MITSI_CURRENT)
    same: HeatPump = HeatPump(**MITSI_CURRENT)
    assert hp.diff(same) is None
    assert hp.diff(None) is None
    same.temp = "22"
    assert hp.diff(same) is None
    same.temp = 0
    assert hp.diff(same) is None
    same.temp = 22.5
    packet: Packet | None = hp.diff(same)
    assert packet is not None
    assert packet.data == [0x01, 0x04, 0x00, 0x00, 0x00, 0x19] + [0x00] * 10


def test_diff_from_an_unknown_state_sends_everything() -> None:
    """From a heat pump that knows nothing, every wanted setting differs and is flagged."""
    other: HeatPump = HeatPump(**MITSI_CURRENT)
    packet: Packet | None = HeatPump().diff(other)
    assert packet is not None
    assert packet.data == [0x01, 0x9F, 0x00, 0x00, 0x03, 0x09, 0x00, 0x00, 0x00, 0x00, 0x03] + [0x00] * 5


def test_diff_raises_for_a_setting_outside_its_table() -> None:
    """A differing setting the table lacks raises `KeyError`, None included; a non-number temperature `ValueError`."""
    hp: HeatPump = HeatPump(**MITSI_CURRENT)
    outside: list[tuple[str, Any]] = [
        ("power", None),
        ("mode", "cool"),
        ("fan", 5),
        ("vane", "6"),
        ("dir", None),
        ("temp", 15),
    ]
    for name, value in outside:
        changed: dict[str, Any] = {**MITSI_CURRENT, name: value}
        with pytest.raises(KeyError) as raised:
            hp.diff(HeatPump(**changed))
        assert raised.value.args == ((15.0,) if name == "temp" else (value,))
    warm: dict[str, Any] = {**MITSI_CURRENT, "temp": "warm"}
    with pytest.raises(ValueError, match="could not convert"):
        hp.diff(HeatPump(**warm))


def test_correction_a_wide_vane_change_to_na_alone_can_be_sent(heat_pump: HeatPump, port: ScriptedPort) -> None:
    """Correction 1 in `loop()`: the set packet for `dir` "NA" alone ends in 0xFD and is written.

    The original computes -3 for it and `bytearray()` raises `ValueError`, so it never sends it.

    Args:
        heat_pump: The heat pump.
        port: Its port.

    """
    port.feed(README_SETTINGS_ON_COOL_20)
    heat_pump.loop()
    heat_pump.set({"dir": "NA"})
    heat_pump.clock = lambda: 2000.0
    heat_pump.loop()
    assert port.written[-2:] == [bytes.fromhex("fc41013010" + "0180" + "00" * 14 + "fd"), INFO_02]


def test_main_without_a_port_says_so(capsys: pytest.CaptureFixture[str], mitsi_logger: logging.Logger) -> None:
    """`main` with no port prints the original's message and returns 1, after setting DEBUG logging up.

    Args:
        capsys: Captures the output.
        mitsi_logger: The module's logger, restored afterwards.

    """
    assert mitsi.main(["mitsi.py"]) == 1
    assert capsys.readouterr().out == "Expected the first argument to be a serial port.\n"
    assert mitsi_logger.level == logging.DEBUG
    assert any(type(handler) is logging.StreamHandler for handler in mitsi_logger.handlers)


def test_main_logs_what_the_unit_sends_until_ctrl_c(
    port: ScriptedPort, capsys: pytest.CaptureFixture[str], mitsi_logger: logging.Logger
) -> None:
    """`main` opens the port, connects, loops with a 1 s sleep between calls, and returns 0 on Ctrl-C.

    Args:
        port: The scripted port.
        capsys: Captures the output and the log on stderr.
        mitsi_logger: The module's logger, restored afterwards.

    """
    clock: FakeClock = FakeClock()
    opened: list[str] = []
    sleeps: list[float] = []

    def factory(name: str) -> ScriptedPort:
        """Record the port's name and hand out the scripted port.

        Args:
            name: The device.

        Returns:
            The port.

        """
        opened.append(name)
        return port

    def sleep(seconds: float) -> None:
        """Move the clock on, and press Ctrl-C at the third sleep.

        Args:
            seconds: The sleep.

        Raises:
            KeyboardInterrupt: At the third sleep.

        """
        sleeps.append(seconds)
        clock.sleep(seconds)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    port.feed(README_CONNECT_ACK)
    assert mitsi.main(["mitsi.py", "/dev/ttyAMA0"], serial_factory=factory, sleep=sleep, clock=clock) == 0
    out, err = capsys.readouterr()
    assert out == "Exiting.\n"
    assert "HP Packet: 0x7a : 00 : 0x54\n" in err
    assert opened == ["/dev/ttyAMA0"]
    assert sleeps == [1, 1, 1]
    assert port.written == [CONNECT, INFO_02, INFO_03]


def test_python_dash_m_runs_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mitsi_logger: logging.Logger
) -> None:
    """`python -m ac_control.mitsi` runs `main` with the command line and exits with its result.

    Args:
        monkeypatch: Sets the command line.
        capsys: Captures the output.
        mitsi_logger: The module's logger, restored afterwards.

    """
    monkeypatch.setattr(sys, "argv", ["ac_control.mitsi"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("ac_control.mitsi", run_name="__main__")
    assert exited.value.code == 1
    assert capsys.readouterr().out == "Expected the first argument to be a serial port.\n"


def test_the_package_exports_the_public_names() -> None:
    """`ac_control.mitsi` exports the library's names, each the object its module defines."""
    assert sorted(ac_control.mitsi.__all__) == sorted(
        [
            "CONTROL_PACKET_POSITIONS",
            "CONTROL_PACKET_VALUES",
            "DIR",
            "FAN",
            "HEADER_LEN",
            "MODE",
            "POWER",
            "ROOM_TEMP",
            "SETTINGS_TABLES",
            "TEMP",
            "VANE",
            "HeatPump",
            "LookupDict",
            "Packet",
            "SerialFactory",
            "SerialPort",
            "main",
            "open_serial",
        ]
    )
    for name in ("HEADER_LEN", "HeatPump", "Packet", "SETTINGS_TABLES", "main", "open_serial"):
        assert getattr(ac_control.mitsi, name) is getattr(mitsi, name)
    assert mitsi.SETTINGS_TABLES == {
        "POWER": ac_control.mitsi.POWER,
        "MODE": ac_control.mitsi.MODE,
        "TEMP": ac_control.mitsi.TEMP,
        "FAN": ac_control.mitsi.FAN,
        "VANE": ac_control.mitsi.VANE,
        "DIR": ac_control.mitsi.DIR,
    }
