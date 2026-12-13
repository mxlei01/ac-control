# Code quality commands
lint:
	uv run ruff check src tests deploy/tests enclosure docs/hardware/generate_guide_pdf.py docs/hardware/generate_web_guide.py docs/bom/generate_bom_pdf.py

ty:
	uv run ty check src tests deploy/tests docs/hardware/generate_guide_pdf.py docs/hardware/generate_web_guide.py docs/bom/generate_bom_pdf.py

format:
	uv run ruff format src tests deploy/tests enclosure docs/hardware/generate_guide_pdf.py docs/hardware/generate_web_guide.py docs/bom/generate_bom_pdf.py
	uv run ruff check --fix src tests deploy/tests enclosure docs/hardware/generate_guide_pdf.py docs/hardware/generate_web_guide.py docs/bom/generate_bom_pdf.py

format-check:
	uv run ruff format --check src tests deploy/tests enclosure docs/hardware/generate_guide_pdf.py docs/hardware/generate_web_guide.py docs/bom/generate_bom_pdf.py

pytest:
	uv run pytest tests deploy/tests -v

bandit:
	uv run bandit -r -c pyproject.toml src enclosure docs/hardware/generate_guide_pdf.py docs/hardware/generate_web_guide.py docs/bom/generate_bom_pdf.py

# Sends the locked dependency list to the Safety service and needs a Safety account
# (`uv run safety auth login`), so it stays out of `make all` and CI.
safety:
	uv run safety scan

all: format lint ty pytest

# Build distributable wheel + sdist (`dist/ac_control-*.whl`)
build:
	uv build

# Regenerate the illustrated build, wiring and installation guide
pdf-guide:
	uv run python docs/hardware/generate_guide_pdf.py

# Build the offline guide with the same PDF and current parts list embedded
web-guide: pdf-guide
	uv run python docs/hardware/generate_web_guide.py

# Regenerate the printable full bill of materials from docs/bom/bill-of-materials.csv
pdf-bom:
	uv run python docs/bom/generate_bom_pdf.py

# Headless Blender for the case targets below
BLENDER_BIN ?= /Applications/Blender.app/Contents/MacOS/Blender

# Rebuild the case's two STLs and its Blender scene with headless Blender
case:
	"$(BLENDER_BIN)" -b --python-exit-code 1 -P enclosure/generate_case.py

bambu-project: case
	uv run --no-sync python enclosure/export_bambu_project.py

# Rebuild the README's two pictures of the case from the committed STLs and project (headless Blender)
case-pictures:
	"$(BLENDER_BIN)" -b --python-exit-code 1 -P enclosure/render_pictures.py

# Check from the committed STLs that both printed parts fit a Bambu Lab H2C and print without supports
printability:
	uv run --no-sync python enclosure/check_printability.py

# Slice the committed project with Bambu Studio on macOS: as shipped, with supports on, and each part alone
slice-check:
	uv run --no-sync python enclosure/slice_project.py

# Local development server (single worker, --noreload for 3.14 safety and SQLite single-writer)
dev:
	uv run ac-control-webui --dev $(if $(WEBUI_BIND),--bind "$(WEBUI_BIND)")

django-migrate:
	uv run ac-control-manage migrate

sync-config:
	uv run ac-control-manage sync_home_config

poll-units:
	uv run ac-control-manage poll_units

# Standalone production entrypoint if running directly from ac-control
install-prod:
	uv sync --locked --no-dev --extra webui

start: install-prod
	exec uv run --no-sync ac-control-webui $(if $(WEBUI_BIND),--bind "$(WEBUI_BIND)")

# Install + enable systemd unit on an Ubuntu VM (for standalone installs; ac-control-home has its own)
# The unit is rendered to a temporary file and installed only after the render succeeded. Paths that
# sed or systemd would reinterpret (containing |, &, %, a backslash or a newline) are refused.
install-service: export AC_REPO_DIR := $(CURDIR)
install-service: deploy/systemd/ac-webui.service
	@test "$$(id -u)" != "0" || (echo "run as your normal user; sudo is invoked only for systemctl"; exit 1)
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
		-e "s|@UV_DIR@|$$uv_dir|g" deploy/systemd/ac-webui.service > "$$unit"; \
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

SMOKE_URL ?= http://127.0.0.1:8000
smoke:
	AC_WEBUI_BASE_URL="$(SMOKE_URL)" uv run --locked --no-dev --extra webui ac-control-smoke

# Push Over-The-Air (OTA) rpi_agent/*.py code updates to every enabled unit's Pi over HTTP
ota-update:
	uv run --locked --no-dev --extra webui ac-control-manage push_ota

# First-time setup of a freshly flashed Raspberry Pi Zero 2 W over Wi-Fi/SSH, on the desk on USB power,
# before it is wired to its interface board
# Usage: make bootstrap-rpi RPI_HOST=pi@ac-living-room.lan
bootstrap-rpi:
	@test -n "$(RPI_HOST)" || (echo "usage: make bootstrap-rpi RPI_HOST=pi@<rpi-zero-ip>"; exit 1)
	rsync -avz --delete \
		--exclude '__pycache__' \
		--exclude '*.pyc' \
		--exclude '.ota-prev' \
		--exclude '/deploy/tests/' \
		src/ac_control/rpi_agent deploy requirements-rpi.txt \
		$(RPI_HOST):.ac-control-setup/
	ssh -t $(RPI_HOST) 'cd .ac-control-setup && sudo bash deploy/rpi-bootstrap.sh'

# Deploy the lightweight CN105 agent to a controller's Pi over SSH/rsync
# Usage: make deploy-rpi RPI_HOST=pi@ac-living-room.lan
# Excluded names are also left alone on the Pi, so --delete keeps the agent's OTA backup in .ota-prev.
# The code is staged in ~/.ac-control-setup/rpi_agent first and must pass the unit's own start check
# (`import rpi_agent.server` with /usr/bin/python3) there. Otherwise the restart would make the unit
# restore .ota-prev, which holds the files from before the last OTA update, not the version this deploy
# replaced. -E and -s ignore PYTHON* variables and the user's site-packages, which the service does not
# see either (ProtectHome=yes).
deploy-rpi:
	@test -n "$(RPI_HOST)" || (echo "usage: make deploy-rpi RPI_HOST=pi@<rpi-zero-ip>"; exit 1)
	rsync -avz --delete \
		--exclude '__pycache__' \
		--exclude '*.pyc' \
		src/ac_control/rpi_agent $(RPI_HOST):.ac-control-setup/
	ssh $(RPI_HOST) 'cd .ac-control-setup && /usr/bin/python3 -B -E -s -c "import rpi_agent.server"' || \
		(echo "rpi_agent does not import with /usr/bin/python3 on $(RPI_HOST); the agent was not replaced or restarted." >&2; exit 1)
	rsync -avz --delete \
		--exclude '__pycache__' \
		--exclude '*.pyc' \
		--exclude '.ota-prev' \
		src/ac_control/rpi_agent/ $(RPI_HOST):/opt/ac-control/rpi_agent/
	rsync -avz deploy/systemd/ac-rpi-agent.service deploy/systemd/ac-wifi-watchdog.service deploy/systemd/ac-wifi-watchdog.timer \
		$(RPI_HOST):.ac-control-setup/
	ssh -t $(RPI_HOST) 'cd .ac-control-setup && sudo install -m 0644 ac-rpi-agent.service ac-wifi-watchdog.service ac-wifi-watchdog.timer /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now ac-rpi-agent.service ac-wifi-watchdog.timer && sudo systemctl restart ac-rpi-agent.service && systemctl is-active ac-rpi-agent.service'

# Run OS package updates remotely over SSH on a controller's Pi. full-upgrade (which Raspberry Pi
# recommends) also installs the new packages that kernel and firmware updates depend on. Kernel, firmware
# and libc updates take effect only after a reboot. REBOOT=1 schedules one a minute after the upgrade
# succeeded (a delayed reboot lets the SSH session end cleanly).
# Usage: make update-rpi-os RPI_HOST=pi@ac-living-room.lan [REBOOT=1]
update-rpi-os:
	@test -n "$(RPI_HOST)" || (echo "usage: make update-rpi-os RPI_HOST=pi@<rpi-zero-ip> [REBOOT=1]"; exit 1)
ifeq ($(REBOOT),1)
	ssh -t $(RPI_HOST) 'sudo apt-get update && sudo apt-get full-upgrade -y && sudo shutdown -r +1'
else
	ssh -t $(RPI_HOST) 'sudo apt-get update && sudo apt-get full-upgrade -y && sudo systemctl restart ac-rpi-agent.service'
	@echo "Kernel, firmware and libc updates apply only after a reboot: rerun with REBOOT=1 or run 'sudo reboot' on $(RPI_HOST)."
endif

.PHONY: lint ty format format-check pytest bandit safety all build pdf-guide web-guide pdf-bom case bambu-project case-pictures printability slice-check dev django-migrate sync-config poll-units start install-prod install-service restart stop status logs update smoke ota-update bootstrap-rpi deploy-rpi update-rpi-os
