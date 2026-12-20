"""Mark LV / Jarvis desktop operator plugin for Windows.

Copy this single file to Mark-LV-main/plugins/desktop_operator.py and restart
Mark LV. It follows the project's PLUGIN + run(parameters, player, session_memory)
contract and uses no changes to main.py.

Features: launch approved apps, open files/folders/URLs, list/search files, create
folders, type text, press a key, use approved hotkeys, click/move/scroll the mouse,
and minimize or close the active window (close requires explicit confirmation).
Mouse/keyboard automation requires: python -m pip install pyautogui
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

PLUGIN = {
    "name": "desktop_operator",
    "description": (
        "Control the Windows computer for explicit requests to open approved apps, open a file or folder, "
        "open a website, search or list files in the user's own folders, create a folder, type text, "
        "press a key, use a safe keyboard shortcut, click/move/scroll the mouse, or minimize/close the "
        "current window. Use this plugin for computer interaction, not ESP32 lights or Bluetooth/Wi-Fi/volume. "
        "For a named app such as 'close Chrome', use computer_control action='close_app' with app_name. "
        "Never delete files or run arbitrary shell commands. Closing the active window requires confirmation."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "launch_app, open_path, open_url, list_files, search_files, create_folder, type_text, press_key, hotkey, mouse_click, mouse_move, scroll, minimize_window, close_window"},
            "app": {"type": "STRING", "description": "Approved app name: notepad, calculator, explorer, paint, vscode, or task_manager."},
            "path": {"type": "STRING", "description": "File/folder path. File operations are limited to the current user's home folders."},
            "url": {"type": "STRING", "description": "Website URL beginning with http:// or https://."},
            "query": {"type": "STRING", "description": "Filename or partial filename to search for."},
            "text": {"type": "STRING", "description": "Text to type into the currently focused application."},
            "key": {"type": "STRING", "description": "Single key to press, such as enter, esc, tab, space, backspace, up, down, left, right, f5."},
            "keys": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Approved shortcut keys, e.g. [ctrl, s] or [alt, tab]."},
            "x": {"type": "INTEGER", "description": "Screen X coordinate for mouse actions."},
            "y": {"type": "INTEGER", "description": "Screen Y coordinate for mouse actions."},
            "amount": {"type": "INTEGER", "description": "Scroll amount, or number of seconds to wait after launch (bounded)."},
            "confirm_close": {"type": "BOOLEAN", "description": "Must be true to close the active window; use only after the user explicitly asked to close it."}
        },
        "required": ["action"]
    }
}

_ALLOWED_APPS = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "paint": ["mspaint.exe"],
    "task_manager": ["taskmgr.exe"],
}
# VS Code is only launched by its standard executable name; Windows resolves it
# when installed and on PATH. No arbitrary command strings are executed.
_ALLOWED_APPS["vscode"] = ["code"]

_ALLOWED_KEYS = {
    "enter", "esc", "escape", "tab", "space", "backspace", "delete", "up", "down", "left", "right",
    "home", "end", "pageup", "pagedown", "insert", "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
    "ctrl", "control", "alt", "shift", "win", "windows", "capslock", "printscreen"
}
_ALLOWED_HOTKEYS = {
    ("ctrl", "c"), ("ctrl", "v"), ("ctrl", "x"), ("ctrl", "z"), ("ctrl", "y"),
    ("ctrl", "a"), ("ctrl", "s"), ("ctrl", "f"), ("ctrl", "p"), ("ctrl", "w"),
    ("ctrl", "t"), ("ctrl", "n"), ("ctrl", "o"), ("ctrl", "shift", "s"),
    ("alt", "tab"), ("alt", "f4"), ("win", "e"), ("win", "d"), ("win", "r"),
}


def _log(player, message: str) -> None:
    if player:
        try:
            player.write_log(f"JARVIS: {message}")
        except Exception:
            pass


def _home() -> Path:
    return Path.home().resolve()


def _safe_user_path(raw: str, must_exist: bool = False) -> Path:
    if not raw or not str(raw).strip():
        raise ValueError("Please provide a file or folder path.")
    p = Path(os.path.expandvars(os.path.expanduser(str(raw).strip())))
    if not p.is_absolute():
        p = _home() / p
    # Resolve existing ancestors too, to prevent .. and symlink escapes.
    p = p.resolve(strict=must_exist)
    home = _home()
    try:
        p.relative_to(home)
    except ValueError:
        raise ValueError("For safety, file operations are limited to folders inside your Windows user folder.")
    if any(part.lower() in {"appdata", "windows", "program files", "program files (x86)"} for part in p.parts):
        raise ValueError("That protected system/application folder is not available to this plugin.")
    return p


def _pyautogui():
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.12
        return pyautogui
    except ImportError:
        raise RuntimeError("Keyboard and mouse actions need pyautogui. Install it with: python -m pip install pyautogui")


def _launch_app(app: str) -> str:
    app = (app or "").strip().lower().replace(" ", "_")
    if app not in _ALLOWED_APPS:
        return "Sir, that app isn't in my approved launch list yet. Supported apps: Notepad, Calculator, File Explorer, Paint, Task Manager, and VS Code."
    try:
        subprocess.Popen(_ALLOWED_APPS[app], shell=False, close_fds=True)
        return f"Sir, opening {app.replace('_', ' ')}."
    except FileNotFoundError:
        return f"Sir, I couldn't find {app.replace('_', ' ')} on this computer."


def run(parameters: dict, player=None, session_memory=None) -> str:
    """Execute one constrained computer action and return the spoken result."""
    try:
        if platform.system() != "Windows":
            return "Sir, this desktop operator plugin currently supports Windows only."

        action = str(parameters.get("action", "")).strip().lower()
        if action == "launch_app":
            result = _launch_app(str(parameters.get("app", "")))

        elif action == "open_path":
            p = _safe_user_path(str(parameters.get("path", "")), must_exist=True)
            os.startfile(str(p))  # Windows opens with the registered application.
            result = f"Sir, opening {p.name}."

        elif action == "open_url":
            url = str(parameters.get("url", "")).strip()
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return "Sir, please provide a valid website address beginning with http or https."
            webbrowser.open(url, new=2)
            result = "Sir, opening the website in your browser."

        elif action == "list_files":
            folder = _safe_user_path(str(parameters.get("path", "~")), must_exist=True)
            if not folder.is_dir():
                return "Sir, that path is not a folder."
            entries = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:40]
            if not entries:
                result = f"Sir, {folder.name or 'that folder'} is empty."
            else:
                names = [p.name + ("/" if p.is_dir() else "") for p in entries]
                result = f"Files in {folder.name or str(folder)}: " + "; ".join(names)
                if len(list(folder.iterdir())) > 40:
                    result += "; showing the first 40 items."

        elif action == "search_files":
            query = str(parameters.get("query", "")).strip().lower()
            if len(query) < 2:
                return "Sir, please give me at least two characters of the filename to search for."
            root_raw = str(parameters.get("path", "~")).strip() or "~"
            root = _safe_user_path(root_raw, must_exist=True)
            if not root.is_dir():
                return "Sir, the search location is not a folder."
            found = []
            skip_dirs = {"appdata", "node_modules", ".git", "__pycache__", "venv", ".venv"}
            for current, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d.lower() not in skip_dirs and not d.startswith(".")]
                for name in files:
                    if query in name.lower():
                        found.append(str(Path(current) / name))
                        if len(found) >= 25:
                            break
                if len(found) >= 25:
                    break
            result = ("Sir, I found: " + "; ".join(found)) if found else f"Sir, I couldn't find a file matching '{query}' in {root.name or 'that folder'}."
            if len(found) == 25:
                result += "; showing up to 25 matches."

        elif action == "create_folder":
            p = _safe_user_path(str(parameters.get("path", "")), must_exist=False)
            p.mkdir(parents=True, exist_ok=True)
            result = f"Sir, folder created or already exists: {p.name}."

        elif action == "type_text":
            text = str(parameters.get("text", ""))
            if not text:
                return "Sir, tell me what text to type."
            if len(text) > 4000:
                return "Sir, I can type up to 4,000 characters at a time."
            _pyautogui().write(text, interval=0.005)
            result = "Sir, I typed the text into the currently focused window."

        elif action == "press_key":
            key = str(parameters.get("key", "")).strip().lower()
            if key not in _ALLOWED_KEYS:
                return "Sir, that key isn't on my approved list. Try Enter, Tab, Esc, arrows, F1-F12, or a modifier key."
            _pyautogui().press("esc" if key == "escape" else "ctrl" if key == "control" else "win" if key == "windows" else key)
            result = f"Sir, pressed {key}."

        elif action == "hotkey":
            keys = tuple(str(k).strip().lower() for k in parameters.get("keys", []))
            if keys not in _ALLOWED_HOTKEYS:
                return "Sir, that shortcut isn't approved. Supported shortcuts include Ctrl+C/V/X/Z/Y/A/S/F/P/W/T/N/O, Ctrl+Shift+S, Alt+Tab, Alt+F4, Win+E, Win+D, and Win+R."
            _pyautogui().hotkey(*keys)
            result = "Sir, keyboard shortcut executed."

        elif action == "mouse_click":
            x, y = int(parameters.get("x", -1)), int(parameters.get("y", -1))
            pg = _pyautogui()
            width, height = pg.size()
            if not (0 <= x < width and 0 <= y < height):
                return f"Sir, click coordinates must be within your screen (0-{width-1}, 0-{height-1})."
            pg.click(x=x, y=y)
            result = f"Sir, clicked at {x}, {y}."

        elif action == "mouse_move":
            x, y = int(parameters.get("x", -1)), int(parameters.get("y", -1))
            pg = _pyautogui()
            width, height = pg.size()
            if not (0 <= x < width and 0 <= y < height):
                return f"Sir, mouse coordinates must be within your screen (0-{width-1}, 0-{height-1})."
            pg.moveTo(x, y, duration=0.2)
            result = f"Sir, moved the mouse to {x}, {y}."

        elif action == "scroll":
            amount = int(parameters.get("amount", 0))
            if amount == 0 or abs(amount) > 20:
                return "Sir, scroll amount must be between -20 and 20, excluding zero."
            _pyautogui().scroll(amount)
            result = "Sir, scrolled the current window."

        elif action == "minimize_window":
            _pyautogui().hotkey("win", "down")
            result = "Sir, minimized the active window where supported."

        elif action == "close_window":
            if parameters.get("confirm_close") is not True:
                return "Sir, closing the active window may lose unsaved work. Ask the user to confirm, then call again with confirm_close=true."
            _pyautogui().hotkey("alt", "f4")
            result = "Sir, I sent the close-window shortcut. Save prompts may still appear."

        else:
            result = ("Sir, that computer action isn't supported. Available actions: launch_app, open_path, open_url, "
                      "list_files, search_files, create_folder, type_text, press_key, hotkey, mouse_click, mouse_move, "
                      "scroll, minimize_window, close_window.")

        _log(player, result)
        return result

    except FileNotFoundError as exc:
        return f"Sir, I couldn't find that file or application: {exc}"
    except PermissionError:
        return "Sir, Windows denied permission for that action."
    except RuntimeError as exc:
        return f"Sir, {exc}"
    except Exception as exc:
        return f"Sir, desktop operator failed: {exc}"
