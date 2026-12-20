"""Read-only discovery and connectivity diagnostics for the active local network."""

from __future__ import annotations

import ipaddress
import json
import platform
import re
import subprocess
import threading
from urllib.request import urlopen

PLUGIN = {
    "name": "network_radar",
    "description": (
        "Open the Network Radar in the Jarvis desktop UI and read the active local network. "
        "Use for scan my network, network radar, connected devices, router, Wi-Fi, local IP, "
        "or network latency. 'Close Network Radar' returns to the Arc Reactor. "
        "Reports devices already known to the PC on its active local network."
    ),
    "parameters": {"type": "OBJECT", "properties": {
        "action": {"type": "STRING", "enum": ["open", "scan", "close"]},
    }},
}

_scan_lock = threading.Lock()
_cancel_scan = None
_WINDOWS_SNAPSHOT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -AddressFamily IPv4 |
    Where-Object { $_.NextHop -ne '0.0.0.0' } |
    Sort-Object { [int]$_.RouteMetric + [int]$_.InterfaceMetric } |
    Select-Object -First 1
if ($null -eq $route) { '{}' ; exit }
$index = $route.InterfaceIndex
$ipv4 = Get-NetIPAddress -InterfaceIndex $index -AddressFamily IPv4 |
    Where-Object { $_.AddressState -eq 'Preferred' -and -not $_.SkipAsSource } |
    Select-Object -First 1
$neighbors = @(Get-NetNeighbor -InterfaceIndex $index -AddressFamily IPv4 |
    Where-Object { $_.State -notin ('Unreachable','Incomplete') } |
    Select-Object IPAddress, LinkLayerAddress, @{Name='State';Expression={$_.State.ToString()}})
[pscustomobject]@{
    adapter = $route.InterfaceAlias
    ip = $ipv4.IPAddress
    prefix = $ipv4.PrefixLength
    gateway = $route.NextHop
    neighbors = $neighbors
} | ConvertTo-Json -Compress -Depth 4
"""


def _command(arguments, timeout=5):
    return subprocess.run(arguments, capture_output=True, encoding="utf-8",
                          errors="replace", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _ipv4(text):
    try:
        return ipaddress.IPv4Address(text)
    except (ipaddress.AddressValueError, TypeError):
        return None


def _network_snapshot():
    if platform.system() != "Windows":
        raise RuntimeError("This Network Radar view requires Windows.")
    result = _command(["powershell.exe", "-NoProfile", "-Command", _WINDOWS_SNAPSHOT], 12)
    if result.returncode:
        raise RuntimeError("Windows could not read its network configuration.")
    data = json.loads(result.stdout or "{}")
    ip, gateway = _ipv4(data.get("ip")), _ipv4(data.get("gateway"))
    if not ip or not gateway or data.get("prefix") is None:
        raise RuntimeError("No active IPv4 network with a default gateway was found.")
    network = ipaddress.IPv4Network(f"{ip}/{data['prefix']}", strict=False)
    adapter = data.get("adapter") or "Unknown"
    try:
        wireless = _command(["netsh", "wlan", "show", "interfaces"]).stdout
    except (OSError, subprocess.TimeoutExpired):
        wireless = ""
    # Only use the SSID from the interface actually carrying the route.
    ssid = ""
    for block in re.split(r"\n\s*\n", wireless):
        alias = re.search(r"^\s*Name\s*:\s*(.+)$", block, re.I | re.M)
        name = re.search(r"^\s*SSID\s*:\s*(.+)$", block, re.I | re.M)
        if alias and name and alias.group(1).strip().casefold() == adapter.casefold():
            ssid = name.group(1).strip()
            break

    devices = {
        ip: {"ip": str(ip), "mac": "", "state": "Local", "role": "This PC"},
        gateway: {"ip": str(gateway), "mac": "", "state": "Configured", "role": "Gateway"},
    }
    for row in data.get("neighbors") or []:
        addr = _ipv4(row.get("IPAddress"))
        mac = str(row.get("LinkLayerAddress") or "").replace("-", ":").upper()
        if not addr or addr not in network or addr.is_multicast:
            continue
        if network.prefixlen < 31 and addr in (network.network_address, network.broadcast_address):
            continue
        if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
            continue
        if mac in {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}:
            continue
        role = devices.get(addr, {}).get("role", "Neighbor")
        devices[addr] = {"ip": str(addr), "mac": mac, "state": row.get("State") or "Cached", "role": role}
    ordered = sorted(devices, key=lambda addr: ({"This PC": 0, "Gateway": 1, "Neighbor": 2}[devices[addr]["role"]], addr))
    return {"adapter": adapter, "ssid": ssid, "ip": str(ip), "network": str(network),
            "gateway": str(gateway), "devices": [devices[addr] for addr in ordered]}


def _gateway_latency(address):
    try:
        result = _command(["ping.exe", "-n", "1", "-w", "1100", address], 3)
        if result.returncode == 0:
            found = re.search(r"\btime\s*([=<])\s*(\d+)\s*ms", result.stdout, re.I)
            if found:
                return ("<" if found[1] == "<" else "") + found[2] + " ms"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _internet_available():
    try:
        with urlopen("https://connectivitycheck.gstatic.com/generate_204", timeout=3) as response:
            return response.status == 204
    except (OSError, ValueError):
        return False


def _scan(player, cancelled):
    try:
        result = _network_snapshot()
        result["latency"] = _gateway_latency(result["gateway"])
        result["internet"] = _internet_available()
        result["state"] = "complete"
        if not cancelled.is_set():
            player.show_network_radar(result)
        count = sum(device["role"] == "Neighbor" for device in result["devices"])
        gateway = f"Gateway latency was {result['latency']}." if result["latency"] else "The gateway latency could not be measured."
        internet = "Internet access was verified." if result["internet"] else "Internet access could not be verified."
        summary = (f"Network Radar finished. This PC is {result['ip']}, gateway {result['gateway']}. "
                   f"{count} other local {'neighbor' if count == 1 else 'neighbors'} in the Windows cache. "
                   f"{gateway} {internet}")
    except Exception as exc:
        summary = f"Network Radar could not finish: {exc}"
        if not cancelled.is_set():
            player.show_network_radar({"state": "error", "message": summary})
    finally:
        _scan_lock.release()
    if cancelled.is_set():
        return
    player.write_log("SYS: " + summary)
    speak = getattr(player, "request_say", None)
    if callable(speak):
        speak("[SYSTEM] Report these completed Network Radar results briefly. " + summary)


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _cancel_scan
    show = getattr(player, "show_network_radar", None)
    if not callable(show):
        return "Network Radar needs the Jarvis desktop app."
    if (parameters or {}).get("action") == "close":
        if _cancel_scan is not None:
            _cancel_scan.set()
        show({"state": "close"})
        return "Closed Network Radar."
    if not _scan_lock.acquire(blocking=False):
        return "Network Radar is already scanning."
    try:
        cancelled = _cancel_scan = threading.Event()
        show({"state": "scanning", "cancel": cancelled})
        threading.Thread(target=_scan, args=(player, cancelled), daemon=True, name="network-radar").start()
    except Exception as exc:
        _scan_lock.release()
        return f"Network Radar could not start: {exc}"
    return "Opening Network Radar and reading the local network. I will report what Windows finds."
