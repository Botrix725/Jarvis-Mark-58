"""Local camera and pinch detection for the HoloDesk HUD."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from math import dist


@dataclass(frozen=True)
class PinchUpdate:
    position: tuple[float, float] | None = None
    pinched: bool = False
    pressed: bool = False
    released: bool = False
    cancelled: bool = False
    reveal: bool = False
    progress: float = 0.0


class Pinch:
    HOLD_SECONDS = 0.8

    def __init__(self):
        self.since = None
        self.last_seen = None
        self.revealed = False

    def update(self, points, width: int, height: int, now: float) -> PinchUpdate:
        if points is None:
            if self.last_seen is not None and now - self.last_seen < 0.13:
                return PinchUpdate(pinched=self.since is not None)
            cancelled = self.since is not None
            self.since = None
            return PinchUpdate(cancelled=cancelled)

        self.last_seen = now
        thumb, index = points[4], points[8]
        palm = max(1, dist(points[0], points[9]), dist(points[5], points[17]))
        ratio = dist(thumb, index) / palm
        pressed = self.since is None and ratio <= 0.33
        released = self.since is not None and ratio >= 0.50
        if pressed:
            self.since = now
        if released:
            self.since = None
        pinched = self.since is not None
        progress = min(1.0, max(0.0, (now - self.since) / self.HOLD_SECONDS)) if pinched else 0.0
        reveal = not self.revealed and progress >= 1.0
        self.revealed = self.revealed or reveal
        return PinchUpdate((float(index[0]) / width, float(index[1]) / height),
                           pinched, pressed, released, False, reveal, progress)


@dataclass(frozen=True)
class CameraFrame:
    rgb: object
    hands: tuple
    at: float


class CameraFeed:
    """One latest frame, shared with Qt. Nothing is written to disk or sent."""

    def __init__(self):
        self.latest: CameraFrame | None = None
        self.status = "Starting camera…"
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._capture, name="holodesk-camera", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _capture(self):
        cap = None
        try:
            import cv2
            from core import cameras
            from core.hands import HandTracker

            tracker = HandTracker()
            if self._stop.is_set():
                return
            devices = cameras.list_cameras()
            preferred = cameras.chosen(devices)
            order = [preferred] if preferred is not None else []
            order.extend(item["index"] for item in devices if item["index"] != preferred)
            self.status = "Opening webcam..."
            for index in order or [0]:
                if self._stop.is_set():
                    return
                # Try the same backend as the camera picker. On Windows the
                # Media Foundation fallback opens at the camera's native size.
                cap = cameras.open_index(index)
                if cap is None and not self._stop.is_set():
                    cap = cameras.open_fast(index)
                if cap is not None:
                    break
            if cap is None:
                self.status = "Webcam unavailable. Close other camera apps and reopen HoloDesk."
                return

            misses = 0
            while not self._stop.is_set():
                ok, frame = cap.read()
                if self._stop.is_set():
                    break
                if not ok or frame is None:
                    misses += 1
                    self.latest = None
                    self.status = "Waiting for camera frames..."
                    if misses >= 12:
                        self.status = "The webcam stopped sending frames. Reopen HoloDesk to retry."
                        break
                    self._stop.wait(0.1)
                    continue

                misses = 0
                height, width = frame.shape[:2]
                if width > 848:
                    frame = cv2.resize(frame, (848, round(height * 848 / width)))
                frame = cv2.flip(frame, 1)
                hands = tracker.estimate(frame)
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                self.latest = CameraFrame(rgb, hands, time.monotonic())
                self.status = " + ".join(hand.side for hand in hands) if hands else "Looking for your hands"
                self._stop.wait(0.005)
        except Exception as exc:
            self.status = f"Camera or hand tracking stopped: {str(exc)[:110]}"
            self.latest = None
        finally:
            if cap is not None:
                cap.release()
