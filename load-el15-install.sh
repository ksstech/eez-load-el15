#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  load-el15-install.sh  —  Install / update the ALIENTEK EL15 SCPI bridge
#
#  Raspberry Pi OS (bookworm) or Ubuntu with a Bluetooth adapter.  Run as the
#  user the service should run as, from a checkout of this repo:
#      bash load-el15-install.sh [EL15-BLE-address]
#  Without an address the bridge scans for a name starting "EL15".  Safe to
#  re-run: it restarts the service so updated files are loaded.
#
#  1. python3 + python3-bleak + rfkill (apt; bleak talks to BlueZ over D-Bus)
#  2. Bluetooth controller unblocked (rfkill) and powered on
#  3. Files to /opt/ate-load-el15/
#  4. systemd bridge service (enable + restart)
#  5. systemd health-check timer
#  6. Smoke test: *IDN? over TCP
#
#  The EL15 has no USB data link (its USB-C port is power input), so there is
#  no udev rule here - unlike eez-psu-dp100 / eez-psu-ps2k.
# ─────────────────────────────────────────────────────────────────────────────
set -e

INSTALL_DIR="/opt/ate-load-el15"
SERVICE="load-el15-bridge"
TCP_PORT="5027"
ADDRESS="${1:-auto}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo ""
echo "═══════════════════════════════════════════════════"
echo "  ALIENTEK EL15 SCPI bridge — installer"
echo "═══════════════════════════════════════════════════"

echo "[1/6] Packages (python3, python3-bleak, rfkill)..."
sudo apt-get update -qq
sudo apt-get install -y python3 python3-bleak rfkill
python3 -c "import bleak; print('  bleak', getattr(bleak, '__version__', 'installed'))" 2>/dev/null \
    || python3 -c "import importlib.metadata as m; print('  bleak', m.version('bleak'))"

echo "[2/6] Bluetooth controller..."
# A soft rfkill block leaves the controller unpowered ("Powered: no" in
# bluetoothctl show).  systemd-rfkill restores the unblocked state at boot.
sudo rfkill unblock bluetooth
sudo systemctl enable --now bluetooth >/dev/null
sleep 1
bluetoothctl power on >/dev/null || true
bluetoothctl show | grep -E "Controller|Powered" | sed 's/^/  /'

echo "[3/6] Files -> $INSTALL_DIR..."
sudo mkdir -p "$INSTALL_DIR"
sudo cp "$SCRIPT_DIR/load_el15_driver.py" "$SCRIPT_DIR/load_el15_bridge.py" \
        "$SCRIPT_DIR/scpi_core.py" "$SCRIPT_DIR/load-el15-monitor.py" \
        "$SCRIPT_DIR/load-el15-bridge.sh" "$INSTALL_DIR/"
sudo chmod +x "$INSTALL_DIR/load-el15-bridge.sh"
sudo chown -R "$USER:$USER" "$INSTALL_DIR"

echo "[4/6] Bridge service (address: $ADDRESS)..."
sed -e "s/^User=.*/User=$USER/" -e "s/--address [^ ]*/--address $ADDRESS/" \
    "$SCRIPT_DIR/ate-load-el15-bridge.service" | sudo tee /etc/systemd/system/$SERVICE.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE" >/dev/null
sudo systemctl restart "$SERVICE"

echo "[5/6] Health-check timer..."
sed "s/^User=.*/User=$USER/" "$SCRIPT_DIR/ate-load-el15-monitor.service" \
    | sudo tee /etc/systemd/system/ate-load-el15-monitor.service >/dev/null
sudo cp "$SCRIPT_DIR/ate-load-el15-monitor.timer" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ate-load-el15-monitor.timer >/dev/null

echo "[6/6] Smoke test..."
sleep 3
IDN=$(python3 -c "
import socket
try:
    s = socket.create_connection(('127.0.0.1', $TCP_PORT), timeout=5)
    s.sendall(b'*IDN?\n'); print(s.recv(256).decode().strip())
except Exception as e:
    print('FAILED:', e)
")
echo "  *IDN? -> $IDN   (serial field 0 = EL15 not connected yet; the bridge keeps scanning)"

echo ""
echo "  Service : $(systemctl is-active $SERVICE)"
echo "  EEZ Studio -> Add instrument -> Ethernet  $(hostname -I | awk '{print $1}')  port $TCP_PORT"
echo "  Logs    : sudo journalctl -u $SERVICE -f"
echo "  Find the EL15's address: python3 $INSTALL_DIR/load_el15_driver.py --scan"
echo ""
