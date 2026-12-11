"""GPIO controller for the status LED of a Raspberry Pi Zero 2 W node.

The only GPIO part is the Everlight MV5754A red diffused 5 mm LED, driven through a YAGEO
CFR-25JB-52-1K 1 kOhm resistor (default: BCM GPIO17 / physical pin 11, returning to GND on pin 9).
The design has no physical switch; power is toggled from the WebUI or with `POST /api/toggle`.

The controller's lock is held only while a pin is written, never while the LED is kept in a state
for some time, so `set_led` (called by the CN105 controller while it holds its own lock) never waits
for an activity pulse or an LED test.

Automatically falls back to a virtual GPIO state when running on non-RPi hosts.
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from typing import Any, Dict

logger: logging.Logger = logging.getLogger(__name__)

# The LED test blinks the LED this many times, lit and dark for these durations (about 1.8 s in all).
LED_TEST_BLINKS: int = 3
LED_TEST_ON_SECONDS: float = 0.3
LED_TEST_OFF_SECONDS: float = 0.3
# An activity pulse inverts the LED for this long.
ACTIVITY_PULSE_SECONDS: float = 0.06


class LedTestResult(enum.Enum):
    """What `GPIOController.blink_test` did."""

    BLINKED = "blinked"
    VIRTUAL_GPIO = "virtual_gpio"
    ALREADY_RUNNING = "already_running"


class GPIOController:
    """Controls the MV5754A red indicator LED."""

    def __init__(self, led_pin: int = 17, mock: bool = False) -> None:
        """Set up the LED, falling back to a virtual pin when gpiozero is unavailable.

        Args:
            led_pin: BCM GPIO pin driving the MV5754A LED through its 1 kOhm resistor.
            mock: Whether virtual GPIO was explicitly requested.

        """
        self.led_pin: int = led_pin
        self.mock: bool = mock

        # The state the LED shows when nothing else is using it: ON when the power last read from the unit was ON.
        self.led_state: bool = False

        self._led_device: Any = None
        # Guards `led_state`, `_test_running` and every pin write; never held across a sleep.
        self._lock: threading.Lock = threading.Lock()
        # While an LED test runs it alone drives the pin; it writes `led_state` when it ends.
        self._test_running: bool = False
        # Lets activity pulses show one after another; only pulse threads take it, and before `_lock`.
        self._pulse_lock: threading.Lock = threading.Lock()

        self._setup_hardware()

    def _setup_hardware(self) -> None:
        """Attach the LED through gpiozero, or log why virtual GPIO is used instead."""
        if self.mock:
            logger.info("GPIO initialized in MOCK mode (LED=GPIO%d)", self.led_pin)
            return

        try:
            from gpiozero import LED  # type: ignore

            self._led_device = LED(self.led_pin)
            logger.info("Hardware GPIO initialized via gpiozero (LED=GPIO%d)", self.led_pin)
        except Exception as exc:
            # Mock mode was not requested here, so a dead LED on real hardware must stand out.
            logger.warning(
                "gpiozero hardware unavailable (%s); using virtual GPIO state: the LED will not work.",
                exc,
            )
            self.mock = True

    def _write_pin_locked(self, on: bool) -> None:
        """Drive the LED pin while holding `self._lock`; does nothing with virtual GPIO.

        Args:
            on: True to light the LED.

        """
        if self._led_device is None:
            return
        if on:
            self._led_device.on()
        else:
            self._led_device.off()

    def set_led(self, on: bool) -> None:
        """Set the MV5754A indicator LED state (`True` = ON, `False` = OFF).

        During an LED test the state is only stored, and the test shows it when it ends.

        Args:
            on: Desired LED illumination state.

        """
        with self._lock:
            self.led_state = bool(on)
            if not self._test_running:
                self._write_pin_locked(self.led_state)

    def pulse_activity(self) -> None:
        """Briefly invert the LED to indicate serial TX/RX activity or an OTA install.

        Returns at once; the pulse runs on its own thread. Pulses show one after another, and a pulse
        does nothing while an LED test runs.
        """

        def _blink() -> None:
            """Invert the LED for `ACTIVITY_PULSE_SECONDS`, then show the stored state again."""
            with self._pulse_lock:
                with self._lock:
                    if self._led_device is None or self._test_running:
                        return
                    self._led_device.toggle()
                time.sleep(ACTIVITY_PULSE_SECONDS)
                with self._lock:
                    # An LED test that started meanwhile owns the pin and restores it itself.
                    if not self._test_running:
                        self._write_pin_locked(self.led_state)

        threading.Thread(target=_blink, daemon=True).start()

    def blink_test(self) -> LedTestResult:
        """Blink the LED `LED_TEST_BLINKS` times, then show the state that `set_led` last stored.

        A dark LED goes on for `LED_TEST_ON_SECONDS`, then off for `LED_TEST_OFF_SECONDS`; a lit LED goes
        off, then on. Either is repeated `LED_TEST_BLINKS` times, so both show that many blinks, and the
        last stored state is written at the end (even if it is already showing). The lock is taken only for
        each pin write. Meanwhile `set_led` only stores its state and activity pulses do nothing, so
        neither disturbs the pattern or waits for it. CN105 is never touched. Only one test runs at a
        time: a call made while one is running returns at once without blinking. The stored state is
        written at the end even if driving the pin fails part-way.

        Returns:
            `BLINKED` after the pattern on a real LED pin; `VIRTUAL_GPIO` at once, without blinking,
            with virtual GPIO; `ALREADY_RUNNING` at once, without blinking, while another test runs.

        Raises:
            Exception: Whatever the gpiozero pin raised part-way (an lgpio error), after the restore.

        """
        with self._lock:
            if self._led_device is None:
                return LedTestResult.VIRTUAL_GPIO
            if self._test_running:
                return LedTestResult.ALREADY_RUNNING
            self._test_running = True
            started_lit: bool = self.led_state
        try:
            for _ in range(LED_TEST_BLINKS):
                for lit in (not started_lit, started_lit):
                    with self._lock:
                        self._write_pin_locked(lit)
                    time.sleep(LED_TEST_ON_SECONDS if lit else LED_TEST_OFF_SECONDS)
        finally:
            with self._lock:
                # Cleared first, so a failing restore write cannot leave every later test refused.
                self._test_running = False
                restored: str = "ON" if self.led_state else "OFF"
                self._write_pin_locked(self.led_state)
        logger.info(
            "LED test: blinked GPIO%d %d times, then restored it to %s", self.led_pin, LED_TEST_BLINKS, restored
        )
        return LedTestResult.BLINKED

    def to_dict(self) -> Dict[str, Any]:
        """Return a serializable dictionary of the LED pin and state.

        Returns:
            Dictionary with `led_pin`, `led_state` and `mock_mode` (virtual GPIO in use).

        """
        return {
            "led_pin": self.led_pin,
            "led_state": self.led_state,
            "mock_mode": self.mock,
        }
