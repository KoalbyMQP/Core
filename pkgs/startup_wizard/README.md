# startup_wizard

First-boot setup wizard for ZaraOS. Walks through a 7-screen flow to configure the robot's name, connect to WiFi, and pair with the Driver Station. Built with Pygame.

The wizard does not pull container images: Cortex pulls every package in `requirements.json` that is missing when it starts it.

## Screen Flow

1. **Welcome** -- intro splash
2. **Name** -- set the robot's name (writes hostname + config)
3. **WiFi Scan** -- scan for available networks
4. **WiFi Password** -- enter password for selected network
5. **Connecting** -- connect to WiFi, verify internet
6. **Pair** -- show the IP address and a Cortex pairing code for the Driver Station
7. **Done** -- setup complete, writes `/run/zaraos/.setup-done`

The wizard only runs when `/run/zaraos/.setup-done` does NOT exist.

## ROS2 Integration

WiFi scan and connect operations are routed through ROS2 services (`/zaraos/wifi/scan`, `/zaraos/wifi/connect`) served by `cortex_bridge`. Local operations (hostname, config files) are handled directly.

**Module injection pattern**: `system_ros.py` implements the same interface as `system.py`. When ROS2 is available, `main.py` injects `system_ros` into `sys.modules["system"]` before screens are imported, so screen code calls `system.scan_networks()` without knowing whether ROS2 is behind it.

## Bluetooth setup

While the wizard runs, `ble_server.py` advertises a Bluetooth LE service so the Driver Station can find the robot's IP (**Find IP with Bluetooth**) and put it on WiFi without a network connection. It talks to the host's `bluetoothd` over D-Bus (the container needs `/run/dbus` mounted). Because it lives in the wizard, the robot stops advertising once setup is done.

The message format (service/characteristic UUIDs, `get-ip` request, `0,<ip>` / `1,<error>` responses) is in `ble_protocol.py` and must match the Driver Station's `lib/ble-get-ip.ts`.

Commands:

| Request | Reply |
|---|---|
| `get-ip` | `0,<ip>` |
| `set-time {"epoch": <unix seconds>}` | `0,ok`; sets the Pi's clock, which certificate-based WiFi (WPI Wireless) needs before the Pi is online |
| `wifi-scan` | `0,[{"ssid": "...", "signal": 0-100}, ...]` |
| `wifi-connect {"ssid": "...", "password": "..."}` | `0,<new ip>`; joins a WPA-PSK network |

WiFi commands use the same backend as the touchscreen screens (`system_ros` in the container), so both setup paths behave the same. Connecting to WiFi does not finish setup: the wizard, and Bluetooth, keep running until setup is completed on the touchscreen.

Test against a Linux machine with BlueZ instead of a Pi:

```bash
sudo python3 -m startup_wizard.ble_server
```

Without a Bluetooth adapter (desktop, QEMU) it logs a message and the wizard runs normally.

Unit tests for the protocol: `pytest -o pythonpath=. test`

## Desktop Testing

```bash
python -m startup_wizard.test_desktop
```

This swaps in `system_mock.py` (simulated WiFi, no real hardware calls) so the full flow can be exercised on macOS/Linux without `wpa_cli` or a running Cortex.

## Display

1024x600 pixels. Uses KMSDRM on Raspberry Pi for direct framebuffer rendering.

## Dependencies

- `zaraos_interfaces`
- `cortex_bridge` (provides WiFi services)
- `pygame`

## Run

```bash
ros2 run startup_wizard startup_wizard_node
```
