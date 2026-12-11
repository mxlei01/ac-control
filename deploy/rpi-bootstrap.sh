#!/usr/bin/env bash
# Idempotent setup script for the Raspberry Pi Zero 2 W or Zero W of the ac-control CN105 controller.
# Enables hardware UART (/dev/serial0, 8E1 at 2400 baud, or 9600 with RPI_AGENT_BAUD in /etc/default/ac-rpi-agent,
# which this script never writes or removes; the agent's unit file, deploy/systemd/ac-rpi-agent.service, reads it
# and says how to set it), disables serial console & Bluetooth UART, sets the Pi up for low power, installs Python
# dependencies, configures the passwordless agent restart used by the deploy targets, and enables the ac-rpi-agent
# and ac-wifi-watchdog systemd units.
#
# Low power: the installed Pi takes its power from the indoor unit's CN105 +12 V pin, which has no
# published current rating, so by default the script
#   - adds maxcpus=1 to the single line of cmdline.txt, so Linux starts one CPU core. The line ends up
#     with maxcpus=1 exactly once: a line that already has it and no other maxcpus= value is left as it
#     is; otherwise every maxcpus= value (maxcpus=4, for example) is removed and maxcpus=1 is added at
#     the end of the line. A Zero W has one core anyway.
#   - sets dtparam=audio=off, camera_auto_detect=0 and display_auto_detect=0 in config.txt, each on
#     exactly one line that applies to every Pi model (before the first [section] line, or after an
#     [all] line). The first such line for an option is rewritten whatever its value, every other line
#     for it is removed, including lines in model sections such as [pi4] or [cm4], which would override
#     it on that model, and an option the file lacks is appended, after a new [all] line if the file ends
#     inside a model section. An appended dtparam line follows an empty "dtoverlay=" line when an overlay
#     is in scope, so it sets the base device tree's audio and not an overlay's parameter of that name.
#     Commented-out lines and dtparam lines that list several parameters are left as they are.
# Opt-out, only for a Pi that has its own power supply and is never powered by the indoor unit:
#     sudo env AC_PI_ALL_CORES=1 bash deploy/rpi-bootstrap.sh
# skips the one-core limit, so cmdline.txt gets no maxcpus=1 (a maxcpus= value already in the file
# stays, and the script says so); everything else is done as usual. AC_PI_ALL_CORES must be 1, 0 or unset.
# The changes take effect after a reboot.

set -euo pipefail

if (( EUID != 0 )); then
    echo "Run this script with sudo." >&2
    exit 1
fi
# The service unit and Pi Imager instructions use the pi account.
if ! id pi >/dev/null 2>&1; then
    echo "Create the pi account described in the setup guide before bootstrapping." >&2
    exit 1
fi
all_cores="${AC_PI_ALL_CORES:-0}"
if [ "$all_cores" != 0 ] && [ "$all_cores" != 1 ]; then
    echo "AC_PI_ALL_CORES must be 1 (keep every CPU core, only on a Pi with its own power supply), 0 or unset." >&2
    exit 1
fi
deploy_dir="$(cd "$(dirname "$0")" && pwd)"
agent_source="$(dirname "$deploy_dir")/rpi_agent"
test -f "$agent_source/server.py"

BOOT_DIR="/boot/firmware"
if [ ! -d "$BOOT_DIR" ]; then
    BOOT_DIR="/boot"
fi

CONFIG_TXT="$BOOT_DIR/config.txt"
CMDLINE_TXT="$BOOT_DIR/cmdline.txt"

# Print the maxcpus= tokens on the first (only) line of cmdline.txt, one per line.
maxcpus_tokens() {
    head -n 1 "$CMDLINE_TXT" | tr -s '[:space:]' '\n' | grep '^maxcpus=' || true
}

echo "[1/8] Configuring hardware UART in $CONFIG_TXT..."
if ! grep -q "^enable_uart=1" "$CONFIG_TXT"; then
    echo "enable_uart=1" >> "$CONFIG_TXT"
fi
if ! grep -q "^dtoverlay=disable-bt" "$CONFIG_TXT"; then
    echo "dtoverlay=disable-bt" >> "$CONFIG_TXT"
fi

echo "[2/8] Removing Linux serial console from $CMDLINE_TXT..."
# Drop every serial console token, with or without options such as ",115200n8". cmdline.txt stays one line.
sed -i -E 's/(^|[[:space:]])console=(serial0|serial1|ttyAMA[0-9]+|ttyS[0-9]+)(,[^[:space:]]*)?//g; s/^[[:space:]]+//' "$CMDLINE_TXT"
systemctl disable hciuart.service serial-getty@ttyAMA0.service serial-getty@ttyS0.service 2>/dev/null || true

if [ "$all_cores" = 1 ]; then
    echo "[3/8] Skipping the one-core limit in $CMDLINE_TXT: AC_PI_ALL_CORES=1 is set, so every CPU core stays on."
    if [ -n "$(maxcpus_tokens)" ]; then
        echo "      $CMDLINE_TXT already has $(maxcpus_tokens | tr '\n' ' ')from an earlier run. Delete it by hand to start every core."
    fi
else
    echo "[3/8] Limiting Linux to one CPU core (maxcpus=1 in $CMDLINE_TXT) to keep the Pi's draw low..."
    # Leave the line alone when maxcpus=1 is already its only maxcpus= token. Otherwise drop every maxcpus= token
    # and add maxcpus=1 at the end of the first line, keeping its line ending (or the lack of one).
    if [ "$(maxcpus_tokens)" != "maxcpus=1" ]; then
        sed -i -E '1{s/(^|[[:space:]])maxcpus=[^[:space:]]*//g; s/[[:space:]]*$/ maxcpus=1/; s/^[[:space:]]+//;}' "$CMDLINE_TXT"
    fi
fi

echo "[4/8] Turning off audio, camera auto-detection and display auto-detection in $CONFIG_TXT..."
# The rules are in the comment at the top of this script. awk always ends the file with a newline.
awk -v settings="dtparam=audio=off camera_auto_detect=0 display_auto_detect=0" '
    BEGIN {
        count = split(settings, wanted, " ")
        for (i = 1; i <= count; i++) {
            option[i] = wanted[i]
            sub(/=[^=]*$/, "", option[i])
        }
        every_model = 1
    }
    {
        line = $0
        cr = sub(/\r$/, "", line) ? "\r" : ""
        sub(/^[ \t]+/, "", line)
        sub(/[ \t]+$/, "", line)
        if (substr(line, 1, 1) == "[") {
            every_model = tolower(substr(line, 1, index(line, "]"))) == "[all]"
            print
            next
        }
        # An overlay counts as in scope even inside a model section; only an empty dtoverlay= that applies
        # to every model ends the scope.
        if (line == "dtoverlay=") {
            overlay_in_scope = overlay_in_scope && !every_model
        } else if (index(line, "dtoverlay=") == 1) {
            overlay_in_scope = 1
        }
        for (i = 1; i <= count; i++) {
            if (line == option[i] || (index(line, option[i] "=") == 1 && index(line, ",") == 0)) {
                if (every_model && !done[i]) {
                    print wanted[i] cr
                    done[i] = 1
                }
                next
            }
        }
        print
    }
    END {
        for (i = 1; i <= count; i++) {
            if (done[i]) {
                continue
            }
            if (!every_model) {
                print "[all]"
                every_model = 1
            }
            if (index(wanted[i], "dtparam=") == 1 && overlay_in_scope) {
                print "dtoverlay="
                overlay_in_scope = 0
            }
            print wanted[i]
        }
    }
' "$CONFIG_TXT" > "$CONFIG_TXT.ac-control-new"
# Replace config.txt only when something changed, so a second run leaves the file untouched.
if cmp -s "$CONFIG_TXT.ac-control-new" "$CONFIG_TXT"; then
    rm "$CONFIG_TXT.ac-control-new"
else
    mv "$CONFIG_TXT.ac-control-new" "$CONFIG_TXT"
fi

echo "[5/8] Installing Python serial & GPIO packages..."
apt-get update -qq
apt-get install -y -qq python3-serial python3-gpiozero rsync

echo "[6/8] Configuring user permissions (dialout + gpio + passwordless agent restart for make deploy-rpi)..."
usermod -aG dialout,gpio pi
echo "pi ALL=(root) NOPASSWD: /bin/systemctl restart ac-rpi-agent.service, /usr/bin/systemctl restart ac-rpi-agent.service" > /etc/sudoers.d/ac-rpi-agent
chmod 0440 /etc/sudoers.d/ac-rpi-agent

echo "[7/8] Installing systemd services (ac-rpi-agent & ac-wifi-watchdog)..."
install -d -o root -g root -m 0755 /opt/ac-control
install -d -o pi -g "$(id -gn pi)" -m 0755 /opt/ac-control/rpi_agent
# Copy as the service account so it can replace the files on its next OTA update.
sudo -u pi install -m 0644 "$agent_source"/*.py /opt/ac-control/rpi_agent/
install -o root -g root -m 0644 "$deploy_dir"/systemd/ac-rpi-agent.service \
    "$deploy_dir"/systemd/ac-wifi-watchdog.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable ac-rpi-agent.service ac-wifi-watchdog.timer

if [ "$all_cores" = 1 ]; then
    echo "[8/8] Setup complete. AC_PI_ALL_CORES=1 was set, so no CPU core limit was added: power this Pi from its own supply, never from the indoor unit. Reboot it once ('sudo reboot') for the UART, audio, camera and display changes to take effect."
else
    echo "[8/8] Setup complete. The Pi now runs on one CPU core to keep its draw low on the indoor unit's supply. Reboot it once ('sudo reboot') for the one-core limit and the UART, audio, camera and display changes to take effect."
fi
