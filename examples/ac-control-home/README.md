# ac-control-home

This private project runs the Mitsubishi CN105 WebUI on Ubuntu. It stores the room and schedule YAML, the service definition, and its own uv lockfile. The WebUI comes from the public `ac-control[webui]` Git dependency in `pyproject.toml`.

> [!NOTE]
> Schedules are listed but not executed yet. The WebUI stores the entries from `schedules.yaml` and lists them on the dashboard with their enabled flag, but no schedule runner exists, so nothing switches a unit at the scheduled times. The two sample schedules are examples only.

Keep secrets only in the local `.env`, which is gitignored, and never commit it, encrypted or not.

## Prepare the private repository

For a new home project, copy `examples/ac-control-home` from the public repository into a new sibling directory. Use the existing home directory if you already have one.

1. The template's `pyproject.toml` installs `ac-control` from its public Git repository; keep that source. To run a build of your own instead, run `uv build --wheel` in the package checkout, copy the wheel into `vendor/` here, and set the `ac-control` source in `pyproject.toml` to `{ path = "vendor/ac_control-<version>-py3-none-any.whl" }`, using the file name that `uv build` printed. Commit the wheel with the home project.
2. From the home directory, run `uv lock` with uv 0.13.6 or newer. Commit the resulting `uv.lock` with `pyproject.toml`, the Makefile, service unit and home configuration to your private repository. The lock records the wheel hash or the exact Git commit.
3. On each machine, copy `.env.example` to `.env`. Set a unique `DJANGO_SECRET_KEY` and add the VM hostname or address to `DJANGO_ALLOWED_HOSTS`. Keep `127.0.0.1` in the list for the smoke check. To keep SQLite outside the checkout, set `SQLITE_DB_PATH=~/ac-control-data/ac_control.sqlite3`. The WebUI creates the parent directory. Set `AC_TIME_ZONE` to your IANA time zone, for example `Europe/Berlin`; it defaults to UTC. The local `.env` is gitignored.

For local development against a checkout of `ac-control`, switch the dependency source to the sibling path shown in `pyproject.toml`, then run `uv sync` and `make dev`. If uv picked a free-threaded 3.14 build for `.venv`, rebuild it with `UV_PYTHON=3.14+gil uv sync --locked`. Restore the deployment source and regenerate the lock with `uv lock` before committing for Ubuntu.

The sample units use loopback addresses. Under `make dev` a simulator answers them when no agent listens there; under `make start` they show **Not checked yet** until someone presses **Refresh Status**, then **Offline: Pi not reachable** unless `.env` sets `AC_FALLBACK_SIMULATOR=1`. Set each enabled unit's `host` and `port` to its Pi's LAN address and agent port (8081) for home use. The agent answers only an IP address, a single-label name or a name ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal` or `.localdomain`; list any other name in the Pi's `RPI_AGENT_ALLOWED_HOSTS`, or every request is refused with HTTP 403. `make smoke` checks the web service. To check the devices, run `make poll` on the VM and inspect the unit status.

`make poll` and `make ota-update` read the enabled units from the WebUI's SQLite database, not directly from `units.yaml`. Both first run `make sync`, which migrates the database and loads the YAML files into it, so run them on the VM, where `.env` points at the service's database. The sync disables units that are no longer in `units.yaml` and deletes schedules that are no longer in `schedules.yaml`. It prunes nothing when a file is missing, cannot be parsed or lacks its top-level key. An invalid value stops the sync, and the service start, with an error naming the file, entry and field. Quote times such as `"22:30"`.

On the dashboard each unit shows one of five states: **Online: AC responding**, **Simulated: not a real AC**, **Pi reachable, AC not responding** (the agent answers but the indoor unit does not reply on CN105; the card shows the agent's reason and keeps the last settings the indoor unit confirmed), **Offline: Pi not reachable** or **Not checked yet** (the WebUI has not asked that Pi yet; press **Refresh Status**). The page reloads the stored state every `poll_interval_seconds` (at least 5) and shows how long ago the indoor unit last confirmed the settings shown. The Pis are asked only when someone presses **Refresh Status**, sends a command or syncs. Refresh Status and a sync ask up to eight Pis at once, so they take about as long as the slowest one.

## Run on Ubuntu

Install Git, Make, curl and uv under the account that will run the service. Enable Autostart for the Ubuntu VM if it runs on TrueNAS. Replace `YOUR_ACCOUNT` with the owner of your private Git repository. A read-only GitHub deploy key for this repository is enough for the VM's clone.

```sh
sudo apt-get update
sudo apt-get install -y git make curl
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
git clone git@github.com:YOUR_ACCOUNT/ac-control-home.git ~/ac-control-home
cd ~/ac-control-home
cp .env.example .env
# Edit .env for this VM.
make install-service
```

Run `make install-service` as the normal VM user. It installs and enables `ac-webui.service`, starts the server and checks its HTTP endpoints. After each reboot, systemd runs `make start` in this checkout. The service syncs the locked production environment, migrates SQLite, loads the YAML files, and starts one Gunicorn worker on port 8000.

## Updates and operations

| Task | Command |
| --- | --- |
| Pull the private repo, reinstall the service definition, restart and verify HTTP | `make update` on the VM |
| Run the same update over SSH | `make deploy-vm VM_HOST=user@ac-vm.lan` |
| Reinstall the service after moving the checkout or uv binary | `make install-service` |
| Check status, logs or HTTP health | `make status`, `make logs`, `make smoke` |
| Start the production server in the foreground with systemd stopped | `make start` |
| Run locally for development | `uv sync --locked`, then `make dev` |
| Load `units.yaml` and `schedules.yaml` into the database | `make sync` on the VM |
| Sync, then poll every enabled unit once | `make poll` on the VM |
| Sync, then push the installed agent to configured nodes | `make ota-update` on the VM |

To deploy a newer public package commit from Git, run `uv lock --upgrade-package ac-control` in the private development checkout, test, commit and push the changed `uv.lock`, then run `make update` on the VM. When you use a wheel of your own, bump the `ac-control` version, build the new wheel into `vendor/`, update its path in `pyproject.toml`, run `uv lock`, and commit and push those files together before running `make update`. A reboot uses the revision already checked out on the VM.
