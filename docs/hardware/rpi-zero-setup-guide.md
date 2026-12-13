# Setting up the Raspberry Pi Zero 2 W, and updating it remotely

> [!CAUTION]
> The Pi is set up on the desk, on USB power, **before** it is wired to the interface board. The buck converter then powers the Pi from an isolated bench supply during testing and from CN105 once installed. Never power the Pi from USB while its pin-4 wire is connected: USB and the unit's supply must never be connected together. While the controller is plugged into the unit, connect nothing else to the Pi. [All safety rules](./cn105-wiring.md#safety-rules)

Nothing here has run on a real Pi yet: the setup script and the agent are tested only on sample files and a simulated unit, so the outputs shown below are the expected ones, not copied from a Pi.

Where this page fits in the 19-step build (strict chronological order, no page jumps):

1. **Steps 1–2 on the desk**: sort the parts ([guide page 3: parts and how to tell them apart](./ac-control-soldering-and-setup-guide.pdf#page=3)), then flash, bootstrap, verify and power off the bare Pi on USB power (sections 1 to 4 below, and [guide page 4: set the Pi up on the desk](./ac-control-soldering-and-setup-guide.pdf#page=4)).
2. **Steps 3–12 on the bench** (guide pages 5 to 14): check the bare board at 100 %, print and tap the case, cut/tin and solder the board and cable, pass all twelve meter checks `K1` to `K12`, and assemble the case with the seven wires taped off the Pi.
3. **Steps 13–16 on the bench** (guide pages 15 to 18). Disconnect USB and keep the indoor unit separate. Test the buck with the isolated supply, measure the Pi load and verify F1 before fitting it. Retest through the fuse and remove the test gear and both Pi power wires. [Bench and fuse checks](./cn105-wiring.md#protecting-the-indoor-board)
4. **Steps 17–19 at the indoor unit, with the case's lid off until the end**: test first power without the Pi ([guide page 19: plug in and test first power](./ac-control-soldering-and-setup-guide.pdf#page=19)), plug the seven wires onto the Pi with the breaker off and check three pins ([guide page 20: plug the wires onto the Pi and check three pins](./ac-control-soldering-and-setup-guide.pdf#page=20)), then power on, commission over Wi-Fi and take two readings with the Pi running; only then screw the lid on and stick the case to the side of the unit (section 5 below, and [guide page 21: commission, then close the lid and fix the case](./ac-control-soldering-and-setup-guide.pdf#page=21); log on [guide page 22: troubleshooting and check log](./ac-control-soldering-and-setup-guide.pdf#page=22)).

## 1. What you need on the desk

- **A Raspberry Pi Zero 2 W with its 40-pin header fitted.** The plain Zero 2 W is sold with bare header holes; the "Zero 2 W with headers" model has the header fitted. If yours has bare holes, solder a 2×20, 2.54 mm male pin header into them, fitted the same way as on the "with headers" model, and look at every joint for bridges to its neighbours. The seven wires from the interface board plug onto this header. [Zero 2 W models](https://www.raspberrypi.com/products/raspberry-pi-zero-2-w/)
- **A microSD card** and a computer with a card reader.
- **A USB power supply with a micro-USB cable, for this setup only.** Raspberry Pi recommends its 12.5 W (5.1 V, 2.5 A) micro-USB supply for the Zero 2 W. It is never connected while the controller is on the indoor unit, and it is not part of the controller.
- **Your 2.4 GHz Wi-Fi.** The Zero 2 W has no 5 GHz radio.

Nothing is connected to the Pi's header during the setup.

A Pi Zero W, the board MiniSplitPi used, has the same 65 × 30 mm board, mounting holes and header, so it fits the same case and wiring. In Raspberry Pi Imager choose **Raspberry Pi Zero** and the 32-bit Lite image for it. It has one core, so the one-core limit below changes nothing on it.

## 2. Flash the microSD card

These labels match Raspberry Pi Imager 2. [Raspberry Pi getting-started guide](https://www.raspberrypi.com/documentation/computers/getting-started.html#imager-install)

1. Insert the microSD card into your computer and open **Raspberry Pi Imager**.
2. Device: **Raspberry Pi Zero 2 W**.
3. Operating system: **Raspberry Pi OS (other) → Raspberry Pi OS Lite (64-bit)**.
4. Storage: select the microSD card.
5. In the **Customisation** step, set:
   - **Hostname**: for example `ac-living-room` (or `ac-master-bedroom`).
   - **Localisation**: your capital city. This also sets the Wi-Fi regulatory domain.
   - **User**: username `pi` and a password. Keep the password requirement for `sudo`: Raspberry Pi advises against turning it off, and the commands below run `sudo` interactively.
   - **Wi-Fi**: your home network's SSID and password.
   - **Remote Access**: turn on **Enable SSH**, choose **Use public key authentication**, and paste your `~/.ssh/id_ed25519.pub` key.
6. Write the card and put it into the Pi. On the desk, with nothing on the header, connect the USB supply to the Pi's **PWR IN** socket. The first boot can take several minutes.

## 3. Run the setup script

Once the Pi has joined your Wi-Fi, run these from your `ac-control` checkout on your computer. The Pi never needs a monitor or keyboard.

```bash
# Copies src/ac_control/rpi_agent, deploy/ and requirements-rpi.txt to ~/.ac-control-setup on the Pi,
# then runs deploy/rpi-bootstrap.sh there with sudo.
make bootstrap-rpi RPI_HOST=pi@ac-living-room.lan
ssh -t pi@ac-living-room.lan 'sudo reboot'
```

A `.lan` name resolves only if your router registers DHCP host names under that suffix. Otherwise use the mDNS name (`pi@ac-living-room.local`) or the Pi's IP address in these and later commands.

The script prints its eight steps as `[1/8]` to `[8/8]`, and it can be run again safely:

1. Turns on the hardware UART in `config.txt` (`enable_uart=1`, `dtoverlay=disable-bt`), so that `/dev/serial0` is the PL011 on pins 8 and 10. The Pi's other UART, the mini UART, has no parity bit, and CN105 needs even parity.
2. Removes the serial console from `cmdline.txt`, so `/dev/serial0` carries only the CN105 protocol.
3. Limits Linux to one CPU core (below).
4. Turns off audio, camera detection and display detection in `config.txt`, for every Pi model.
5. Installs `python3-serial`, `python3-gpiozero` and `rsync` with apt.
6. Adds `pi` to the `dialout` and `gpio` groups and installs the sudoers rule that lets `pi` restart the agent without a password, for the SSH deploy targets.
7. Installs the agent under `/opt/ac-control/rpi_agent` and enables the `ac-rpi-agent` service and the `ac-wifi-watchdog` timer.
8. Reports that it is done. The changes take effect after the reboot.

### The one-core limit

**What it is.** Step 3 adds `maxcpus=1` to the single line of `/boot/firmware/cmdline.txt` (`/boot/cmdline.txt` on older images), so Linux starts one of the Zero 2 W's four cores.

**Why.** The installed Pi takes its power from the indoor unit's CN105 12 V pin, which has no published current rating. Mitsubishi's own CN105 interfaces draw at most 2 W from it. A Zero 2 W on four cores has been measured at about 2.3 W at full load and higher at its peaks; limited to one core its full-load draw roughly halves, and its idle draw hardly changes. Through the buck converter, one core works out at about 0.8 W idle and about 1.7 W with its processor busy from CN105 (the buck converter's datasheet shows about 75 to 80 % efficiency at these loads): calculated, not measured. Wi-Fi bursts may briefly take more than 2 W. The agent needs only one core. [The evidence](./cn105-wiring.md#powering-the-pi-from-cn105-evidence-and-what-is-unproven)

**How to check it.** After the reboot, `nproc` on the Pi prints `1`.

**The opt-out.** `AC_PI_ALL_CORES=1` makes the script skip the limit. It is only for a Pi that has its own power supply and is never powered by an indoor unit, such as a spare Pi kept on the desk for development; never use it on a controller. `make bootstrap-rpi` always applies the limit, so on such a Pi delete `maxcpus=1` from `cmdline.txt` by hand and reboot, and whenever you run the script again, run it on the Pi with the opt-out so that it does not add the limit back:

```bash
cd ~/.ac-control-setup && sudo env AC_PI_ALL_CORES=1 bash deploy/rpi-bootstrap.sh
```

With the opt-out the script leaves any `maxcpus=` value already in the file and says so, and its last line reminds you to power that Pi from its own supply. `nproc` then prints `4`.

## 4. Check the Pi on the desk

`/api/health` answers `"ok": true` whenever the agent is running, so read its other fields too, and check the UART settings on the Pi:

```bash
ssh pi@ac-living-room.lan nproc
curl http://ac-living-room.lan:8081/api/health
ssh pi@ac-living-room.lan 'ls -l /dev/serial0; grep -cE "console=(serial0|ttyAMA0|ttyS0)" /boot/firmware/cmdline.txt'
ssh pi@ac-living-room.lan 'journalctl -u ac-rpi-agent -b --no-pager | grep -iE "warning|error"'
ssh pi@ac-living-room.lan 'curl -fsS -X POST http://127.0.0.1:8081/api/led/test'
```

- `nproc` prints `1`.
- In the health reply, `mock_mode` is `false`, under `gpio`, `mock_mode` is `false`, and `baudrate` is `2400`. The agent simulates a unit only when it is started with `--mock` or `RPI_AGENT_MOCK`. If the GPIO library cannot be used, the agent falls back to virtual pins and logs a `gpiozero hardware unavailable` warning; the LED then does nothing.
- `"connected": false` is expected here, because no unit is attached: nothing answers the handshake. `link_error` reads `No valid 0x7A handshake reply from the indoor unit on /dev/serial0`. A `Cannot open CN105 UART /dev/serial0: …` error instead means the serial port cannot be used; the agent then stays up, refuses commands with HTTP 503 and tries the port again on later requests. It never switches to the simulator on its own.
- `/dev/serial0` points to `ttyAMA0`, and the `grep -c` count is `0`: no serial console is left in `cmdline.txt`. On older images the file is `/boot/cmdline.txt`. The health fields cannot detect a leftover serial console.
- The journal shows one expected warning each time the agent starts: `CN105 link down: No valid 0x7A handshake reply from the indoor unit on /dev/serial0`. A `Cannot open CN105 UART` error or a `gpiozero hardware unavailable` warning points to a setup fault. Look into any other warning or error too.
- The last command checks that the agent can drive GPIO17. There is no LED on the bare Pi yet, so nothing lights, but the reply comes after about two seconds and shows `"driven": true`. With virtual GPIO pins it comes at once with `"driven": false`, and `led_test_skipped_reason` says why. The real LED test is at commissioning, at the indoor unit.

Then power the Pi off and take it off USB:

```bash
ssh -t pi@ac-living-room.lan 'sudo poweroff'
```

Wait until the green light on the Pi has stopped, then unplug the USB cable. Leave USB disconnected through bench testing and installation.

> **Check before Step 3 (desk gate):** `nproc` printed `1`, `/dev/serial0` pointed to `ttyAMA0` with `0` serial consoles in `cmdline.txt`, `/api/health` showed `"mock_mode": false`, the LED test answered `"driven": true`, the green light on the Pi has stopped, and the USB cable is unplugged. Leave the microSD card in the Pi and move on to Step 3 (guide page 5, check the bare board and its holes).

## 5. Commissioning at the indoor unit

Complete Steps 3 to 18 first (guide pages 5 to 20). Only proceed with a verified and tested F1 installed. At the indoor unit, Step 17 ([guide page 19: plug in and test first power](./ac-control-soldering-and-setup-guide.pdf#page=19)) plugs into CN105 with the breaker off and checks the four DC voltages without the Pi, and Step 18 ([guide page 20: plug the wires onto the Pi and check three pins](./ac-control-soldering-and-setup-guide.pdf#page=20)) plugs the seven wires onto the Pi with the breaker off, a note taped over it so that nobody else switches it on, and runs three power-pin continuity checks. The case's lid stays off and the case rests flat on a cardboard box. Step 19 ([guide page 21: commission, then close the lid and fix the case](./ac-control-soldering-and-setup-guide.pdf#page=21)) first sets up the WebUI host and its `units.yaml` entry with the breaker still off, then runs the checks below with the lid still off and measures the two rails with the Pi running; then it shuts the Pi down, switches the breaker off, screws the lid on and sticks the case to the side of the unit. [First power and commissioning](./cn105-wiring.md#first-power-without-the-pi)

Before the breaker goes on, set up the WebUI host as [deploy/README.md](../../deploy/README.md) describes, starting from `examples/ac-control-home`, and put this Pi's hostname in its `units.yaml`: the powered board should not wait for a server install. That can be done at any time after the desk setup above.

With the lid still off and the case resting flat on the cardboard box, take the note off the breaker and switch it on. While the controller is plugged into the unit, connect nothing else to the Pi. Once the Pi has started on the unit's power (about a minute):

```bash
curl http://ac-living-room.lan:8081/api/health
ssh pi@ac-living-room.lan 'curl -fsS -X POST http://127.0.0.1:8081/api/led/test'
```

- The health reply shows `"connected": true`: the indoor unit answered the handshake. That field only repeats the result of the handshake at start-up, and the health request sends nothing to the unit. If it shows `"connected": false`, ask the unit again, which sends the handshake once more, before you look at the wiring:

  ```bash
  curl "http://ac-living-room.lan:8081/api/state?refresh=1"
  ```

- The LED test blinks the status LED three times, from either state: if it is dark, it lights and goes dark three times; if it is lit, it goes dark and lights three times. It is then left as it was. The reply comes after the blinks, about two seconds later, and shows `"driven": true`. A second request that arrives while a test is running is answered at once with `"driven": false` and the reason `an LED test is already running`.
- In the WebUI, press Sync Home Config (then Refresh Status if empty): it shows the room temperature with no red note on the card, or with one you have written in the check log on guide page 22 (troubleshooting and check log; see the red note below), and the unit obeys a command from it. Leave the unit off for the readings below.
- With the Pi running, the lid still off and the case still resting flat on the cardboard box (the lid goes on and the case is fixed only after this), measure once more, the probes placed only while the board is dead: shut the Pi down (`ssh -t pi@ac-living-room.lan 'sudo poweroff'`, then wait 30 s) and switch the breaker off; with the unit's lamps dark, rest the black tip in A6 or C6 and the red tip in A12 or B12, each in an empty hole so the hole holds it (the meter reads under 1 V), and hold both still by their grips until the breaker is off again; a helper switches the breaker on and, once Refresh Status shows the unit, runs it from the WebUI so that the vanes move; +12 V must read 9 to 13 V. The helper switches the unit off in the WebUI, shuts the Pi down and switches the breaker off; once the meter reads under 1 V, move the red tip to B11 or C11 and do the same for the Pi's 5 V, 4.8 to 5.25 V. While you hold the probes, the helper does the WebUI, every SSH command and the breaker. A tip that slips from row 12 to row 11 puts 12 V on the running Pi and destroys it. If a tip leaves its hole, or you must let go: lift it clear and do not put it back until your helper has shut the Pi down and switched the breaker off; then start that reading again. These readings show whether the unit's supply carries the Pi.
- Then your helper shuts the Pi down (`ssh -t pi@ac-living-room.lan 'sudo poweroff'`, then waits 30 s), switches the breaker off and puts the note back on it; lift the tips out.
- The lid goes on last: once it is on, it covers every hole the readings use. With the breaker off, lay it on, the face printed on the plate outside, vents over the Pi, opening over the LED: the opening is at the cable's end. Look straight into the opening: you see the LED; if not, the lid is turned round or upside down. Then keep the wires clear of the rim and drive its four M2.5 × 8 mm corner screws snug.
- Breaker still off, clean the spot on the side of the unit that you chose before measuring the cable and fix the case's flat bottom there with its cable slot facing down, with removable adhesive strips, without pulling on the cable. Take the note off the breaker and switch it on again; after about a minute, Refresh Status in the WebUI shows the unit again.

From then on the status LED shows the power state the agent last read from the unit: at start-up, at each Refresh Status and after each command. The agent does not poll in the background, so after a change made with the unit's own remote the LED (and the WebUI) catch up at the next refresh. It also flickers briefly each time the agent talks to the unit. It is seen if you look straight into the lid's 8 mm opening, within about 15° of straight on.

The agent paces its requests to the indoor unit the way the reference libraries do (Hadley Rich's `mitsi.py`, which MiniSplitPi uses, and SwiCago/HeatPump): it leaves a pause between two packets, waits after opening the serial port, and gives the unit time before it reads the settings back after a command. Before its first command it asks the unit for its settings if it has not read them yet. A refresh or a command therefore takes a few seconds rather than a fraction of one.

If something is wrong, check it as below. Every reading with power on is taken with the probe tips resting in empty holes, placed while the board is dead, as above: a tip that slips onto the next strip can put 12 V on the buck's `En` or on the Pi's 5 V and destroy them. Any reading after the lid is on: shut the Pi down, switch the breaker off, tape the note over it, wait five minutes and take the lid off. Place the probes while the breaker is off; a helper takes the note off and switches it on while you hold them still, and shuts the Pi down and switches the breaker off again before a tip moves. Only the probes touch the board (safety rule 3). To close up: Pi shut down, breaker off, note back on it; screw the lid on (vents over the Pi, opening over the LED), then take the note off and switch the breaker on. Every fix: shut the Pi down if it answers, switch the breaker off, tape the note over it, wait five minutes and take the lid off; to solder, also unplug the cable (press the plug's latch and pull the housing, never the cores) and do every meter check again before power. A Pi re-flashed on USB follows [the steps below](#if-the-pi-needs-the-desk-again).

- **The Pi does not start**: lid off and probes placed as above: measure the Pi's 5 V strip (red in B11 or C11, black in A6 or C6): about 5 V.
- **`"connected": false`**: first ask the unit again with `curl "http://ac-living-room.lan:8081/api/state?refresh=1"`. While the link is down, `"unanswered"` may list both readings; that is expected, and the red-note entry below does not apply. If it is still false: the TX and RX cores swapped at J3 and H4, the wires on pins 8 and 10 swapped, or a level-converter fault. With the unit idle (lid off and probes placed as above, black in A6 or C6), the strips of A3 and A4 read about 3.3 V (red in B3 and B4, where a slip reaches row 5, the Pi's 3.3 V) and those of J3 and H4 about 5 V (red in G3 and G4, where a slip reaches row 5, the unit's 5 V).

  Only if those readings are right, every meter check passed and it still stays false: look again at the two UART wires on the Pi, blue on pin 8 and green on pin 10, which no meter reading can tell apart. If they are right, the unit may be one that answers only at 9600 baud (public reports put the MSZ-GL family at 2400). The speed is a setting of the agent, kept in `/etc/default/ac-rpi-agent` on the Pi's card and changed over SSH with nothing opened or touched. In these commands `<pi>` is the Pi's name, `ac-living-room.lan` above. To set 9600 (`sudo` may ask for the `pi` account's password):

  ```bash
  ssh -t pi@<pi> 'echo RPI_AGENT_BAUD=9600 | sudo tee /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'
  ```

  Wait about 10 seconds (the agent answers HTTP only after it has opened the port and tried the handshake), then `curl http://<pi>:8081/api/health` shows `"baudrate": 9600`. If `curl` cannot connect yet ("Couldn't connect to server", or "Connection refused" in older versions), wait a few seconds and run it again. Ask the unit again with `?refresh=1` as above. If it answers, write the speed in the check log on guide page 22 (troubleshooting and check log) and go on with guide page 21 (commission, then close the lid and fix the case) where you were. If it does not answer at 9600 either, go back to 2400:

  ```bash
  ssh -t pi@<pi> 'sudo rm /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'
  ```

  If the unit answers at neither speed, stop there: once it is back at 2400, shut the Pi down, switch the breaker off and write in the check log on guide page 22 (troubleshooting and check log) that it answered at neither speed. Report it in an issue at <https://github.com/mxlei01/ac-control/issues>: that is when this project copies SwiCago's library into the repository, builds it there and ships it with its releases. The reference code's README, [Not copied: SwiCago/HeatPump](../references/code/README.md#not-copied-swicagoheatpump), says what that takes and what it would and would not change. Nothing more is tried at the bench.

  The setting lives on the Pi's card: a re-flashed or replacement Pi starts at 2400 again. The setup script and `make deploy-rpi` leave the file alone.
- **A red note on the card says the indoor unit did not answer the room temperature (0x03) or the compressor status (0x06)**: this is not a wiring fault. The note is shown only while `"connected"` is true: the CN105 link is up, and the settings request, which goes over the same two wires, was answered. The card shows the last value stored, or a placeholder if the unit has never reported one, and commands and the LED do not use that reading. Press Refresh Status again. If the note stays, the unit does not answer that request, and the controller works without that reading: write it in the check log on guide page 22 (troubleshooting and check log) and go on. Whether the MSZ-GL answers it is one of [the points only a real unit can settle](./cn105-wiring.md#what-only-a-real-unit-can-settle).
- **The LED stays dark in the LED test but the reply shows `"driven": true`**: the LED is the wrong way round (its flat belongs towards row 17), or the wires on pins 9 and 11 are wrong.
- **The reply shows `"driven": false`**: read `led_test_skipped_reason` and look for the `gpiozero hardware unavailable` warning in the journal.

For the first day, look at the unit a few times. If the Pi restarts by itself (`ssh pi@ac-living-room.lan uptime -s` shows a start time later than when you switched the breaker on; the agent's `uptime_seconds` also starts again after an update or an agent restart, so it does not tell), the unit shows an error, or its vanes or fan misbehave: shut the Pi down if it answers (`ssh -t pi@ac-living-room.lan 'sudo poweroff'`, then wait 30 s), breaker off with the note on it, wait five minutes, unplug the cable, and investigate. If the Pi restarts by itself or a reading with it running is out of its band, the unit's supply may not carry the Zero 2 W: a Pi Zero W, the board MiniSplitPi ran on CN105, takes the same seven wires and this setup script: in Raspberry Pi Imager choose Device Raspberry Pi Zero (Imager's entry for the Zero W) and Raspberry Pi OS (other) > Raspberry Pi OS Lite (32-bit). Set it up on the desk as above, its header fitted and nothing on it; take the installed Pi off as [below](#if-the-pi-needs-the-desk-again). [Board holes and wires](./cn105-wiring.md#where-everything-goes)

### If the Pi needs the desk again

Updates go over Wi-Fi (below), so the Pi normally stays on the unit. If it ever needs USB power again, on the desk after re-flashing its card for example: shut it down over SSH, switch off the breaker that feeds the indoor unit, tape the note over it and wait five minutes, unplug the cable from CN105, and pull the seven wires off the Pi's header (the pin-4 wire at least) before you connect USB. Reconnect the wires only after USB is unplugged again. A serial speed of 9600 lives on the Pi's card: a re-flashed or replacement Pi starts at 2400 again, so set it again as [section 5](#5-commissioning-at-the-indoor-unit) shows.

## 6. Network access to the agent

The agent refuses any POST that carries an `Origin` header with HTTP 403. Browsers add that header when a web page sends a request, so a web page cannot operate the agent. The WebUI server, the CLI and `curl` do not send it. A POST body must have the media type `application/json` (HTTP 415 otherwise) and be at most 1 MiB (HTTP 413); a POST without a body is accepted. The agent also checks the `Host` header. It accepts an IP address, `localhost`, a single-label name, or a name ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal` or `.localdomain`. To reach a Pi by another DNS name, list that name in `RPI_AGENT_ALLOWED_HOSTS` (comma-separated) with a systemd drop-in:

```bash
sudo systemctl edit ac-rpi-agent.service
# Add these two lines in the editor, save, then restart the agent:
# [Service]
# Environment="RPI_AGENT_ALLOWED_HOSTS=ac-living-room.example.net"
sudo systemctl restart ac-rpi-agent.service
```

The unit file sets the CN105 serial speed too, `RPI_AGENT_BAUD=2400`, and reads the optional file `/etc/default/ac-rpi-agent` at each start (`EnvironmentFile=-/etc/default/ac-rpi-agent`), whose settings override its own. Section 5 says when to set 9600 there and gives the commands. The agent accepts only 2400 and 9600, never changes the speed by itself, and reports the speed in use as `baudrate` in `/api/health`. Any other value stops it at start, and `journalctl -u ac-rpi-agent -b` shows why.

Every refusal and failure gets a JSON body, including an unsupported method or a malformed request line. A request body that stops arriving gets HTTP 408 after the 15 s connection timeout. A command gets HTTP 503 when it is not sent (the UART is unavailable, the unit does not answer the handshake, or it has never shown its settings and does not answer the settings request the agent sends before its first command) or the indoor unit does not acknowledge it. If the unit answers a command with its error code (`0xFF`, the first data byte of its `0x61` reply), the agent still reads the settings back, as after any other answer: HTTP 200 when the settings then show it, HTTP 502 with the code and what the read-back showed, or that it was not answered, when they do not. When the unit acknowledges a command but the settings read back afterwards do not confirm it, the agent answers HTTP 202 with `applied: true`, `confirmed: false`, the `requested` settings, the `unconfirmed` fields and the `unreported` ones (fields the unit's settings reply does not carry). The command was most likely applied, so refresh before retrying it. The agent's message names the setting that was not confirmed. A setting the unit does not report at all (a wide vane it reports as `0x00`) cannot be confirmed by a refresh either: the reply and the WebUI's log then say "sent; this unit does not report its wide vane", and the card shows that wide vane as "(not reported by this unit)". Otherwise the WebUI keeps the last confirmed settings on the card and logs the command as applied but not confirmed.

Every state the agent returns carries `unanswered`: the readings (`room_temp`, `operating`) whose value in the state is not the unit's answer to the agent's latest request for it. Both are listed from start-up. A name comes off when the unit answers its request and goes back on when a request gets no valid reply, and a refresh that stops before it asks (no handshake reply, no settings reply, a serial error) leaves the list as it was. Such a reading keeps its last value, which is the agent's starting value (24.0 °C, not running) if the unit never answered it, so a listed name says that the value is not the unit's answer. Only the settings request decides the link, so an unanswered reading leaves `connected` true. After any confirmed reply (a Refresh Status, or a command that succeeded) whose state lists a reading, the WebUI shows a red note on the card that says which reading the unit did not answer; the value the card shows is the last one stored, or a placeholder if the unit has never reported one. A command that fails shows its own failure instead.

The agent's systemd unit runs it as `pi` with `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes` and `PrivateTmp=yes`. Only `/opt/ac-control/rpi_agent` is writable, plus the runtime directory `/run/ac-rpi-agent` that the GPIO library uses for its working files (`LG_WD`). Because of `ProtectHome=yes`, Python packages installed with `pip install --user` are invisible to the agent; use the `python3-serial` and `python3-gpiozero` packages that the setup script installs with apt. The agent never calls `sudo`. The setup script still installs a sudoers rule that lets `pi` run `systemctl restart ac-rpi-agent.service` without a password, for the SSH deploy targets.

---

## 7. Remote updates

These three methods reach the Pi over Wi-Fi, so it stays on the indoor unit with the case closed.

### Method 1: 1-click Over-The-Air (OTA) push from the WebUI dashboard

- Open the Django WebUI (`http://localhost:8000` or `http://ac-vm.lan:8000`).
- Click **"Push OTA"** on an individual AC Unit card, or **"OTA Update All RPi"** in the top navigation bar.
- The WebUI sends its installed `rpi_agent/*.py` files to the Pi over HTTP (`POST /api/ota/update`). The Pi accepts only plain file names from its allow-list and checks each file's syntax with `compile()`.
- The install is all-or-nothing. The Pi writes every new file to a temporary name first, then copies the current files to `/opt/ac-control/rpi_agent/.ota-prev/` before it replaces anything. If any step fails, the previous files stay in place, restored from `.ota-prev` if a replace fails part-way, and no temporary files are left behind. The Pi answers every failure with a JSON error. If a file cannot be put back either, that error names it and asks you to copy the files from `.ota-prev` by hand (see below). The Pi installs one update at a time.
- After a successful install, the agent waits for a CN105 transaction in progress to finish (at most 15 s, so that a command already sent to the unit gets its read-back), then exits, and systemd (`Restart=always`) starts it again with the new files. The agent's own restart action (`POST /api/system/action` with `restart_agent`) waits the same way. When the agent is not running under systemd, it re-executes itself instead. In mock mode (`--mock` or `RPI_AGENT_MOCK`) it skips the restart, and the response says so in `restarting` and `restart_skipped_reason`.
- Afterwards, check `/api/health`: `running_version` (the code that is running) should match `installed_version` (the files on disk). The unit card shows `Agent: <version>` when they match, and `Agent: running <old>, installed <new>` with a **restart pending** tag when the Pi has not loaded the new files yet. The WebUI's log line and message say whether the agent restarted and, if not, why.

#### If a Pi stops answering after an update

The `compile()` check catches syntax errors only. An update can still fail when the agent starts, for example if it imports a module that the Pi's Python (3.11 on Bookworm, 3.13 on Trixie) does not have. Before each start, the service tries `import rpi_agent.server`. If that import fails, it restores the files from `.ota-prev` and starts the version from before the most recent OTA update. This check does not catch a failure after the import succeeds. `.ota-prev` holds only the version from before the most recent OTA update. The SSH deploys in Method 3 leave it as it is, so after one of them it can be older than the version that deploy replaced.

To recover by hand over SSH:

```bash
ssh pi@ac-living-room.lan
journalctl -u ac-rpi-agent -b -n 50 --no-pager      # find the error
cp -p /opt/ac-control/rpi_agent/.ota-prev/*.py /opt/ac-control/rpi_agent/
sudo systemctl restart ac-rpi-agent.service
```

Wait a few seconds, then check `/api/health`. `systemctl is-active` can report `active` just before a failing agent exits, so do not rely on it alone. `make deploy-rpi` and the home repository's `make deploy-nodes` push the code in your checkout or installed package, which is the code that failed. Roll the public checkout or the vendored wheel back to a known-good version before using them for recovery.

### Method 2: CLI OTA push with the home repository's Makefile

Run these on the VM, in `~/ac-control-home`:

```bash
make ota-update
# Or for a single room:
uv run --locked --no-dev ac-control-manage push_ota --unit living-room
```

`push_ota` reads the enabled units from the WebUI's SQLite database. `make ota-update` first runs `make sync`, which migrates that database and loads `units.yaml` into it. The single-room command reads the database as it is, so run `make sync` first after editing `units.yaml`; on a machine where neither the WebUI nor `make sync` has run, it fails with `no such table`. In the public `ac-control` checkout it would use the example units, which point at `127.0.0.1`.

### Method 3: direct SSH and rsync over Wi-Fi

Every unit card in the WebUI displays its SSH address (`ssh pi@<host>`). The `ac-wifi-watchdog.timer` systemd unit checks the gateway of the `wlan0` default route every 2 minutes. A gateway that ignores ping but answers ARP counts as reachable. The watchdog restarts `wlan0` only after 3 failed checks in a row (about 6 minutes), then every 15 failed checks (about 30 minutes) while the link stays down. Run these from your public `ac-control` checkout.

```bash
# Push code & restart systemd over SSH
make deploy-rpi RPI_HOST=pi@ac-living-room.lan

# Run OS updates remotely over SSH (apt-get full-upgrade, then restart the agent)
make update-rpi-os RPI_HOST=pi@ac-living-room.lan
# The same, then reboot one minute later so kernel, firmware and libc updates take effect
make update-rpi-os RPI_HOST=pi@ac-living-room.lan REBOOT=1
```

`make deploy-rpi` and the home repository's `make deploy-nodes` first copy the agent to `~/.ac-control-setup/rpi_agent` on the Pi and check that `/usr/bin/python3` can `import rpi_agent.server` there, as the service does before each start. If the import fails, they stop with an error and neither replace nor restart the installed agent. An SSH deploy leaves `.ota-prev` as it is. A later rollback, automatic or by hand with `cp -p .ota-prev/*.py`, therefore restores the files from before the last OTA update, which can be older than the version the deploy replaced.
