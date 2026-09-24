# EL15 bridge on the Raspberry Pi (LAN server)

Runs the EL15 bridge on the RPi 5 (`vh-rp5`, 192.168.1.6), using the RPi's
built-in Bluetooth, so the load is reachable at `192.168.1.6:5027`. The EL15
must be within Bluetooth range of the RPi, about 10 m in the open.

Port map on this RPi: **5025** EA PS2000B, **5026** DP100, **5027** EL15.

## State of the RPi's Bluetooth (checked 2026-09-23)

| Item | Observed |
|---|---|
| Controller | `2C:CF:67:BD:A6:71`, **Powered: no** |
| Cause | rfkill soft-block: `/sys/class/rfkill/rfkill0` type bluetooth, `soft=1` |
| `/etc/bluetooth/main.conf` | `AutoEnable=true` |
| D-Bus policy | `context="default"` allows `org.bluez`, so no extra group is needed |
| bleak | not installed; apt candidate `python3-bleak 0.20.2-1` |
| `rfkill` tool | installed (`/usr/sbin/rfkill`), but not on a normal user's `PATH`, so run it with `sudo` |

`alien-el15-install.sh` fixes all of this:
- it installs `python3-bleak` (0.20.2, with `python3-dbus-fast`) and makes
  sure `rfkill` is present;
- it runs `rfkill unblock bluetooth`, and systemd-rfkill keeps the unblocked
  state across reboots;
- it powers the controller on.

## Install

1. On the EL15: **Settings → Others → Bluetooth → ON**.
2. Copy this repo to the RPi, then (HOST / bash):
   ```bash
   bash ~/eez-alien-el15/alien-el15-install.sh
   ```
3. Find the EL15's address and pin it. A pinned address connects faster and
   can't pick up a second EL15 (HOST / bash):
   ```bash
   python3 /opt/alien-el15/alien_el15_driver.py --scan
   bash ~/eez-alien-el15/alien-el15-install.sh AA:BB:CC:DD:EE:FF
   ```
4. Verify (HOST / bash):
   ```bash
   python3 /opt/alien-el15/alien-el15-monitor.py
   ```

## Service management

(HOST / bash)
```bash
sudo systemctl status alien-el15-bridge
sudo journalctl -u alien-el15-bridge -f
journalctl -t alien-el15-monitor -n 20 --no-pager
```

## Behaviour when the link drops

The watchdog polls about once a second, the official app's rate. Two missed
polls mark the link down. It then reconnects to the last address, falls back
to a scan, and retries every 10 s, without holding up clients. While the link
is down:
- `*IDN?` still answers;
- measurements return `9.91E+37` and queue `-241`;
- `STAT:QUES:COND?` bit 12 is set.

## Troubleshooting

| Symptom | Check |
|---|---|
| `no BLE advertiser named 'EL15*'` | Bluetooth is off on the EL15, the unit is out of range, or it was renamed: pass `--name` or `--address`. `bluetoothctl show` must say `Powered: yes`. |
| `org.bluez.Error.NotReady` | Controller blocked: `sudo rfkill unblock bluetooth && bluetoothctl power on` |
| `Device with address … was not found`, yet `bluetoothctl info <addr>` says `Connected: yes` | An **orphaned link**: the RPi holds a BLE link nobody owns, so the EL15 stops advertising. The driver drops it automatically before each connect attempt (log: `Dropping stale BLE link`). By hand: `bluetoothctl disconnect <addr>`. Seen on 2026-09-24 after a service restart that didn't close the link, which is now fixed: SIGTERM runs the normal shutdown. |
| Connects, then `-240` timeouts | Weak signal, or the phone app is connected. The EL15 accepts one BLE central at a time **[INFERENCE: typical BLE peripheral behaviour; unverified]**. |
| EL15 shows "insufficient supply" | Its USB-C supply is too weak; the load then refuses to switch on (manual FAQ) |
