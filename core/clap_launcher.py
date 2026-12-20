"""Launch this copy of Jarvis after two claps while it is closed (Windows)."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import subprocess
import sys
import time
from array import array
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from math import sqrt
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_MAIN = _ROOT / "Jarvis.py"
_ENTRY_NAMES = {"jarvis.py", "main.py"}
_LISTENER = Path(__file__).resolve()
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "JARVIS_CLAP_LAUNCHER"
_MUTEX = r"Local\JARVIS_CLAP_LAUNCHER"
_LOG = logging.getLogger("jarvis.clap_launcher")


class DoubleClap:
    """Recognize two brief, sharp transients separated by 0.16–0.8 seconds."""

    def __init__(self, rate: int):
        self.noise = 60.0
        self.previous = 0.0
        self.first = None
        self.onset = None
        self.quiet = 0
        self.threshold = 0.22 if rate >= 32000 else 0.36

    def feed(self, pcm: bytes, now: float) -> bool:
        samples = array("h")
        samples.frombytes(pcm)
        if len(samples) < 2:
            return False

        energy = sum(sample * sample for sample in samples)
        rms = sqrt(energy / len(samples))
        quiet_level = max(170, self.noise * 2.5)
        if self.first is not None and now - self.first > 0.92:
            self.first = None

        if self.onset is None:
            if (rms >= max(280, self.noise * 4.2, self.previous * 1.7)
                    and max(map(abs, samples)) >= rms * 1.65):
                difference = sum((a - b) ** 2 for a, b in zip(samples, samples[1:]))
                if difference >= energy * self.threshold:
                    self.onset = now
                    self.quiet = 0

            if self.onset is None:
                self.noise += 0.025 * (min(rms, self.noise * 2.5) - self.noise)
                self.noise = max(35, self.noise)
        else:
            self.quiet = self.quiet + 1 if rms <= quiet_level else 0
            if self.quiet >= 2:
                onset, self.onset = self.onset, None
                if now - onset <= 0.12:
                    if self.first is not None and 0.16 <= onset - self.first <= 0.8:
                        self.first = None
                        self.previous = rms
                        return True
                    if self.first is None or onset - self.first >= 0.16:
                        self.first = onset
                else:
                    self.first = None

        self.previous = rms
        return False


def _python_windowless() -> str:
    interpreter = Path(sys.executable)
    pythonw = interpreter.with_name("pythonw.exe")
    return str(pythonw if pythonw.is_file() else interpreter)


def _startup_command() -> str:
    return subprocess.list2cmdline([_python_windowless(), str(_LISTENER), "--listen"])


def _is_this_listener(value) -> bool:
    suffix = " " + subprocess.list2cmdline([str(_LISTENER), "--listen"])
    return isinstance(value, str) and value.casefold().endswith(suffix.casefold())


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False

    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _RUN_NAME)
    except OSError:
        return False
    return _is_this_listener(value)


def set_enabled(enabled: bool) -> None:
    """Register and start the listener for this Windows user, or stop it."""
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        try:
            previous, value_type = winreg.QueryValueEx(key, _RUN_NAME)
        except FileNotFoundError:
            previous, value_type = None, winreg.REG_SZ

        if not enabled:
            if _is_this_listener(previous):
                winreg.DeleteValue(key, _RUN_NAME)
            return

        winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, _startup_command())
        try:
            subprocess.Popen([_python_windowless(), str(_LISTENER), "--listen"],
                             cwd=_ROOT, creationflags=subprocess.DETACHED_PROCESS)
        except OSError:
            if previous is None:
                winreg.DeleteValue(key, _RUN_NAME)
            else:
                winreg.SetValueEx(key, _RUN_NAME, 0, value_type, previous)
            raise


def _kernel32():
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    dll.CreateMutexW.restype = wintypes.HANDLE
    dll.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    dll.OpenMutexW.restype = wintypes.HANDLE
    dll.CloseHandle.argtypes = (wintypes.HANDLE,)
    return dll


def is_running() -> bool:
    dll = _kernel32()
    handle = dll.OpenMutexW(0x00100000, False, _MUTEX)
    if not handle:
        return False
    dll.CloseHandle(handle)
    return True


def _jarvis_running() -> bool:
    import psutil

    expected = {os.path.normcase(_ROOT / name) for name in _ENTRY_NAMES}
    for proc in psutil.process_iter(["name"]):
        if not (proc.info["name"] or "").lower().startswith("python"):
            continue
        try:
            argv = proc.cmdline()[1:]
            for arg in argv:
                if Path(arg).name.lower() not in _ENTRY_NAMES:
                    continue
                path = Path(arg)
                if not path.is_absolute():
                    path = Path(proc.cwd()) / path
                if os.path.normcase(path.resolve()) in expected:
                    return True
        except (OSError, psutil.Error):
            continue
    return False


def _launch_jarvis() -> subprocess.Popen:
    with (_ROOT / "memory" / "clap_jarvis_startup.log").open("wb") as output:
        return subprocess.Popen([_python_windowless(), "-u", str(_MAIN)],
                                cwd=_ROOT, stdout=output, stderr=subprocess.STDOUT,
                                creationflags=subprocess.DETACHED_PROCESS)


def _listen_until_clap_or_open() -> bool:
    import sounddevice

    mic = sounddevice.query_devices(kind="input")
    rate = int(mic["default_samplerate"])
    frames = max(1, rate // 100)
    detector = DoubleClap(rate)
    with sounddevice.RawInputStream(samplerate=rate, blocksize=frames, channels=1, dtype="int16") as stream:
        _LOG.info("Listening for two claps while Jarvis is closed")
        next_check = time.monotonic()
        sample_time = 0.0
        while True:
            pcm, overflow = stream.read(frames)
            now = time.monotonic()
            # Windows can deliver several captured blocks at once. Measure clap
            # spacing on the audio clock, so batching does not shorten the gap.
            sample_time += frames / rate
            if now >= next_check:
                if not is_enabled() or _jarvis_running():
                    return False
                next_check = now + 0.8
            if overflow:
                detector = DoubleClap(rate)
            elif detector.feed(bytes(pcm), sample_time):
                return True


def _run_listener() -> None:
    dll = _kernel32()
    mutex = dll.CreateMutexW(None, False, _MUTEX)
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    already_running = ctypes.get_last_error() == 183
    try:
        if already_running:
            return

        handler = RotatingFileHandler(_ROOT / "memory" / "clap_launcher.log",
                                      maxBytes=128_000, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        _LOG.addHandler(handler)
        _LOG.setLevel(logging.INFO)

        try:
            import sounddevice
        except ImportError:
            _LOG.exception("The sounddevice package is required for clap launch")
            return

        child = None
        while is_enabled():
            if (child is not None and child.poll() is None) or _jarvis_running():
                time.sleep(0.8)
                continue
            try:
                heard = _listen_until_clap_or_open()
                if heard and is_enabled() and not _jarvis_running():
                    child = _launch_jarvis()
                    _LOG.info("Double clap detected, started Jarvis (PID %s)", child.pid)
                    time.sleep(1)
            except (OSError, RuntimeError, ValueError, sounddevice.PortAudioError) as exc:
                _LOG.warning("Could not listen or launch Jarvis: %s", exc)
                time.sleep(4)
        _LOG.info("Clap launch disabled")
    finally:
        dll.CloseHandle(mutex)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for action in ("enable", "disable", "status", "listen"):
        group.add_argument(f"--{action}", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Clap launch is available on Windows.")

    if args.listen:
        _run_listener()
    elif args.status:
        print(f"Clap launch {'enabled' if is_enabled() else 'disabled'}; "
              f"listener {'running' if is_running() else 'stopped'}.")
    else:
        set_enabled(args.enable)
        print(f"Clap launch {'enabled' if args.enable else 'disabled'}.")


if __name__ == "__main__":
    main()
