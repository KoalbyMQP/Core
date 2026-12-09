"""
Network + Cortex pairing helpers shared by system.py and system_ros.py.

The wizard container runs with --net=host, so the loopback-only
/internal/auth/pending endpoint is readable from here.
"""

import json
import re
import socket
import time
import urllib.error
import urllib.request
from datetime import datetime

from startup_wizard.constants import CORTEX_URL


def get_ip_address():
    """Return the primary IPv4 address, or None if there is no route.

    Connecting a UDP socket sends no packets; it only asks the kernel which
    local address it would use to reach the given host.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        return None if ip.startswith("0.") else ip
    except OSError:
        return None
    finally:
        s.close()


def get_wifi_ssid():
    # The image has no wpa_cli, so ask the host's wpa_supplicant over its
    # control socket. Imported here because system.py imports this module.
    from startup_wizard.system import _wpa_status
    try:
        fields = _wpa_status()
    except OSError:
        return None
    if fields.get("wpa_state") != "COMPLETED":
        return None
    return fields.get("ssid") or None


def has_internet(host="8.8.8.8", port=53, timeout=3):
    # The image has no ping, so open a TCP connection (Google DNS) instead.
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def get_network_info():
    """Return {"online": bool, "ip": str|None, "ssid": str|None}.

    ssid is None when the connection is wired (or WiFi isn't associated).
    """
    ip = get_ip_address()
    return {
        "online": ip is not None and has_internet(),
        "ip": ip,
        "ssid": get_wifi_ssid(),
    }


def _cortex(method, path, timeout=3):
    """Return (http_status, json_or_None). Status 0 means Cortex is unreachable."""
    req = urllib.request.Request(f"{CORTEX_URL}{path}", method=method,
                                 data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        return 0, None


def _parse_go_time(s):
    try:
        s = s.replace("Z", "+00:00")
        # Python's fromisoformat only accepts up to 6 fractional digits.
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)
        return datetime.fromisoformat(s).timestamp()
    except (AttributeError, ValueError):
        return None


def start_pairing():
    """The code is never in this response — read it via get_pending_pair()."""
    status, _ = _cortex("POST", "/auth/pair/start")
    return status == 200


def get_pending_pair():
    """Return ("ok", code, expires_at) / ("none", None, None) / ("unreachable", None, None)."""
    status, data = _cortex("GET", "/internal/auth/pending")
    if status == 200 and data and data.get("code"):
        expires = _parse_go_time(data.get("expires_at")) or time.time() + 120
        return "ok", data["code"], expires
    if status == 404:
        return "none", None, None
    return "unreachable", None, None
