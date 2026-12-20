"""Offer background music during a Pomodoro or sustained desktop work."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

from core import confirm

_TRACK = "https://www.youtube.com/watch?v=c5HQfK-6VVU"
_KEY = "focus_music.approve"
_WORK_APPS = {
    "code.exe", "code-insiders.exe", "devenv.exe", "pycharm64.exe", "idea64.exe",
    "winword.exe", "excel.exe", "powerpnt.exe", "onenote.exe",
    "photoshop.exe", "illustrator.exe", "blender.exe", "solidworks.exe",
    "sldworks.exe", "acad.exe", "fusion360.exe",
}
_lock = threading.Lock()
_generation = 0
_playback = ""

PLUGIN = {
    "name": "focus_music",
    "description": (
        "Play music in Jarvis itself, enable audible output, or stop music. "
        "For 'play music', 'play my focus music', or 'play [song]' use play, "
        "with a source for a named song. A direct play command authorizes playback. "
        "'Turn on the volume', 'turn on the sound', or 'unmute the music' uses sound_on. "
        "'Stop the music' uses stop. Use offer for automatic focus prompts that need permission. "
        "Use video_player for requests to watch a video."
    ),
    "parameters": {"type": "OBJECT", "properties": {
        "action": {"type": "STRING", "enum": ["play", "offer", "sound_on", "stop"]},
        "source": {"type": "STRING", "description": "Optional song name, audio file path, or media URL. Defaults to Back in Black instrumental."},
    }},
}


class _LastInput(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]


def _active_work_app() -> str:
    if sys.platform != "win32":
        return ""
    import psutil
    from core.screenview import foreground_pid

    state = _LastInput(ctypes.sizeof(_LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(state)):
        return ""
    age_ms = (ctypes.windll.kernel32.GetTickCount() - state.tick) & 0xFFFFFFFF
    if age_ms > 75_000:
        return ""
    try:
        name = psutil.Process(foreground_pid()).name().casefold()
    except (ValueError, psutil.Error):
        return ""
    return name if name in _WORK_APPS else ""


class FocusDetector:
    """Track only the active app identity and OS idle time."""

    def __init__(self):
        self.key = None
        self.since = 0.0
        self.offered = False
        self.last_offer = -float("inf")

    def ready(self, pomodoro, app: str, now: float) -> bool:
        work = pomodoro.get("phase") == "work" and pomodoro.get("running")
        if work:
            key = ("pomodoro", pomodoro.get("phase_end"))
        elif app:
            key = ("desktop", app)
        else:
            key = None
        if key != self.key:
            self.key, self.since, self.offered = key, now, False
        cooldown = 90 if work else 900
        return bool(key and not self.offered and now - self.last_offer >= cooldown
                    and (work or now - self.since >= 180))

    def mark_offered(self, now: float):
        self.offered = True
        self.last_offer = now


def _say(player, instruction: str):
    speak = getattr(player, "request_say", None)
    if callable(speak):
        speak(instruction)


def _start(player, requested_generation: int, source: str = _TRACK) -> str:
    global _generation, _playback
    with _lock:
        if requested_generation != _generation:
            return ""
        _generation += 1
        token = _generation
        _playback = "loading"

    def update(state: str):
        global _playback
        with _lock:
            if token != _generation:
                return
            _playback = "playing" if state == "playing" else ""
        if state == "playing":
            player.write_log("SYS: Music is playing inside Jarvis. Volume ramps from 25% to 50%.")
        elif state == "error":
            _say(player, "[SYSTEM] Tell the user the requested music could not play inside Jarvis.")

    try:
        from actions.video_player import _YT, _local_path, _looks_like_file, _resolve_youtube, _streams_youtube

        local = _local_path(source)
        if local:
            media_url = Path(local).as_uri()
        elif source.lower().startswith(("https://", "http://")) and not _YT.search(source):
            media_url = source
        elif _looks_like_file(source) or Path(source).suffix.lower() in {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg"}:
            media_url = ""
        elif not _streams_youtube():
            media_url = ""
        else:
            video, audio, _, _ = _resolve_youtube(source)
            media_url = audio or video
    except Exception:
        media_url = ""
    with _lock:
        if token != _generation:
            return ""
        if media_url:
            player.start_focus_audio(media_url, update)
            return ""
        _playback = ""
    return "The requested music source could not be opened inside Jarvis."


def offer(player) -> str:
    if not callable(getattr(player, "start_focus_audio", None)):
        return "Focus music needs the Jarvis desktop app."
    with _lock:
        if _playback:
            return "Focus music is already starting or playing."
        requested_generation = _generation
    def report(result):
        if result and result != "Done.":
            _say(player, f"[SYSTEM] Report this focus music status: {result}")

    return confirm.request(
        key=_KEY, title="Play Back in Black instrumental?",
        detail="Play the instrumental in the background. Its player volume starts at 25% and rises to 50% over 20 seconds.",
        run=lambda: _start(player, requested_generation),
        report=report,
        allow_voice=True, allow_plain_reply=True, replace=False,
    )


def observe(detector, player, *, can_speak: bool):
    if not callable(getattr(player, "start_focus_audio", None)):
        return
    plugin = sys.modules.get("plugins.pomodoro")
    snapshot = getattr(plugin, "snapshot", None)
    pomodoro = snapshot() if callable(snapshot) else {}
    now = time.monotonic()
    app = "" if pomodoro.get("phase") == "work" else _active_work_app()
    if not detector.ready(pomodoro, app, now) or not can_speak or confirm.pending_title():
        return
    result = offer(player)
    if result.startswith("[CONFIRMATION_PENDING]"):
        detector.mark_offered(now)
        _say(player, "[SYSTEM] Ask the user if they want Back in Black instrumental in the "
                     "background. Tell them they can say yes or no. Do not call a tool.")


def run(parameters: dict, player=None, session_memory=None) -> str:
    global _generation, _playback
    try:
        params = parameters or {}
        action = params.get("action", "play")
        if action == "offer":
            return offer(player)
        if action == "sound_on":
            from actions.computer_settings import computer_settings

            return computer_settings({"action": "unmute"}, player=player)
        if action not in ("play", "stop"):
            return "Choose play, stop, or turn on the sound."
        if not callable(getattr(player, "stop_focus_audio", None)):
            return "Music needs the Jarvis desktop app."
        confirm.withdraw(_KEY)
        with _lock:
            _generation += 1
            token = _generation
            _playback = "loading" if action == "play" else ""
            player.stop_focus_audio()
        if action == "stop":
            return "Stopped music in Jarvis."

        source = str(params.get("source") or "").strip() or _TRACK
        if source.casefold() in {"back in black instrumental", "back in black karaoke"}:
            source = _TRACK

        def play():
            result = _start(player, token, source)
            if result:
                _say(player, f"[SYSTEM] Tell the user this playback result: {result}")

        threading.Thread(target=play, name="jarvis-music-open", daemon=True).start()
        return "Starting the music inside Jarvis with sound on."
    except Exception as error:
        return f"Jarvis music control could not finish: {error}"
