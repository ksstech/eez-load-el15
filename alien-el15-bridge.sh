#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  alien-el15-bridge.sh  —  Manual/debug launcher for alien_el15_bridge.py
#  For production use the systemd service:  sudo systemctl start alien-el15-bridge
# ─────────────────────────────────────────────────────────────────────────────
ADDRESS="auto"                 # or the EL15's BLE address: python3 alien_el15_driver.py --scan
TCP_PORT="5027"
BIND_HOST="0.0.0.0"            # 127.0.0.1 = this host only

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! bluetoothctl show 2>/dev/null | grep -q "Powered: yes"; then
    echo "NOTE: the Bluetooth controller is not powered on."
    echo "      sudo rfkill unblock bluetooth && bluetoothctl power on"
fi

exec python3 "$SCRIPT_DIR/alien_el15_bridge.py" --address "$ADDRESS" --host "$BIND_HOST" --tcp-port "$TCP_PORT"
