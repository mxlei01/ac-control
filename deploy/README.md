# Ubuntu WebUI and Raspberry Pi deployment

The Ubuntu VM needs a single checkout of your private `ac-control-home` repository. Its `pyproject.toml` depends on `ac-control[webui]`. The starter installs `ac-control` from its public Git repository; to run a build of your own, track the built wheel and its lockfile alongside the Makefile and systemd unit instead. To prepare the private project and its first lockfile, follow the [home repository setup](../examples/ac-control-home/README.md).

## One-time VM setup

If Ubuntu runs as a virtual machine, set the VM to start with its host (TrueNAS calls this Autostart). On Ubuntu, ensure the service user's Git credentials can clone the private repository, then run the following as that user. A read-only GitHub deploy key for this one repository is enough. The user needs `sudo`, because `make install-service`, `make update`, `make restart` and `make stop` install and control the systemd unit with it. The running WebUI cannot use `sudo`, because its unit sets `NoNewPrivileges=yes`. Replace `YOUR_ACCOUNT` with the GitHub account that holds the private repository.

```sh
sudo apt-get update
sudo apt-get install -y git make curl
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
git clone git@github.com:YOUR_ACCOUNT/ac-control-home.git ~/ac-control-home
cd ~/ac-control-home
cp .env.example .env
# Set DJANGO_SECRET_KEY, DJANGO_ALLOWED_HOSTS and optionally SQLITE_DB_PATH.
make install-service
```

Include the VM's LAN hostname/IP and `127.0.0.1` in `DJANGO_ALLOWED_HOSTS`; when it is unset, only `localhost` and `127.0.0.1` are accepted. `DJANGO_DEBUG` is off unless set, and without a `DJANGO_SECRET_KEY` (or with the `change-me` placeholder) each process uses a random key. Schedule times use `AC_TIME_ZONE` (default UTC). Behind an HTTPS reverse proxy, list its origin in `DJANGO_CSRF_TRUSTED_ORIGINS`. The WebUI listens on port 8000, has no login and is intended for a trusted LAN or VPN; its POST endpoints require Django's CSRF token. The VM contacts enabled Raspberry Pi nodes on port 8081.

Optionally, restrict port 8000 to the home LAN with Ubuntu's `ufw` firewall. Replace `192.168.1.0/24` with your LAN subnet. Allow SSH before enabling the firewall so that your session is not cut off. The default `ufw` policy allows the VM's outgoing connections to the Pis and loopback traffic for the smoke check.

```sh
sudo ufw allow OpenSSH
sudo ufw allow from 192.168.1.0/24 to any port 8000 proto tcp
sudo ufw enable
sudo ufw status verbose
```

## Boot and updates

The private repository supplies `deploy/ac-webui.service`. The installer records the service user, checkout and uv path, enables the unit, restarts it, and checks the dashboard, static JavaScript and overview API.

On every boot, systemd runs `/usr/bin/make start` from the private checkout. This runs `uv sync --locked --no-dev` and launches `ac-control-webui`. The CLI migrates SQLite, reads `units.yaml` and `schedules.yaml`, then starts Gunicorn with one worker and one thread. Units removed from `units.yaml` are disabled, and schedules removed from `schedules.yaml` are deleted. An invalid value stops the start with an error that names the file, entry and field, and the service keeps retrying until the YAML is fixed; `make logs` shows the error. Schedules are stored and listed on the dashboard but not executed yet: no schedule runner exists, so nothing switches a unit at the scheduled times. WhiteNoise serves static assets from the installed package. Systemd retries a failed server after five seconds. The unit runs with `NoNewPrivileges=yes`, `PrivateTmp=yes` and `ProtectSystem=full`. `ProtectHome=` is deliberately not set, because the checkout, its `.venv`, the uv cache and the SQLite database live in the service user's home directory.

| From | Command | Result |
| --- | --- | --- |
| VM | `make update` | Pulls with `git pull --ff-only`, then installs the pulled unit, restarts and verifies HTTP |
| Development machine | `make deploy-vm VM_HOST=user@ac-vm.lan` | Runs the same update over SSH |
| VM | `make install-service` | Records a new checkout or uv path and restarts |
| VM | `make status` / `make logs` | Shows service status / follows the journal |
| VM | `make restart` / `make stop` | Restarts / stops the running service |
| VM | `make smoke` | Checks HTTP health on port 8000 |

To update `ac-control` from its public Git repository, run `uv lock --upgrade-package ac-control` on your development machine in the private repo, test, commit and push the new lockfile, then run `make update` on Ubuntu. When you use a wheel of your own, bump the `ac-control` version, build the new wheel into `vendor/`, update its path in `pyproject.toml`, run `uv lock`, commit and push those files together, and run `make update` on Ubuntu. A normal reboot uses the checked-out commit.

## Raspberry Pi Zero 2 W controllers

Nothing here has run on a real Pi yet: the setup script and the agent are tested only on sample files and a simulated unit, so the outputs shown below are the expected ones, not copied from a Pi.

Each controller's Pi is set up on the desk, on USB power, before it is wired to its interface board; after that it runs only from the indoor unit's CN105 connector and is reached over Wi-Fi. Never power it from USB while its pin-4 wire is connected. Flash Raspberry Pi OS Lite with the documented `pi` account and run `make bootstrap-rpi RPI_HOST=pi@<pi>` from the public checkout, where `<pi>` is the Pi's host name or address. `deploy/rpi-bootstrap.sh` turns on the PL011 UART and removes the serial console, limits Linux to one CPU core (`maxcpus=1`, to keep the draw low on the unit's supply; `AC_PI_ALL_CORES=1` skips this, only for a Pi that has its own supply), turns off audio and camera and display detection, installs the agent under `/opt/ac-control/rpi_agent` for `pi`, and enables the agent and Wi-Fi watchdog services. Reboot the Pi once to apply these settings, run the checks in the setup guide (`nproc` prints `1`), then power it off and unplug USB.

For later agent updates, run `make ota-update` on the VM, in `~/ac-control-home`. It first runs `make sync`, which migrates the WebUI's SQLite database and loads `units.yaml` into it, then pushes to every enabled unit. `make poll` also syncs first. Each push reports whether the agent restarted. Each Pi installs an update all-or-nothing and keeps the previous files in `/opt/ac-control/rpi_agent/.ota-prev/`. If the new agent cannot be imported, the service restores them before it starts.

The Pi agent's systemd unit runs as `pi` with `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes` and `PrivateTmp=yes`, and can write only to `/opt/ac-control/rpi_agent` and `/run/ac-rpi-agent`. The agent never calls `sudo`: to restart after an update it waits for a CN105 transaction in progress (at most 15 s), then exits, and systemd starts it again. The bootstrap installs a sudoers rule that lets `pi` restart the agent without a password, which the SSH deploy targets use.

The agent's serial speed is set in its systemd unit, `deploy/systemd/ac-rpi-agent.service`, as `RPI_AGENT_BAUD=2400` (always 8 data bits, even parity, 1 stop bit). The unit also reads the optional file `/etc/default/ac-rpi-agent` at each start, and a setting there overrides the unit's own. Public reports put the MSZ-GL family at 2400, and name MSZ-GC, MSZ-GA, MSZ-GB, MSZ-HR and SEZ-KD among the families that answer only at 9600. Try 9600 only for a unit that never answers the handshake (`"connected": false`, also after `curl "http://<pi>:8081/api/state?refresh=1"`) although every meter check of the build passed and the readings of the [setup guide's section 5](../docs/hardware/rpi-zero-setup-guide.md#5-commissioning-at-the-indoor-unit) are right (the strips of A3 and A4 about 3.3 V, those of J3 and H4 about 5 V), and only after looking again at the two UART wires on the Pi, blue on pin 8 and green on pin 10, which no meter reading can tell apart. To set 9600, without an editor (`sudo` may ask for the `pi` account's password):

```sh
ssh -t pi@<pi> 'echo RPI_AGENT_BAUD=9600 | sudo tee /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'
```

Wait about 10 seconds (the agent answers HTTP only after it has opened the port and tried the handshake), then `curl http://<pi>:8081/api/health` shows `"baudrate": 9600`. If `curl` cannot connect yet ("Couldn't connect to server", or "Connection refused" in older versions), wait a few seconds and run it again. Then ask the unit again with `curl "http://<pi>:8081/api/state?refresh=1"`. If it answers, write the speed in the check log on guide page 18 (troubleshooting and check log) and go on with guide page 17 (commission, then close the lid and fix the case) where you were. If the unit does not answer at 9600 either, go back to 2400:

```sh
ssh -t pi@<pi> 'sudo rm /etc/default/ac-rpi-agent && sudo systemctl restart ac-rpi-agent.service'
```

If the unit answers at neither speed, stop there: once it is back at 2400, shut the Pi down, switch the breaker off and write in the check log on guide page 18 (troubleshooting and check log) that it answered at neither speed. Report it in an issue at <https://github.com/mxlei01/ac-control/issues>: that is when this project copies SwiCago's library into the repository, builds it there and ships it with its releases. The reference code's README, [Not copied: SwiCago/HeatPump](../docs/references/code/README.md#not-copied-swicagoheatpump), says what that takes and what it would and would not change. Nothing more is tried at the bench.

The setting lives on the Pi's card: a re-flashed or replacement Pi starts at 2400 again. The setup script and `make deploy-rpi`, which install the unit file again, leave the file alone. The agent accepts only 2400 and 9600 (also as `--baud` on its command line) and never changes the speed by itself; any other value stops it at start, and `journalctl -u ac-rpi-agent -b` on the Pi shows why.

The Pi Imager settings, the setup script and its one-core limit, the checks on the desk, commissioning at the unit and recovery from a failed update are in the [Pi setup guide](../docs/hardware/rpi-zero-setup-guide.md). Building and installing the controller itself is in the [illustrated guide](../docs/hardware/ac-control-soldering-and-setup-guide.pdf).
