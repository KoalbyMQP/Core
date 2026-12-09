import hashlib
import os
import signal
import socket
import subprocess
import threading
import time
from startup_wizard.constants import *
from startup_wizard.net import (  # noqa: F401  (re-exported for screens)
    get_network_info,
    start_pairing,
    get_pending_pair,
)


def _run(cmd, **kwargs):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, **kwargs)


# ── WiFi ──────────────────────────────────────────────────────────────────────
#
# The host OS owns WiFi: S41-wifi.sh runs wpa_supplicant (config in
# WPA_CONF_PATH on /data) and `udhcpc -b` for wlan0 on every boot, so WiFi
# keeps working after this container exits. The wizard only talks to that
# wpa_supplicant through its control socket, which S55 shares with the
# container (-v /var/run/wpa_supplicant). Our reply socket is created in the
# same shared directory so the host daemon can send answers back to it.

WPA_IFACE = "wlan0"


def _wpa_request(command, timeout=5.0):
    """Send one command to the host wpa_supplicant, return its reply text."""
    server = os.path.join(WPA_CTRL_DIR, WPA_IFACE)
    client = os.path.join(WPA_CTRL_DIR, f"wizard-{os.getpid()}-{threading.get_ident()}")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        try:
            os.unlink(client)
        except FileNotFoundError:
            pass
        sock.bind(client)
        sock.settimeout(timeout)
        sock.connect(server)
        sock.send(command.encode())
        return sock.recv(16384).decode(errors="replace")
    finally:
        sock.close()
        try:
            os.unlink(client)
        except FileNotFoundError:
            pass


def _wpa_status():
    """Return wpa_supplicant STATUS as a dict (empty if unreachable)."""
    try:
        reply = _wpa_request("STATUS")
    except OSError:
        return {}
    return dict(line.split("=", 1) for line in reply.splitlines() if "=" in line)


def _wpa_conf(ssid, password):
    """wpa_supplicant config for one WPA2-PSK network.

    The SSID is written as hex and the password as the derived 256-bit PSK,
    so quotes or other special characters can't break the file, and the
    plain-text password is never stored.
    """
    psk = hashlib.pbkdf2_hmac("sha1", password.encode(), ssid.encode(), 4096, 32).hex()
    return (
        f"ctrl_interface={WPA_CTRL_DIR}\n"
        "update_config=1\n"
        "ap_scan=1\n"
        "network={\n"
        f"    ssid={ssid.encode().hex()}\n"
        f"    psk={psk}\n"
        "    key_mgmt=WPA-PSK\n"
        "}\n"
    )


def _renew_dhcp():
    """Ask the host's udhcpc for wlan0 to retry now (SIGUSR1 = renew).

    Without this it may sit in its retry back-off for ~30 s after joining.
    Works because the container runs with --pid=host.
    """
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue
        if (
            args
            and os.path.basename(args[0]) == b"udhcpc"
            and WPA_IFACE.encode() in args
        ):
            try:
                os.kill(int(pid), signal.SIGUSR1)
            except OSError:
                pass


def _wlan_ip():
    from startup_wizard.ble_protocol import interface_addresses

    return interface_addresses().get(WPA_IFACE)


def scan_networks():
    """Return list of (ssid, signal_pct) sorted by signal strength."""
    try:
        _wpa_request("SCAN")
        time.sleep(3)
        reply = _wpa_request("SCAN_RESULTS")
    except OSError as e:
        print(f"[startup_wizard] wifi scan failed: {e}", flush=True)
        return []
    networks = []
    for line in reply.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        try:
            signal_dbm = int(parts[2])
            ssid = parts[4].strip()
            if not ssid:
                continue
            # Convert dBm to 0-100
            signal_pct = max(0, min(100, 2 * (signal_dbm + 100)))
            networks.append((ssid, signal_pct))
        except (ValueError, IndexError):
            continue
    # Deduplicate, keep strongest
    seen = {}
    for ssid, sig in networks:
        if ssid not in seen or sig > seen[ssid]:
            seen[ssid] = sig
    return sorted(seen.items(), key=lambda x: -x[1])


def connect_wifi(ssid, password, join_timeout=20, dhcp_timeout=30):
    """Join a WPA2-PSK network via the host wpa_supplicant. Returns (ok, message).

    The config is saved on /data, so the host reconnects on every boot.
    """
    os.makedirs(DATA_CONFIG_DIR, exist_ok=True)
    tmp = WPA_CONF_PATH + ".tmp"
    with open(tmp, "w") as f:
        f.write(_wpa_conf(ssid, password))
    os.chmod(tmp, 0o600)
    os.replace(tmp, WPA_CONF_PATH)

    try:
        reply = _wpa_request("RECONFIGURE").strip()
    except OSError as e:
        return False, f"WiFi service not reachable: {e}"
    if reply != "OK":
        return False, f"wpa_supplicant rejected the config: {reply}"

    deadline = time.time() + join_timeout
    while _wpa_status().get("wpa_state") != "COMPLETED":
        if time.time() > deadline:
            return False, f"Could not join {ssid} (wrong password or out of range)"
        time.sleep(1)

    _renew_dhcp()
    deadline = time.time() + dhcp_timeout
    while not _wlan_ip():
        if time.time() > deadline:
            return False, f"Joined {ssid} but got no IP address (DHCP)"
        time.sleep(1)

    return True, "Connected"


def verify_internet(host="8.8.8.8", port=53, timeout=5):
    """True if we can open a TCP connection to a public DNS server."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ── Hostname ──────────────────────────────────────────────────────────────────


def set_hostname(name):
    safe = "".join(c for c in name.lower() if c.isalnum() or c == "-")
    safe = safe.strip("-") or "zaraos"
    _run(f"hostname {safe}")
    try:
        with open(HOSTNAME_PATH, "w") as f:
            f.write(safe + "\n")
    except OSError:
        pass
    return safe


# ── Robot config ──────────────────────────────────────────────────────────────


def write_robot_config(name):
    os.makedirs(DATA_CONFIG_DIR, exist_ok=True)
    with open(ROBOT_CONFIG_PATH, "w") as f:
        f.write(f"ROBOT_NAME={name}\n")


# ── Container pulls ───────────────────────────────────────────────────────────


class PullJob:
    """
    Pulls a list of container images in sequence.
    Thread-safe status updates for the UI to poll.
    """

    def __init__(self, images):
        self.images = images
        self.total = len(images)
        self.done = 0
        self.current = ""
        self.status = "pending"  # pending | running | success | error
        self.error = ""
        self._thread = None

    def start(self):
        self.status = "running"
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    PULL_TIMEOUT = 15 * 60  # seconds per image

    def _run(self):
        for img in self.images:
            self.current = img
            try:
                r = subprocess.run(
                    ["nerdctl", "pull", img],
                    capture_output=True,
                    text=True,
                    timeout=self.PULL_TIMEOUT,
                )
            except FileNotFoundError:
                return self._fail("nerdctl is not installed in the wizard image")
            except subprocess.TimeoutExpired:
                return self._fail(f"Timed out pulling {img}")
            except Exception as e:
                return self._fail(f"Failed to pull {img}: {e}")
            if r.returncode != 0:
                return self._fail(f"Failed to pull {img}: {r.stderr.strip()}")
            self.done += 1
        self.status = "success"

    def _fail(self, msg):
        print(f"[startup_wizard] {msg}", flush=True)
        self.error = msg
        self.status = "error"

    @property
    def progress(self):
        if self.total == 0:
            return 1.0
        base = self.done / self.total
        # Each image counts as one unit; we can't get sub-image progress from nerdctl easily
        return base

    def is_done(self):
        return self.status in ("success", "error")


# ── Finalize ──────────────────────────────────────────────────────────────────


def finalize_setup():
    os.makedirs(DATA_CONFIG_DIR, exist_ok=True)
    open(SETUP_DONE_FLAG, "w").close()
