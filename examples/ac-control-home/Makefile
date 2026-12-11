# Private Home Repository Makefile (`ac-control-home`)
# Uses CLI commands installed from the public `ac-control[webui]` package.

SMOKE_URL ?= http://127.0.0.1:8000
RPI_NODES ?= pi@ac-living-room.lan pi@ac-master-bedroom.lan
VM_HOST ?= user@ac-vm.lan
VM_DIR ?= ~/ac-control-home

# Boot-time entrypoint called by deploy/ac-webui.service on the Ubuntu VM (`cd ~/ac-control-home && make start`)
start: install-prod
	exec uv run --no-sync ac-control-webui $(if $(WEBUI_BIND),--bind "$(WEBUI_BIND)")

install-prod:
	uv sync --locked --no-dev

# Local development server on Mac
dev:
	uv run --locked ac-control-webui --dev $(if $(WEBUI_BIND),--bind "$(WEBUI_BIND)")

# Creates or migrates the WebUI's SQLite database, then loads units.yaml and schedules.yaml into it.
# poll and ota-update run it first, so they use the current YAML even before the service has started.
sync:
	uv run --locked --no-dev ac-control-manage migrate --noinput
	uv run --locked --no-dev ac-control-manage sync_home_config

# The results print within the poll's deadline (10 s for up to eight units); the command itself may run on
# until a silent or slow agent's call ends.
poll: sync
	uv run --locked --no-dev ac-control-manage poll_units

# Over-The-Air (OTA) update of rpi_agent/*.py to every enabled unit's Pi over HTTP (no SSH needed)
ota-update: sync
	uv run --locked --no-dev ac-control-manage push_ota

# Fallback SSH + rsync push to every controller's Pi using the installed `ac-control` package
# Excluded names are also left alone on the Pi, so --delete keeps the agent's OTA backup in .ota-prev.
# Each Pi first gets the code in ~/.ac-control-setup/rpi_agent, where it must pass the unit's own start
# check (`import rpi_agent.server` with /usr/bin/python3). Otherwise the restart would make the unit restore
# .ota-prev, which holds the files from before the last OTA update, not the version this deploy replaced.
# -E and -s ignore PYTHON* variables and the user's site-packages, which the service does not see either.
deploy-nodes:
	@set -eu; \
	agent_dir="$$(uv run --locked --no-dev ac-control-agent --print-dir)"; \
	test -n "$$agent_dir" && test -f "$$agent_dir/server.py" || { echo "Unable to locate installed rpi_agent"; exit 1; }; \
	test "$$(basename "$$agent_dir")" = rpi_agent || { echo "Installed agent directory is not named rpi_agent: $$agent_dir"; exit 1; }; \
	for host in $(RPI_NODES); do \
		echo "Deploying rpi_agent from $$agent_dir to $$host..."; \
		rsync -avz --delete \
			--exclude '__pycache__' \
			--exclude '*.pyc' \
			"$$agent_dir" "$$host:.ac-control-setup/"; \
		ssh "$$host" 'cd .ac-control-setup && /usr/bin/python3 -B -E -s -c "import rpi_agent.server"' || { \
			echo "rpi_agent does not import with /usr/bin/python3 on $$host; its agent was not replaced or restarted." >&2; \
			exit 1; \
		}; \
		rsync -avz --delete \
			--exclude '__pycache__' \
			--exclude '*.pyc' \
			--exclude '.ota-prev' \
			"$$agent_dir/" "$$host:/opt/ac-control/rpi_agent/"; \
		ssh -t "$$host" 'sudo systemctl restart ac-rpi-agent.service && systemctl is-active ac-rpi-agent.service'; \
	done

# Ubuntu VM systemd lifecycle (run `make install-service` as your normal user, NOT with sudo)
# The unit is rendered to a temporary file and installed only after the render succeeded. Paths that
# sed or systemd would reinterpret (containing |, &, %, a backslash or a newline) are refused.
install-service: export AC_REPO_DIR := $(CURDIR)
install-service: deploy/ac-webui.service
	@test "$$(id -u)" != "0" || (echo "Run make install-service as your normal user"; exit 1)
	@command -v uv >/dev/null || (echo "uv not found: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1)
	uv lock --check
	$(MAKE) install-prod
	@set -eu; \
	uv_dir="$$(dirname "$$(command -v uv)")"; \
	for value in "$$AC_REPO_DIR" "$$uv_dir"; do \
		if printf '%s' "$$value" | grep -q '[|&%\\]' || [ "$$(printf '%s' "$$value" | wc -l)" -ne 0 ]; then \
			echo "Cannot render the unit: path contains |, &, %, a backslash or a newline: $$value" >&2; \
			exit 1; \
		fi; \
	done; \
	unit="$$(mktemp)"; \
	trap 'rm -f "$$unit"' EXIT; \
	sed -e "s|@USER@|$$(id -un)|g" -e "s|@GROUP@|$$(id -gn)|g" -e "s|@REPO_DIR@|$$AC_REPO_DIR|g" \
		-e "s|@UV_DIR@|$$uv_dir|g" deploy/ac-webui.service > "$$unit"; \
	test -s "$$unit"; \
	echo "Installing /etc/systemd/system/ac-webui.service"; \
	sudo install -m 0644 "$$unit" /etc/systemd/system/ac-webui.service
	sudo systemctl daemon-reload
	sudo systemctl enable ac-webui.service
	sudo systemctl restart ac-webui.service
	$(MAKE) smoke

restart:
	sudo systemctl restart ac-webui.service

stop:
	sudo systemctl stop ac-webui.service

status:
	systemctl --no-pager status ac-webui.service

logs:
	journalctl -u ac-webui.service -f -n 100

update:
	git pull --ff-only
	$(MAKE) install-service

deploy-vm:
	@test -n "$(VM_HOST)" || (echo "usage: make deploy-vm VM_HOST=<user>@<vm-host> [VM_DIR=~/ac-control-home]"; exit 1)
	ssh -t "$(VM_HOST)" 'cd $(VM_DIR) && PATH="$$HOME/.local/bin:$$PATH" make update'

smoke:
	AC_WEBUI_BASE_URL="$(SMOKE_URL)" uv run --locked --no-dev ac-control-smoke

.PHONY: start install-prod dev sync poll ota-update deploy-nodes install-service restart stop status logs update deploy-vm smoke
