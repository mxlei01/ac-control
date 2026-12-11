"""GPIO tests for the Raspberry Pi agent: virtual-pin fallback, the LED-only controller and the LED test.

No gpiozero or GPIO hardware is needed: a stand-in gpiozero module offers only `LED`, so code that
still imports `Button` falls back to virtual pins and fails these tests. Nothing really sleeps: the
module's `time` is replaced, and the concurrency tests hold a sleep on an event and use real threads,
each joined with a timeout, so a lock held across a sleep fails a test instead of hanging it.

Run with `python -m unittest discover -s tests/pi_standalone -v` from the repository root.
"""

from __future__ import annotations

import functools
import logging
import sys
import threading
import types
import unittest
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple, Union
from unittest.mock import patch

_SRC_DIR: Path = Path(__file__).resolve().parents[2] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ac_control.rpi_agent import gpio_controller  # noqa: E402
from ac_control.rpi_agent.gpio_controller import GPIOController, LedTestResult  # noqa: E402

GPIO_LOGGER: str = "ac_control.rpi_agent.gpio_controller"
# One LED test as the pin sees it, before the final write: from a dark LED on 0.3 s and off 0.3 s,
# three times; from a lit LED off 0.3 s and on 0.3 s, three times.
PATTERN_FROM_DARK: List[str] = ["on", "off"] * 3
PATTERN_FROM_LIT: List[str] = ["off", "on"] * 3
# How long a call that must not wait for a sleeping LED test or pulse may take.
PROMPT_SECONDS: float = 1.0

LogEntry = Union[str, Tuple[str, float]]


class RecordingLED:
    """Stand-in for gpiozero's `LED` that records every call into a shared log."""

    def __init__(self, pin: int, log: List[LogEntry], fail_at_call: Optional[int] = None) -> None:
        """Remember the pin and where to record calls.

        Args:
            pin: BCM pin number.
            log: List that receives `"on"`, `"off"` and `"toggle"`.
            fail_at_call: 1-based number of the call that raises, like an lgpio error; None never raises.

        """
        self.pin: int = pin
        self.log: List[LogEntry] = log
        self.fail_at_call: Optional[int] = fail_at_call
        self.calls: int = 0

    def _record(self, name: str) -> None:
        """Record one call, raising on the configured call.

        Args:
            name: Method name.

        Raises:
            RuntimeError: On call number `fail_at_call`.

        """
        self.calls += 1
        if self.calls == self.fail_at_call:
            self.log.append(name + "!")
            raise RuntimeError("lgpio: GPIO busy")
        self.log.append(name)

    def on(self) -> None:
        """Record that the LED was switched on."""
        self._record("on")

    def off(self) -> None:
        """Record that the LED was switched off."""
        self._record("off")

    def toggle(self) -> None:
        """Record that the LED was inverted."""
        self._record("toggle")


def led_only_gpiozero(log: List[LogEntry], fail_at_call: Optional[int] = None) -> types.ModuleType:
    """Build a gpiozero stand-in that has `LED` and nothing else.

    Args:
        log: List that receives the LED's calls.
        fail_at_call: Passed on to `RecordingLED`.

    Returns:
        Module to install as `sys.modules["gpiozero"]`.

    """
    module: types.ModuleType = types.ModuleType("gpiozero")

    def make_led(pin: int) -> RecordingLED:
        """Create the recording LED for `pin`.

        Args:
            pin: BCM pin number.

        Returns:
            The stand-in LED.

        """
        return RecordingLED(pin, log, fail_at_call)

    module.__dict__["LED"] = make_led
    return module


class NoSleep:
    """Stand-in for the `time` module inside gpio_controller that records sleeps instead of sleeping."""

    def __init__(self, log: List[LogEntry]) -> None:
        """Record sleeps into the same log as the LED calls.

        Args:
            log: Shared call log.

        """
        self.log: List[LogEntry] = log

    def sleep(self, seconds: float) -> None:
        """Record a sleep without waiting.

        Args:
            seconds: Requested duration.

        """
        self.log.append(("sleep", seconds))


class ForbiddenSleep:
    """Stand-in for the `time` module that fails the test if anything sleeps."""

    def sleep(self, seconds: float) -> None:
        """Fail: virtual GPIO must answer the LED test at once.

        Args:
            seconds: Requested duration.

        Raises:
            AssertionError: Always.

        """
        raise AssertionError(f"slept {seconds} s with virtual GPIO")


class FirstSleepHook:
    """Stand-in for the `time` module inside gpio_controller that runs a function during the first sleep."""

    def __init__(self, hook: Callable[[], None]) -> None:
        """Remember what to run.

        Args:
            hook: Called once, from the sleeping thread, during the first sleep.

        """
        self.hook: Callable[[], None] = hook
        self.sleeps: int = 0

    def sleep(self, seconds: float) -> None:
        """Run the hook on the first call; never wait.

        Args:
            seconds: Requested duration (not waited).

        """
        self.sleeps += 1
        if self.sleeps == 1:
            self.hook()


class HeldSleep:
    """Stand-in for the `time` module whose first sleep waits until the test releases it."""

    def __init__(self) -> None:
        """Start with nobody sleeping and the sleep not released."""
        self.sleeping: threading.Event = threading.Event()
        self.release: threading.Event = threading.Event()

    def sleep(self, seconds: float) -> None:
        """Hold the first sleep until `release` is set; later sleeps return at once.

        Args:
            seconds: Requested duration (not waited).

        Raises:
            AssertionError: If the held sleep is not released within 10 s.

        """
        if self.sleeping.is_set():
            return
        self.sleeping.set()
        if not self.release.wait(10.0):
            raise AssertionError("the held sleep was never released")


def recording_threading(started: List[threading.Thread]) -> types.SimpleNamespace:
    """Build a stand-in for the `threading` module inside gpio_controller that keeps the threads it makes.

    Args:
        started: Receives every thread the controller creates (activity pulses), so a test can join them.

    Returns:
        Object exposing `Thread` and `Lock`.

    """

    def make_thread(**kwargs: Any) -> threading.Thread:
        """Create a real thread and remember it.

        Args:
            **kwargs: `threading.Thread` keyword arguments.

        Returns:
            The thread.

        """
        thread: threading.Thread = threading.Thread(**kwargs)
        started.append(thread)
        return thread

    return types.SimpleNamespace(Thread=make_thread, Lock=threading.Lock)


def run_on_thread(func: Callable[[], Any]) -> Tuple[threading.Thread, List[Any]]:
    """Start `func` on a daemon thread.

    Args:
        func: Function to call.

    Returns:
        The started thread and a list that receives the function's return value.

    """
    results: List[Any] = []

    def target() -> None:
        """Call the function and keep its result."""
        results.append(func())

    thread: threading.Thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, results


class VirtualGPIOFallbackTests(unittest.TestCase):
    """A dead LED on real hardware must show up in the journal."""

    def test_fallback_is_a_warning_when_mock_was_not_requested(self) -> None:
        """Without gpiozero and without --mock, the switch to virtual pins is logged at WARNING."""
        with patch.dict(sys.modules, {"gpiozero": None}), self.assertLogs(GPIO_LOGGER, level=logging.WARNING) as logs:
            gpio: GPIOController = GPIOController(mock=False)
        self.assertTrue(gpio.mock)
        self.assertTrue(gpio.to_dict()["mock_mode"])
        self.assertEqual(logs.records[0].levelno, logging.WARNING)
        self.assertIn("virtual GPIO", logs.records[0].getMessage())
        self.assertTrue(
            logs.records[0].getMessage().startswith("gpiozero hardware unavailable ("), logs.records[0].getMessage()
        )
        self.assertTrue(
            logs.records[0].getMessage().endswith("); using virtual GPIO state: the LED will not work."),
            logs.records[0].getMessage(),
        )

    def test_requested_mock_mode_is_not_a_warning(self) -> None:
        """When mock mode was requested, virtual pins are expected and logged at INFO only."""
        with self.assertNoLogs(GPIO_LOGGER, level=logging.WARNING):
            gpio: GPIOController = GPIOController(mock=True)
        self.assertTrue(gpio.to_dict()["mock_mode"])


class LedOnlyControllerTests(unittest.TestCase):
    """The controller drives one LED pin and nothing else: the design has no physical switch."""

    def test_led_only_gpiozero_is_enough_for_hardware_mode(self) -> None:
        """A gpiozero offering only `LED` gives real hardware mode; `to_dict` has exactly the LED keys."""
        log: List[LogEntry] = []
        with (
            patch.dict(sys.modules, {"gpiozero": led_only_gpiozero(log)}),
            self.assertLogs(GPIO_LOGGER, level=logging.INFO) as logs,
        ):
            gpio: GPIOController = GPIOController(mock=False)
        self.assertFalse(gpio.mock)
        self.assertEqual(gpio.to_dict(), {"led_pin": 17, "led_state": False, "mock_mode": False})
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("INFO", "Hardware GPIO initialized via gpiozero (LED=GPIO17)")],
        )
        self.assertEqual(log, [])
        gpio.set_led(True)
        self.assertEqual(gpio.to_dict(), {"led_pin": 17, "led_state": True, "mock_mode": False})
        self.assertEqual(log, ["on"])

    def test_requested_mock_names_the_led_pin_only(self) -> None:
        """The MOCK start-up line names the LED pin and no other pin."""
        with self.assertLogs(GPIO_LOGGER, level=logging.INFO) as logs:
            gpio: GPIOController = GPIOController(led_pin=22, mock=True)
        self.assertEqual([r.getMessage() for r in logs.records], ["GPIO initialized in MOCK mode (LED=GPIO22)"])
        self.assertEqual(gpio.to_dict(), {"led_pin": 22, "led_state": False, "mock_mode": True})

    def test_constructor_takes_no_switch_arguments(self) -> None:
        """The old switch parameters are gone, so a caller still passing them fails loudly."""
        # Typed as Any so the type checker lets the test make the calls that must fail.
        make: Any = GPIOController
        with self.assertRaises(TypeError):
            make(mock=True, button_pin=27)
        with self.assertRaises(TypeError):
            make(mock=True, on_button_press=lambda: None)
        gpio: GPIOController = GPIOController(mock=True)
        for name in ("button_pin", "button_press_count", "last_button_press", "simulate_button_press"):
            self.assertFalse(hasattr(gpio, name), name)


class GPIOTestCase(unittest.TestCase):
    """Shared fixture: a gpiozero that has only `LED`, recording every pin call into `self.log`."""

    def setUp(self) -> None:
        """Install the recording gpiozero stand-in."""
        self.log: List[LogEntry] = []
        self.enterContext(patch.dict(sys.modules, {"gpiozero": led_only_gpiozero(self.log)}))

    def hardware_gpio(self, lit: bool = False) -> GPIOController:
        """Create a controller on the recording LED, optionally lit, and empty the log.

        Args:
            lit: Whether the LED is first set ON, as while the unit reports power ON.

        Returns:
            A controller in hardware mode.

        """
        gpio: GPIOController = GPIOController(mock=False)
        self.assertFalse(gpio.mock)
        if lit:
            gpio.set_led(True)
        self.log.clear()
        return gpio

    def call_promptly(self, func: Callable[[], Any]) -> Any:
        """Call `func` on another thread and fail unless it returns within `PROMPT_SECONDS`.

        Args:
            func: A call that must not wait for a sleeping LED test or pulse.

        Returns:
            Its return value.

        """
        thread, results = run_on_thread(func)
        thread.join(PROMPT_SECONDS)
        self.assertFalse(thread.is_alive(), "the call waited for a sleeping LED test or pulse")
        return results[0]


class LedTestTests(GPIOTestCase):
    """`blink_test` shows three blinks from either LED state and ends on the state `set_led` stored last."""

    def start_held_test(self, gpio: GPIOController) -> Tuple[threading.Thread, List[Any], HeldSleep]:
        """Start an LED test on another thread and wait until it sleeps after its first pin write.

        Args:
            gpio: Controller to test.

        Returns:
            The test's thread, the list that receives its result, and the sleep that holds it.

        """
        held: HeldSleep = HeldSleep()
        self.enterContext(patch.object(gpio_controller, "time", held))
        # Released at the end of every test, so a failed assertion never leaves the LED test waiting.
        self.addCleanup(held.release.set)
        thread, results = run_on_thread(gpio.blink_test)
        self.assertTrue(held.sleeping.wait(5.0), "the LED test never slept")
        return thread, results, held

    def finish_held_test(self, thread: threading.Thread, results: List[Any], held: HeldSleep) -> Any:
        """Release a held LED test and wait for it to end.

        Args:
            thread: The test's thread.
            results: The list that receives its result.
            held: The sleep that holds it.

        Returns:
            The test's result.

        """
        held.release.set()
        thread.join(5.0)
        self.assertFalse(thread.is_alive(), "the LED test did not end")
        return results[0]

    def test_pattern_and_timing_from_a_dark_led(self) -> None:
        """A dark LED goes on 0.3 s and off 0.3 s three times, then shows the stored OFF, with one INFO line."""
        self.assertEqual(
            (
                gpio_controller.LED_TEST_BLINKS,
                gpio_controller.LED_TEST_ON_SECONDS,
                gpio_controller.LED_TEST_OFF_SECONDS,
            ),
            (3, 0.3, 0.3),
        )
        gpio: GPIOController = self.hardware_gpio()
        with (
            patch.object(gpio_controller, "time", NoSleep(self.log)),
            self.assertLogs(GPIO_LOGGER, level=logging.INFO) as logs,
        ):
            self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*(["on", ("sleep", 0.3), "off", ("sleep", 0.3)] * 3), "off"])
        self.assertFalse(gpio.led_state)
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("INFO", "LED test: blinked GPIO17 3 times, then restored it to OFF")],
        )

    def test_pattern_and_timing_from_a_lit_led(self) -> None:
        """A lit LED (the unit is ON) goes off 0.3 s and on 0.3 s three times, so it also shows three blinks."""
        gpio: GPIOController = self.hardware_gpio(lit=True)
        with (
            patch.object(gpio_controller, "time", NoSleep(self.log)),
            self.assertLogs(GPIO_LOGGER, level=logging.INFO) as logs,
        ):
            self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*(["off", ("sleep", 0.3), "on", ("sleep", 0.3)] * 3), "on"])
        self.assertTrue(gpio.led_state)
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in logs.records],
            [("INFO", "LED test: blinked GPIO17 3 times, then restored it to ON")],
        )

    def test_lit_and_dark_phases_take_their_own_durations(self) -> None:
        """Whatever the start, the LED stays lit for `LED_TEST_ON_SECONDS` and dark for `LED_TEST_OFF_SECONDS`."""
        self.enterContext(patch.object(gpio_controller, "LED_TEST_ON_SECONDS", 0.2))
        self.enterContext(patch.object(gpio_controller, "LED_TEST_OFF_SECONDS", 0.4))
        for lit, blink in (
            (False, ["on", ("sleep", 0.2), "off", ("sleep", 0.4)]),
            (True, ["off", ("sleep", 0.4), "on", ("sleep", 0.2)]),
        ):
            with self.subTest(start="lit" if lit else "dark"):
                gpio: GPIOController = self.hardware_gpio(lit)
                with patch.object(gpio_controller, "time", NoSleep(self.log)):
                    self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
                self.assertEqual(self.log, [*(blink * 3), "on" if lit else "off"])

    def test_set_led_during_a_test_is_shown_when_it_ends(self) -> None:
        """`set_led` mid-test only stores its state; the pattern goes on and the test ends on the last one stored."""
        cases: List[Tuple[bool, List[bool]]] = [
            (False, [True]),
            (True, [False]),
            (False, [True, False, True]),
            (True, [False, True, False]),
        ]
        for lit, requests in cases:
            with self.subTest(start="lit" if lit else "dark", requests=requests):
                gpio: GPIOController = self.hardware_gpio(lit)
                mid_test: List[Tuple[List[LogEntry], bool]] = []

                def change_mid_test(gpio: GPIOController = gpio, requests: List[bool] = requests) -> None:
                    """Ask for each LED state from other threads, then note the pin calls and the stored state.

                    Args:
                        gpio: Controller under test.
                        requests: States passed to `set_led`, in order.

                    """
                    for on in requests:
                        self.call_promptly(functools.partial(gpio.set_led, on))
                    mid_test.append((list(self.log), gpio.led_state))

                with patch.object(gpio_controller, "time", FirstSleepHook(change_mid_test)):
                    self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
                pattern: List[str] = PATTERN_FROM_LIT if lit else PATTERN_FROM_DARK
                # Only the test's first write had reached the pin when the states were stored.
                self.assertEqual(mid_test, [([pattern[0]], requests[-1])])
                self.assertEqual(self.log, [*pattern, "on" if requests[-1] else "off"])
                self.assertEqual(gpio.led_state, requests[-1])

    def test_activity_pulse_during_a_test_leaves_the_pin_alone(self) -> None:
        """A UART activity pulse during the test returns at once without inverting the LED."""
        gpio: GPIOController = self.hardware_gpio()
        pulses: List[threading.Thread] = []
        self.enterContext(patch.object(gpio_controller, "threading", recording_threading(pulses)))
        mid_test: List[List[LogEntry]] = []

        def pulse_mid_test() -> None:
            """Send an activity pulse, wait for its thread to finish, then note the pin calls."""
            gpio.pulse_activity()
            for thread in pulses:
                thread.join(PROMPT_SECONDS)
                self.assertFalse(thread.is_alive(), "the pulse waited for the LED test")
            mid_test.append(list(self.log))

        with patch.object(gpio_controller, "time", FirstSleepHook(pulse_mid_test)):
            self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
        self.assertEqual(len(pulses), 1)
        self.assertEqual(mid_test, [["on"]])
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "off"])

    def test_set_led_does_not_wait_for_a_sleeping_test(self) -> None:
        """While the test sleeps between two pin writes, `set_led` returns at once and leaves the pin alone."""
        gpio: GPIOController = self.hardware_gpio()
        thread, results, held = self.start_held_test(gpio)
        self.call_promptly(functools.partial(gpio.set_led, True))
        self.assertTrue(gpio.led_state)
        self.assertEqual(self.log, ["on"], "set_led wrote the pin during the test")
        self.assertIs(self.finish_held_test(thread, results, held), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "on"])

    def test_a_second_test_while_one_runs_returns_at_once(self) -> None:
        """Only one test runs at a time: another call returns ALREADY_RUNNING at once, blinking and logging nothing."""
        gpio: GPIOController = self.hardware_gpio()
        thread, results, held = self.start_held_test(gpio)
        with self.assertNoLogs(GPIO_LOGGER, level=logging.DEBUG):
            self.assertIs(self.call_promptly(gpio.blink_test), LedTestResult.ALREADY_RUNNING)
        self.assertEqual(self.log, ["on"])
        self.assertIs(self.finish_held_test(thread, results, held), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "off"])
        # Once it has ended, the next test runs in full (the held sleep now returns at once).
        self.log.clear()
        self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "off"])

    def test_a_pin_error_part_way_restores_and_frees_the_next_test(self) -> None:
        """An lgpio error in the second blink still writes the stored state and ends the test, so the next one runs."""
        self.enterContext(patch.dict(sys.modules, {"gpiozero": led_only_gpiozero(self.log, fail_at_call=5)}))
        self.enterContext(patch.object(gpio_controller, "LED_TEST_ON_SECONDS", 0.0))
        self.enterContext(patch.object(gpio_controller, "LED_TEST_OFF_SECONDS", 0.0))
        gpio: GPIOController = GPIOController(mock=False)
        gpio.set_led(True)
        self.assertEqual(self.log, ["on"])
        with (
            self.assertNoLogs(GPIO_LOGGER, level=logging.INFO),
            self.assertRaisesRegex(RuntimeError, "GPIO busy"),
        ):
            gpio.blink_test()
        # Call 1 was set_led; calls 2-4 are the first blink and the start of the second; call 5 fails.
        self.assertEqual(self.log, ["on", "off", "on", "off", "on!", "on"])
        self.assertTrue(gpio.led_state)
        # The test is over: set_led drives the pin again, and the next test runs in full.
        gpio.set_led(False)
        self.assertEqual(self.log[-1], "off")
        self.log.clear()
        self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "off"])

    def test_a_failing_final_write_still_ends_the_test(self) -> None:
        """If the final write itself fails, the error reaches the caller and the next test still runs."""
        self.enterContext(patch.dict(sys.modules, {"gpiozero": led_only_gpiozero(self.log, fail_at_call=7)}))
        self.enterContext(patch.object(gpio_controller, "LED_TEST_ON_SECONDS", 0.0))
        self.enterContext(patch.object(gpio_controller, "LED_TEST_OFF_SECONDS", 0.0))
        gpio: GPIOController = GPIOController(mock=False)
        with self.assertRaisesRegex(RuntimeError, "GPIO busy"):
            gpio.blink_test()
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "off!"])
        self.log.clear()
        self.assertIs(gpio.blink_test(), LedTestResult.BLINKED)
        self.assertEqual(self.log, [*PATTERN_FROM_DARK, "off"])

    def test_requested_mock_returns_at_once(self) -> None:
        """With requested mock mode nothing is driven, nothing sleeps and nothing is logged."""
        gpio: GPIOController = GPIOController(mock=True)
        with (
            patch.object(gpio_controller, "time", ForbiddenSleep()),
            self.assertNoLogs(GPIO_LOGGER, level=logging.DEBUG),
        ):
            self.assertIs(gpio.blink_test(), LedTestResult.VIRTUAL_GPIO)
        self.assertEqual(self.log, [])
        self.assertFalse(gpio.led_state)

    def test_gpiozero_fallback_returns_at_once(self) -> None:
        """After the gpiozero fallback the test also returns VIRTUAL_GPIO at once, without sleeping."""
        self.enterContext(patch.dict(sys.modules, {"gpiozero": None}))
        with self.assertLogs(GPIO_LOGGER, level=logging.WARNING):
            gpio: GPIOController = GPIOController(mock=False)
        self.assertTrue(gpio.mock)
        gpio.set_led(True)
        with (
            patch.object(gpio_controller, "time", ForbiddenSleep()),
            self.assertNoLogs(GPIO_LOGGER, level=logging.DEBUG),
        ):
            self.assertIs(gpio.blink_test(), LedTestResult.VIRTUAL_GPIO)
        self.assertEqual(self.log, [])
        self.assertTrue(gpio.led_state)


class ActivityPulseTests(GPIOTestCase):
    """An activity pulse inverts the LED for 60 ms and then shows the stored state; `set_led` never waits for it."""

    def setUp(self) -> None:
        """Keep every pulse thread so the tests can join them."""
        super().setUp()
        self.pulses: List[threading.Thread] = []
        self.enterContext(patch.object(gpio_controller, "threading", recording_threading(self.pulses)))

    def join_pulses(self) -> None:
        """Wait for every pulse thread to end."""
        for thread in self.pulses:
            thread.join(5.0)
            self.assertFalse(thread.is_alive(), "a pulse did not end")

    def test_pulse_inverts_then_shows_the_stored_state(self) -> None:
        """Each pulse toggles the pin, waits 60 ms, then writes the stored state."""
        gpio: GPIOController = self.hardware_gpio()
        with patch.object(gpio_controller, "time", NoSleep(self.log)):
            gpio.pulse_activity()
            self.join_pulses()
            self.assertEqual(self.log, ["toggle", ("sleep", 0.06), "off"])
            gpio.set_led(True)
            self.log.clear()
            gpio.pulse_activity()
            self.join_pulses()
        self.assertEqual(self.log, ["toggle", ("sleep", 0.06), "on"])

    def test_pulses_take_turns(self) -> None:
        """A pulse sent while another keeps the LED inverted waits for it, so each pulse is a separate blink."""
        gpio: GPIOController = self.hardware_gpio()
        held: HeldSleep = HeldSleep()
        self.enterContext(patch.object(gpio_controller, "time", held))
        self.addCleanup(held.release.set)
        gpio.pulse_activity()
        self.assertTrue(held.sleeping.wait(5.0), "the first pulse never slept")
        gpio.pulse_activity()
        # The second pulse must still be waiting for the first, so the pin has seen one toggle only.
        self.pulses[1].join(0.2)
        self.assertTrue(self.pulses[1].is_alive(), self.log)
        self.assertEqual(self.log, ["toggle"])
        held.release.set()
        self.join_pulses()
        self.assertEqual(self.log, ["toggle", "off", "toggle", "off"])

    def test_set_led_does_not_wait_for_a_sleeping_pulse(self) -> None:
        """While a pulse keeps the LED inverted, `set_led` returns at once; the pulse then shows the new state."""
        gpio: GPIOController = self.hardware_gpio()
        held: HeldSleep = HeldSleep()
        self.enterContext(patch.object(gpio_controller, "time", held))
        self.addCleanup(held.release.set)
        gpio.pulse_activity()
        self.assertTrue(held.sleeping.wait(5.0), "the pulse never slept")
        self.call_promptly(functools.partial(gpio.set_led, True))
        self.assertEqual(self.log, ["toggle", "on"])
        held.release.set()
        self.join_pulses()
        self.assertEqual(self.log, ["toggle", "on", "on"])

    def test_virtual_gpio_pulse_does_nothing(self) -> None:
        """With virtual GPIO a pulse writes nothing and never sleeps."""
        gpio: GPIOController = GPIOController(mock=True)
        with patch.object(gpio_controller, "time", ForbiddenSleep()):
            gpio.pulse_activity()
            self.join_pulses()
        self.assertEqual(self.log, [])


if __name__ == "__main__":
    unittest.main()
