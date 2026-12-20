"""Install catalog software and manage Windows settings from Jarvis."""

import os
import re
import shutil
import subprocess
import sys
import threading

from core import confirm
from core.undo import push_undo

_SETTINGS_PAGES = {
    "apps": "appsfeatures",
    "bluetooth": "bluetooth",
    "default apps": "defaultapps",
    "display": "display",
    "network": "network-status",
    "notifications": "notifications",
    "power": "powersleep",
    "privacy": "privacy",
    "sound": "sound",
    "storage": "storagesense",
    "windows update": "windowsupdate",
}
_SOURCES = {"winget", "msstore"}
_PACKAGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_POWER_SCHEME = re.compile(
    r"([a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})\s+\(([^\r\n]*)\)",
    re.IGNORECASE,
)
_install_lock = threading.Lock()
_power_lock = threading.Lock()

PLUGIN = {
    "name": "windows_management",
    "description": (
        "Use when the user requests installing Windows software, finding an app in "
        "WinGet, opening a named Windows Settings page, or listing or changing the "
        "Windows power plan. For an install, find the package first if the user only "
        "gave an app name. If the match is ambiguous, ask which app they mean. "
        "Pass the exact package ID and source to install_software, which asks the "
        "user to say yes, confirm or use Confirm on the HUD. For ordinary volume and brightness use "
        "computer_settings. For unsupported changes offer the matching Settings page."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["find_software", "install_software", "open_settings",
                         "list_power_plans", "set_power_plan"],
            },
            "target": {
                "type": "STRING",
                "description": (
                    "App name for find_software, exact catalog ID for install_software, "
                    "or installed power plan name for set_power_plan. Settings pages: "
                    "apps, bluetooth, default apps, display, network, notifications, "
                    "power, privacy, sound, storage, windows update."
                ),
            },
            "source": {
                "type": "STRING",
                "enum": ["winget", "msstore"],
                "description": "Software catalog. Defaults to winget. Use msstore for Microsoft Store apps.",
            },
        },
        "required": ["action"],
    },
}


def _find_software(winget: str, query: str, source: str) -> str:
    if not query or query.startswith("-") or len(query) > 128 or not query.isprintable():
        return "Tell me the name of the app you want to find."

    result = subprocess.run(
        [winget, "search", "--query", query, "--source", source, "--count", "8",
         "--disable-interactivity"],
        capture_output=True, encoding="utf-8", errors="replace", timeout=5,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    # WinGet prints progress updates with CR and backspaces before the results table.
    lines = [
        line.strip() for line in (result.stdout + "\n" + result.stderr).splitlines()
        if line.strip() and line.isprintable()
    ]
    output = "\n".join(lines[-12:])
    if result.returncode:
        return f"WinGet search in {source} did not return results. {output}"[:1400]
    return f"Catalog results from {source}:\n{output}"[:2000]


def _install_software(winget: str, package: str, source: str, player) -> str:
    if not _PACKAGE_ID.fullmatch(package):
        return "An installation needs an exact package ID. I can look up the app by name."
    if confirm.pending_title():
        return "Please answer the confirmation already waiting on screen."

    def install() -> str:
        if not _install_lock.acquire(blocking=False):
            return "Another software installation is still running."
        try:
            result = subprocess.run(
                [winget, "install", "--id", package, "--exact", "--source", source,
                 "--interactive", "--no-upgrade"],
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
            if result.returncode:
                code = result.returncode & 0xFFFFFFFF
                return f"WinGet did not complete the installation for {package} (code 0x{code:08X})."
            return f"WinGet reported success for {package}."
        finally:
            _install_lock.release()

    def report(result: str) -> None:
        speak = getattr(player, "request_say", None)
        if callable(speak):
            speak("Tell the user this WinGet result in one short sentence: " + result)

    return confirm.request(
        key="windows_management.install_software",
        title=f"Install {package}?",
        detail=f"Install this exact package from the {source} catalog. "
               "Windows or the installer may ask you for permission.",
        run=install,
        report=report,
        allow_voice=True,
    )


def _powercfg(*args: str) -> str:
    executable = os.path.join(os.environ["SystemRoot"], "System32", "powercfg.exe")
    result = subprocess.run(
        [executable, *args], capture_output=True, text=True, errors="replace",
        timeout=2, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip()
                           or f"Powercfg returned {result.returncode}.")
    return result.stdout


def _active_plan() -> str:
    match = _POWER_SCHEME.search(_powercfg("/getactivescheme"))
    if match is None:
        raise RuntimeError("Windows did not report an active power plan.")
    return match.group(1).lower()


def _set_power_plan(target: str, plans: list[tuple[str, str]]) -> str:
    matches = [(guid.lower(), name) for guid, name in plans
               if target.casefold() in {guid.lower(), name.casefold()}]
    if len(matches) != 1:
        options = ", ".join(f"{name} ({guid})" for guid, name in plans)
        return f"Specify one installed power plan. Available plans: {options}."

    guid, name = matches[0]
    with _power_lock:
        previous = _active_plan()
        if previous == guid:
            return f"The {name} power plan is already active."

        def restore() -> str:
            with _power_lock:
                if _active_plan() != guid:
                    raise RuntimeError("the active plan changed since Jarvis set it")
                _powercfg("/setactive", previous)
                if _active_plan() != previous:
                    raise RuntimeError("Windows did not confirm the previous plan")
                return "Restored the previous Windows power plan."

        _powercfg("/setactive", guid)
        push_undo(f"switched Windows power plan to {name}", restore)
        if _active_plan() != guid:
            return f"Windows did not confirm the switch to the {name} power plan."
    return f"The {name} Windows power plan is now active."


def run(parameters: dict, player=None, session_memory=None) -> str:
    if sys.platform != "win32":
        return "This tool requires Windows."

    try:
        action = parameters.get("action")
        target = (parameters.get("target") or "").strip()
        if action in ("find_software", "install_software"):
            source = parameters.get("source", "winget")
            if source not in _SOURCES:
                return "Choose the WinGet or Microsoft Store catalog."
            winget = shutil.which("winget.exe")
            if not winget:
                return "Windows Package Manager is unavailable. Check App Installer in the Microsoft Store."
            if action == "find_software":
                return _find_software(winget, target, source)
            return _install_software(winget, target, source, player)

        if action == "open_settings":
            uri = _SETTINGS_PAGES.get(target.lower())
            if uri is None:
                return "Choose a Windows Settings page: " + ", ".join(_SETTINGS_PAGES) + "."
            os.startfile("ms-settings:" + uri)
            return f"I asked Windows to open the {target} settings page."

        if action in ("list_power_plans", "set_power_plan"):
            plans = _POWER_SCHEME.findall(_powercfg("/list"))
            if not plans:
                return "Windows did not report any available power plans."
            if action == "set_power_plan":
                return _set_power_plan(target, plans)

            active = _active_plan()
            return "Windows power plans: " + ", ".join(
                name + (" (active)" if guid.lower() == active else "")
                for guid, name in plans
            ) + "."
        return "Choose a software, Settings, or power plan action."
    except subprocess.TimeoutExpired:
        return "Windows did not respond in time. Try the request again."
    except Exception as error:
        return f"The Windows request failed: {error}"
