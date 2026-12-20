"""Open the Vice City web game in Google Chrome on Windows."""

import shutil
import subprocess
from pathlib import Path

_GAME_URL = "https://quenq.com/apps/vice-city/"

PLUGIN = {
    "name": "play_game",
    "description": (
        "Open the saved Vice City game in Google Chrome. Use for the voice "
        "command \"Hey Jarvis, let's play game\" or \"let's play game\", and when "
        "the user asks to play or open Vice City."
    ),
    "parameters": {"type": "OBJECT", "properties": {}},
}


def _chrome_executable() -> str | None:
    import winreg

    app_path = r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, app_path) as key:
                executable, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        if isinstance(executable, str) and Path(executable).is_file():
            return executable

    return shutil.which("chrome.exe")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        executable = _chrome_executable()
        if not executable:
            return "I couldn't find Google Chrome on this computer."

        subprocess.Popen([executable, _GAME_URL])
    except Exception as error:
        return f"I couldn't launch Vice City in Chrome. {error}"

    return "I sent the Vice City link to Google Chrome."
