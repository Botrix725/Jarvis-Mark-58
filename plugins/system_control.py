"""Mark LV / Jarvis Windows system-control plugin.

Place this single file in Mark-LV-main/plugins/system_control.py.
No changes to main.py or other project files are required.

Supported devices/actions:
  bluetooth: on, off, status
  wifi:      on, off, status
  volume:    up, down, mute, unmute, set, status
  brightness: up, down, set, status (where monitor hardware supports it)

Some Windows operations (notably Wi-Fi adapter enable/disable) may require
running Jarvis with appropriate permissions. This plugin never opens Settings.
"""
from __future__ import annotations

import base64
import ctypes
import os
import platform
import re
import subprocess
from typing import Tuple

PLUGIN = {
    "name": "system_control",
    "description": (
        "Control supported Windows system settings in the background without opening Settings. "
        "Use for Bluetooth on/off/status, Wi-Fi on/off/status, volume up/down/mute/unmute/set/status, "
        "and screen brightness up/down/set/status. Arguments must specify device and action; "
        "for volume or brightness set, include value from 0 to 100. Do not use for ESP32 lights."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "device": {
                "type": "STRING",
                "description": "One of: bluetooth, wifi, volume, brightness."
            },
            "action": {
                "type": "STRING",
                "description": "Action: on, off, status, up, down, mute, unmute, or set (depending on device)."
            },
            "value": {
                "type": "INTEGER",
                "description": "Optional target percentage 0-100 for volume/brightness set, or step size for up/down."
            }
        },
        "required": ["device", "action"]
    }
}


def _powershell(script: str, *, env_extra: dict | None = None, timeout: int = 15) -> Tuple[int, str]:
    """Run a hidden, non-interactive PowerShell command and return output."""
    env = os.environ.copy()
    if env_extra:
        env.update({str(k): str(v) for k, v in env_extra.items()})
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
         "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True, text=True, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=env,
    )
    out = (result.stdout or "").strip()
    if not out:
        out = (result.stderr or "").strip()
    return result.returncode, out


_BT_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType=WindowsRuntime]
  $null = [Windows.Devices.Radios.RadioState, Windows.System.Devices, ContentType=WindowsRuntime]
  function Wait-WinRT($operation, $resultType) {
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
      $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
      $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    if ($null -eq $method) { throw 'Windows Runtime async helper unavailable.' }
    $task = $method.MakeGenericMethod($resultType).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
  }
  $listType = [System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]
  $radios = Wait-WinRT ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) $listType
  $radio = $null
  foreach ($item in $radios) { if ($item.Kind.ToString() -eq 'Bluetooth') { $radio = $item; break } }
  if ($null -eq $radio) { Write-Output 'ERROR: No Bluetooth radio was exposed by Windows.'; exit 2 }
  $action = $env:JARVIS_SYSTEM_ACTION
  if ($action -ne 'status') {
    if ($action -eq 'on') { $desired = [Windows.Devices.Radios.RadioState]::On }
    elseif ($action -eq 'off') { $desired = [Windows.Devices.Radios.RadioState]::Off }
    else { Write-Output 'ERROR: Unsupported Bluetooth action.'; exit 2 }
    $statusType = [Windows.Devices.Radios.RadioAccessStatus, Windows.System.Devices, ContentType=WindowsRuntime]
    $access = Wait-WinRT ($radio.SetStateAsync($desired)) $statusType
    if ($access.ToString() -ne 'Allowed') { Write-Output ('ERROR: Windows denied Bluetooth control (' + $access.ToString() + ').'); exit 3 }
    $radios = Wait-WinRT ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) $listType
    foreach ($item in $radios) { if ($item.Kind.ToString() -eq 'Bluetooth') { $radio = $item; break } }
  }
  Write-Output ('STATUS:' + $radio.State.ToString())
} catch { Write-Output ('ERROR: ' + $_.Exception.Message); exit 1 }
'''

_WIFI_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
try {
  $action = $env:JARVIS_SYSTEM_ACTION
  $all = @(Get-NetAdapter -Physical -ErrorAction Stop | Where-Object {
    $_.Name -match 'Wi-?Fi|WLAN|Wireless' -or $_.InterfaceDescription -match 'Wi-?Fi|WLAN|Wireless|802\.11'
  })
  if ($all.Count -eq 0) { Write-Output 'ERROR: Could not identify a physical Wi-Fi adapter.'; exit 2 }
  if ($action -eq 'on') {
    foreach ($a in $all) { Enable-NetAdapter -Name $a.Name -Confirm:$false -ErrorAction Stop }
  } elseif ($action -eq 'off') {
    foreach ($a in $all) { Disable-NetAdapter -Name $a.Name -Confirm:$false -ErrorAction Stop }
  } elseif ($action -ne 'status') { Write-Output 'ERROR: Unsupported Wi-Fi action.'; exit 2 }
  Start-Sleep -Milliseconds 700
  $all = @(Get-NetAdapter -Physical | Where-Object {
    $_.Name -match 'Wi-?Fi|WLAN|Wireless' -or $_.InterfaceDescription -match 'Wi-?Fi|WLAN|Wireless|802\.11'
  })
  if (@($all | Where-Object { $_.Status -eq 'Up' }).Count -gt 0) { Write-Output 'STATUS:ON' }
  else { Write-Output 'STATUS:OFF' }
} catch { Write-Output ('ERROR: ' + $_.Exception.Message); exit 1 }
'''

_BRIGHTNESS_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
try {
  $action = $env:JARVIS_SYSTEM_ACTION
  $value = [int]$env:JARVIS_SYSTEM_VALUE
  $methods = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop)
  if ($methods.Count -eq 0) { Write-Output 'ERROR: No brightness control is exposed by this display.'; exit 2 }
  if ($action -eq 'status') {
    $readings = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop)
    if ($readings.Count -eq 0) { Write-Output 'ERROR: Brightness status is unavailable.'; exit 2 }
    $avg = [int][Math]::Round(($readings | Measure-Object -Property CurrentBrightness -Average).Average)
    Write-Output ('STATUS:' + $avg)
    exit 0
  }
  $readings = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue)
  $current = 50
  if ($readings.Count -gt 0) { $current = [int]$readings[0].CurrentBrightness }
  if ($action -eq 'up') { $target = [Math]::Min(100, $current + [Math]::Max(1,$value)) }
  elseif ($action -eq 'down') { $target = [Math]::Max(0, $current - [Math]::Max(1,$value)) }
  elseif ($action -eq 'set') { $target = [Math]::Max(0, [Math]::Min(100, $value)) }
  else { Write-Output 'ERROR: Unsupported brightness action.'; exit 2 }
  foreach ($m in $methods) { $null = Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{ Timeout=1; Brightness=$target } -ErrorAction Stop }
  Start-Sleep -Milliseconds 250
  Write-Output ('STATUS:' + $target)
} catch { Write-Output ('ERROR: ' + $_.Exception.Message); exit 1 }
'''


def _volume_with_pycaw(action: str, value: int | None) -> str | None:
    """Use pycaw if installed; return None when unavailable."""
    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        endpoint = cast(interface, POINTER(IAudioEndpointVolume))
        if action == "status":
            return f"STATUS:{round(endpoint.GetMasterVolumeLevelScalar() * 100)}"
        if action == "mute":
            endpoint.SetMute(1, None)
        elif action == "unmute":
            endpoint.SetMute(0, None)
        elif action == "up":
            amount = max(1, min(100, value if value is not None else 10)) / 100.0
            endpoint.SetMasterVolumeLevelScalar(min(1.0, endpoint.GetMasterVolumeLevelScalar() + amount), None)
        elif action == "down":
            amount = max(1, min(100, value if value is not None else 10)) / 100.0
            endpoint.SetMasterVolumeLevelScalar(max(0.0, endpoint.GetMasterVolumeLevelScalar() - amount), None)
        elif action == "set":
            endpoint.SetMasterVolumeLevelScalar(max(0, min(100, int(value or 0))) / 100.0, None)
        return f"STATUS:{round(endpoint.GetMasterVolumeLevelScalar() * 100)};MUTED:{int(bool(endpoint.GetMute()))}"
    except ImportError:
        return None
    except Exception as exc:
        return f"ERROR: Windows audio control failed: {exc}"


def _volume(action: str, value: int | None) -> str:
    result = _volume_with_pycaw(action, value)
    if result is not None:
        return result
    # Built-in fallback: media keys work without opening Settings, but cannot
    # reliably set an exact percentage or query the current level.
    key_map = {"up": 0xAF, "down": 0xAE, "mute": 0xAD, "unmute": 0xAF}
    if action == "status" or action == "set":
        return "ERROR: Exact volume set/status requires the optional pycaw and comtypes packages. Volume up/down/mute/unmute work without them."
    vk = key_map.get(action)
    if vk is None:
        return "ERROR: Unsupported volume action."
    presses = 1
    if action in ("up", "down"):
        presses = max(1, min(10, round((value if value is not None else 10) / 10)))
    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(presses):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    if action == "unmute":
        return "Volume-up key sent to restore sound."
    return f"Volume {action} command sent."


def run(parameters: dict, player=None, session_memory=None) -> str:
    """Entry point required by Mark LV's plugin loader."""
    if platform.system() != "Windows":
        return "Sir, this system-control plugin currently supports Windows only."

    device = str(parameters.get("device", "")).strip().lower().replace(" ", "_")
    action = str(parameters.get("action", "")).strip().lower()
    value_raw = parameters.get("value", None)
    try:
        value = int(value_raw) if value_raw is not None else None
    except (TypeError, ValueError):
        value = None
    if value is not None:
        value = max(0, min(100, value))

    aliases = {"bluetooth_radio": "bluetooth", "wi_fi": "wifi", "screen_brightness": "brightness", "master_volume": "volume"}
    device = aliases.get(device, device)
    allowed = {
        "bluetooth": {"on", "off", "status"},
        "wifi": {"on", "off", "status"},
        "volume": {"up", "down", "mute", "unmute", "set", "status"},
        "brightness": {"up", "down", "set", "status"},
    }
    if device not in allowed:
        return "Sir, I can control Bluetooth, Wi-Fi, volume, or screen brightness."
    if action not in allowed[device]:
        return f"Sir, '{action}' is not supported for {device}."
    if action == "set" and value is None:
        return f"Sir, tell me the target percentage from 0 to 100 for {device}."

    try:
        if device == "volume":
            output = _volume(action, value)
        elif device == "brightness":
            _, output = _powershell(_BRIGHTNESS_SCRIPT, env_extra={
                "JARVIS_SYSTEM_ACTION": action,
                "JARVIS_SYSTEM_VALUE": value if value is not None else 10,
            })
        else:
            script = _BT_SCRIPT if device == "bluetooth" else _WIFI_SCRIPT
            _, output = _powershell(script, env_extra={"JARVIS_SYSTEM_ACTION": action})
    except FileNotFoundError:
        return "Sir, PowerShell was not found, so I couldn't control that setting."
    except subprocess.TimeoutExpired:
        return f"Sir, the {device} operation timed out."
    except Exception as exc:
        return f"Sir, system control failed: {exc}"

    if output.startswith("ERROR:"):
        msg = f"Sir, I couldn't control {device} in the background. {output[6:].strip()}"
    elif output.startswith("STATUS:"):
        status = output.split(":", 1)[1].split(";", 1)[0].strip()
        if device == "volume" and "MUTED:" in output:
            muted = output.split("MUTED:", 1)[1].strip() == "1"
            msg = f"System volume is {status} percent and {'muted' if muted else 'unmuted'}."
        elif device == "brightness":
            msg = f"Screen brightness is {status} percent."
        else:
            state = status.upper()
            msg = f"{device.capitalize()} is {state}." if action == "status" else f"{device.capitalize()} is now {state}."
    else:
        msg = output or f"Sir, I sent the {device} command, but Windows did not return a status."

    if player:
        try:
            player.write_log(f"JARVIS: {msg}")
        except Exception:
            pass
    return msg
