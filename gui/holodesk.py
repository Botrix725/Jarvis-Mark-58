"""Jarvis's camera-backed, gesture-controlled HoloDesk window."""

from __future__ import annotations

import math
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlsplit

from PyQt6.QtCore import QDateTime, QPointF, QRectF, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from core.holodesk import CameraFeed, Pinch
from gui.holo_workbench import Workbench
from gui.style import hud_font, mono_font
from gui.theme import C


_PAGES = (("clock", "Clock"), ("reminders", "Reminders"), ("news", "News"),
          ("timers", "Timers"), ("stopwatch", "Stopwatch"))
_CARD_LABELS = {"tracker": "Hands", "summary": "Brief", "model": "Model", "preview": "Camera"}
_MENU_ITEMS = (*_PAGES, *_CARD_LABELS.items())
_CENTER = Qt.AlignmentFlag.AlignCenter
_MIDDLE_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_MIDDLE_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def _shade(color: str, opacity: int) -> QColor:
    result = QColor(color)
    result.setAlpha(opacity)
    return result


def _elapsed(seconds: float) -> str:
    whole = max(0, int(seconds))
    return f"{whole // 60:02d}:{whole % 60:02d}"


def _headlines():
    from actions.web_search import news_results

    results = []
    seen = set()
    for article in news_results("top world news today", max_results=10):
        title = str(article.get("title") or "").strip()
        address = str(article.get("url") or "").strip()
        parsed = urlsplit(address)
        if not title or not parsed.hostname or parsed.scheme not in ("https", "http") or address in seen:
            continue
        seen.add(address)
        source = str(article.get("source") or parsed.hostname)
        results.append((title, source, address))
    return results[:3]


@dataclass(frozen=True)
class Target:
    id: str
    label: str
    rect: QRectF
    enabled: bool = True
    caption: str = ""


@dataclass
class HandMenu:
    origin: QPointF
    center: QPointF
    opened: float
    side: str


@dataclass
class Grab:
    mode: str
    anchor: QPointF
    target: str = ""
    start: QPointF | None = None
    history: deque | None = None


class HoloDesk(QWidget):
    _news_ready = pyqtSignal(object)
    _focus_ready = pyqtSignal(str)
    _mesh_ready = pyqtSignal(str, object, str)

    def __init__(self, parent, run_tool, log):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMouseTracking(True)
        self._run_tool = run_tool
        self._log = log
        self._feed = None
        self._frame = None
        self._pinches = {}
        self._pointers = {}
        self._ripples = deque(maxlen=10)
        self._revealed_at = 0.0
        self._visible_hud = False
        self._page = "clock"
        self._zoom = 1.0
        self._mouse = None
        self._grabs = {}
        self._menus = {}
        self._surface_positions = {}
        self._surface_order = ["dial", *_CARD_LABELS]
        self._flings = {}
        self._zoom_anchor = None
        self._wait_for_open = False
        self._mouse_drag = None
        self._mode = "workbench"
        self._tab_grabs = {}
        self._workbench = Workbench(self)
        self._mesh_ready.connect(self._workbench.set_model)
        self._reminders = []
        self._reminders_at = -math.inf
        self._minutes = 5
        self._focus_minutes = 25
        self._timer_mode = "countdown"
        self._deadline = None
        self._timer_notice = ""
        self._focus_notice = ""
        self._focus_busy = False
        self._stopwatch_start = None
        self._stopwatch_value = 0.0
        self._articles = []
        self._fetching = False
        self._news_at = 0.0
        self._news_notice = "Pinch Refresh to load headlines."
        self._news_ready.connect(self._receive_news)
        self._focus_ready.connect(self._receive_focus)

        self._refresh = QTimer(self)
        self._refresh.setInterval(33)
        self._refresh.timeout.connect(self._tick)
        self._countdown = QTimer(self)
        self._countdown.setSingleShot(True)
        self._countdown.timeout.connect(self._timer_finished)
        QApplication.instance().aboutToQuit.connect(self._stop_camera)

    def showEvent(self, event):
        super().showEvent(event)
        self._feed = CameraFeed()
        self._frame = None
        self._pinches.clear()
        self._pointers.clear()
        self._ripples.clear()
        self._visible_hud = False
        self._page = "clock"
        self._mouse = None
        self._grabs.clear()
        self._menus.clear()
        self._mouse_drag = None
        self._flings.clear()
        self._zoom_anchor = None
        self._wait_for_open = False
        self._tab_grabs.clear()
        self._workbench.cancel_gestures()
        self._feed.start()
        self._refresh.start()

    def hideEvent(self, event):
        self._stop_camera()
        super().hideEvent(event)

    def _stop_camera(self):
        self._refresh.stop()
        if self._feed is not None:
            self._feed.stop()
            self._feed = None
        self._frame = None

    def command(self, action):
        if action in ("workbench", "dashboard"):
            self._mode = action
            self._tab_grabs.clear()
            self._grabs.clear()
            self._menus.clear()
            self._mouse_drag = None
            self._zoom_anchor = None
            self._workbench.cancel_gestures()
            if action == "dashboard" and not self._visible_hud:
                self._expose()
        elif action != "open":
            if self._mode != "workbench":
                self.command("workbench")
            self._workbench.command(action)
        self.update()

    def _tabs(self):
        return {"workbench": QRectF(157, 10, 102, 26), "dashboard": QRectF(269, 10, 102, 26)}

    def _tab_at(self, point):
        return next((mode for mode, rect in self._tabs().items() if rect.contains(point)), None)

    def _expose(self):
        self._visible_hud = True
        self._revealed_at = time.monotonic()
        self._load_reminders()

    def _load_reminders(self):
        from core.routines import desktop

        engine = desktop.engine()
        now = time.time()
        self._reminders_at = time.monotonic()
        if engine is None:
            self._reminders = []
            return
        pending = []
        for routine in engine.list():
            if (not routine.get("enabled") or routine.get("system")
                    or routine.get("kind") != "say" or routine.get("trigger", {}).get("type") != "time"):
                continue
            due_at = routine.get("next_ts")
            if isinstance(due_at, (int, float)) and due_at > now:
                pending.append((due_at, routine.get("name") or routine.get("text") or "Reminder"))
        self._reminders = sorted(pending)[:3]

    def _view_scale(self):
        return max(0.01, min(1, self.width() / 740, self.height() / 500))

    def _scene_width(self):
        return self.width() / self._view_scale()

    def _scene_height(self):
        return self.height() / self._view_scale()

    def _camera_rect(self):
        area = QRectF(10, 10, self._scene_width() - 20, self._scene_height() - 20)
        ratio = 16 / 9
        if self._frame is not None:
            height, width = self._frame.rgb.shape[:2]
            ratio = width / height
        width = min(area.width(), area.height() * ratio)
        height = width / ratio
        return QRectF(area.center().x() - width / 2, area.center().y() - height / 2, width, height)

    def _position(self, point) -> QPointF:
        rect = self._camera_rect()
        return QPointF(rect.x() + float(point[0]) * rect.width(),
                       rect.y() + float(point[1]) * rect.height())

    def _circle(self):
        center = QPointF(self._scene_width() / 2, self._scene_height() * 0.43)
        available = self._controls_bottom() - 109 - center.y()
        radius = min(self._scene_height() * 0.24, max(90, available - 14) / 1.38) * self._zoom
        center = self._bound_center("dial", self._surface_positions.get("dial", center), radius)
        return center, radius

    def _card_size(self, key):
        width = max(132, min(226, self._scene_width() * 0.20))
        return width, (116 if key in ("tracker", "summary") else min(154, self._scene_height() * 0.23))

    def _card_rect(self, key):
        width, height = self._card_size(key)
        left = key in ("tracker", "model")
        x = width / 2 + 25 if left else self._scene_width() - width / 2 - 25
        y = 72 + height / 2 if key in ("model", "summary") else self._scene_height() * 0.55
        center = self._bound_center(key, self._surface_positions.get(key, QPointF(x, y)))
        return QRectF(center.x() - width / 2, center.y() - height / 2, width, height)

    def _bound_center(self, key, position, radius=None):
        if key == "dial":
            extent_x = extent_y = radius or min(self._scene_width(), self._scene_height()) * 0.17
        else:
            width, height = self._card_size(key)
            extent_x, extent_y = width / 2, height / 2
        low_x, high_x = extent_x + 12, self._scene_width() - extent_x - 12
        low_y, high_y = 55 + extent_y, self._scene_height() - extent_y - 42
        return QPointF(max(low_x, min(high_x, position.x())),
                       max(low_y, min(high_y, position.y())))

    def _surface_at(self, point):
        for key in reversed(self._surface_order):
            if key == "dial":
                center, radius = self._circle()
                if math.hypot(point.x() - center.x(), point.y() - center.y()) <= radius + 20:
                    return key
            elif self._card_rect(key).contains(point):
                return key
        return None

    def _raise_surface(self, key):
        self._surface_order.remove(key)
        self._surface_order.append(key)

    def _surface_center(self, key):
        return self._circle()[0] if key == "dial" else self._card_rect(key).center()

    def _move_surface(self, key, point):
        radius = self._circle()[1] if key == "dial" else None
        position = self._bound_center(key, point, radius)
        self._surface_positions[key] = position
        return position

    def _controls_bottom(self):
        return min(self._scene_height() - 40, self._camera_rect().bottom() - 16)

    def _row(self, items, y):
        width = min(144.0, (self._scene_width() - 100) / len(items))
        gap = 10
        left = (self._scene_width() - width * len(items) - gap * (len(items) - 1)) / 2
        return [Target(item, label, QRectF(left + i * (width + gap), y, width, 41), enabled)
                for i, (item, label, enabled) in enumerate(items)]

    def _navigation(self):
        step = min(91, (self._camera_rect().width() - 28) / len(_PAGES))
        bottom = self._controls_bottom()
        middle = self._scene_width() / 2
        return [Target(key, label, QRectF(middle + (i - 2.5) * step, bottom - 114 + abs(i - 2) * 5, step, 56))
                for i, (key, label) in enumerate(_PAGES)]

    def _pomodoro(self):
        plugin = sys.modules.get("plugins.pomodoro")
        snapshot = getattr(plugin, "snapshot", None)
        return snapshot() if callable(snapshot) else {}

    def _targets(self):
        if not self._visible_hud:
            return []
        bottom = self._controls_bottom()
        targets = self._navigation()
        y = bottom - 43
        if self._page == "timers":
            is_focus = self._timer_mode == "focus"
            if is_focus:
                running = self._pomodoro().get("running", False)
                minutes = self._focus_minutes
                primary = ("focus", "Stop focus" if running else "Start focus", not self._focus_busy)
            else:
                running = self._deadline is not None
                minutes = self._minutes
                primary = ("timer", "Stop timer" if running else "Start timer", True)
            targets.extend(self._row([
                ("minus", "− 1 minute", not running and minutes > 1),
                ("plus", "+ 1 minute", not running and minutes < 180),
                primary,
                ("timer_mode", "Countdown" if is_focus else "Pomodoro", True),
            ], y))
        elif self._page == "stopwatch":
            targets.extend(self._row([
                ("watch", "Pause" if self._stopwatch_start is not None else "Start", True),
                ("reset", "Reset", True),
            ], y))
        elif self._page == "news":
            targets.extend(self._row([("refresh", "Loading…" if self._fetching else "Refresh headlines", not self._fetching)], y))
            center, radius = self._circle()
            width = min(445.0, 2.15 * radius)
            for i, (title, source, _address) in enumerate(self._articles):
                rect = QRectF(center.x() - width / 2, center.y() - 61 + i * 42, width, 37)
                targets.append(Target(f"article:{i}", title, rect, True, source))
        return targets

    def _hit(self, point):
        for target in self._targets():
            if not target.enabled or not target.rect.contains(point):
                continue
            if not target.id.startswith("article:") or self._surface_at(point) == "dial":
                return target.id
        return None

    def _tick(self):
        latest = self._feed.latest if self._feed is not None else None
        now = time.monotonic()
        if latest is not None and now - latest.at > 0.35:
            latest = None
        new_frame = latest is not None and latest is not self._frame
        self._frame = latest
        if new_frame or latest is None:
            self._update_hands(latest, now)
        if self._flings:
            self._advance_flings(now)
        if self._mode == "dashboard" and self._visible_hud and self._page in ("clock", "reminders") and now - self._reminders_at >= 3:
            self._load_reminders()
        self.update()

    def _update_hands(self, frame, now):
        if frame is None:
            hands, width, height = {}, 1, 1
        else:
            hands = {hand.id: hand for hand in frame.hands}
            height, width = frame.rgb.shape[:2]
            now = frame.at
        for key in hands:
            self._pinches.setdefault(key, Pinch())
        events = {}
        for key, detector in list(self._pinches.items()):
            hand = hands.get(key)
            if hand is None and detector.last_seen is not None and now - detector.last_seen > 2:
                del self._pinches[key]
                self._grabs.pop(key, None)
                self._menus.pop(key, None)
                continue
            events[key] = detector.update(hand.points if hand is not None else None, width, height, now)
        self._pointers = {key: (self._position(event.position), event, hands[key].side)
                          for key, event in events.items() if event.position is not None}
        for point, event, side in self._pointers.values():
            if event.pressed or event.released:
                self._ripples.append((point, time.monotonic(), side, event.released))
        remaining = dict(events)
        for key, event in events.items():
            point = self._pointers.get(key)
            if event.cancelled:
                self._tab_grabs.pop(key, None)
            if event.pressed and point is not None and (tab := self._tab_at(point[0])):
                self._tab_grabs[key] = tab
            if key in self._tab_grabs:
                remaining.pop(key, None)
                if event.released:
                    mode = self._tab_grabs.pop(key)
                    if point is not None and self._tab_at(point[0]) == mode:
                        self.command(mode)
                        return
        if self._mode == "workbench":
            self._workbench.gestures(remaining, self._pointers, hands)
        else:
            self._handle_gestures(remaining, now)

    def _handle_gestures(self, events, now):
        active = {key for key, event in events.items() if event.pinched}
        if not self._visible_hud and any(event.reveal for event in events.values()):
            self._expose()
        if self._wait_for_open:
            if not active:
                self._wait_for_open = False
            return

        for key, event in events.items():
            if event.cancelled:
                self._grabs.pop(key, None)
                self._menus.pop(key, None)
            if event.pressed and key in self._pointers:
                point, _, side = self._pointers[key]
                self._begin_grab(key, point, side, now)

        dial_grabs = [key for key in active if key in self._grabs
                      and self._grabs[key].mode == "drag" and self._grabs[key].target == "dial"]
        if self._zoom_anchor is not None or len(dial_grabs) == 2:
            if len(dial_grabs) < 2:
                self._zoom_anchor = None
                for key, grab in list(self._grabs.items()):
                    if grab.target == "dial":
                        del self._grabs[key]
                self._wait_for_open = bool(active)
                return
            if all(key in self._pointers for key in dial_grabs):
                midpoint = sum(self._pointers[key][0].y() for key in dial_grabs) / 2
                if self._zoom_anchor is None:
                    self._zoom_anchor = (midpoint, self._zoom)
                y, scale = self._zoom_anchor
                self._zoom = min(1.38, max(0.7, scale + (y - midpoint) / self._scene_height() * 2.3))
            return

        for key, grab in list(self._grabs.items()):
            event = events.get(key)
            if event is None or key not in self._pointers:
                continue
            point = self._pointers[key][0]
            if event.released:
                if grab.mode == "menu":
                    menu = self._menus.get(key)
                    target = self._menu_hit(menu, point) if menu else None
                    if target:
                        self._select_menu(key, target)
                    elif (point - grab.anchor).manhattanLength() > 30:
                        self._menus.pop(key, None)
                elif grab.mode == "select" and self._hit(point) == grab.target:
                    self._activate(grab.target)
                elif grab.mode == "drag":
                    self._release_surface(grab, now)
                del self._grabs[key]
            elif event.pinched and grab.mode == "drag":
                delta = point - grab.anchor
                if delta.manhattanLength() > 6 or len(grab.history) > 1:
                    placed = self._move_surface(grab.target, grab.start + delta)
                    grab.history.append((now, placed))

    def _begin_grab(self, key, point, side, now):
        menu = self._menus.get(key)
        if menu and (self._menu_hit(menu, point) or self._inside_menu(menu, point)):
            self._grabs[key] = Grab("menu", point)
            return
        self._menus.pop(key, None)
        target = self._hit(point)
        if target is not None:
            self._grabs[key] = Grab("select", point, target)
            return
        if self._visible_hud and (surface := self._surface_at(point)):
            if surface != "dial" and any(g.target == surface for g in self._grabs.values()):
                return
            self._raise_surface(surface)
            self._flings.pop(surface, None)
            start = self._surface_center(surface)
            self._grabs[key] = Grab("drag", point, surface, start, deque([(now, start)], maxlen=12))
            return
        self._open_menu(key, point, side)
        self._grabs[key] = Grab("menu", point)

    def _release_surface(self, grab, now):
        recent = [(at, pos) for at, pos in grab.history if now - at < 0.18]
        if len(recent) < 2:
            return
        start, origin = recent[0]
        end, destination = recent[-1]
        if end - start < 0.035 or now - end > 0.10:
            return
        velocity = (destination - origin) / (end - start)
        speed = math.hypot(velocity.x(), velocity.y())
        if speed > 380:
            self._flings[grab.target] = (destination, velocity * min(1, 1600 / speed), now)

    def _advance_flings(self, now):
        for key, (position, velocity, at) in list(self._flings.items()):
            dt = min(0.05, max(0, now - at))
            proposed = position + velocity * dt
            placed = self._move_surface(key, proposed)
            if abs(placed.x() - proposed.x()) > 0.01:
                velocity.setX(0)
            if abs(placed.y() - proposed.y()) > 0.01:
                velocity.setY(0)
            velocity *= math.exp(-6 * dt)
            if velocity.manhattanLength() < 35:
                del self._flings[key]
            else:
                self._flings[key] = (placed, velocity, now)

    def _open_menu(self, key, point, side):
        radius = self._menu_radius()
        offset = (radius + 24) * (-1 if side == "Left" else 1)
        offsets = (QPointF(offset, 0), QPointF(-offset, 0),
                   QPointF(0, -abs(offset)), QPointF(0, abs(offset)))
        other_centers = [menu.center for hand, menu in self._menus.items() if hand != key]
        candidates = []
        for index, shift in enumerate(offsets):
            wanted = point + shift
            center = QPointF(min(self._scene_width() - radius - 25, max(radius + 25, wanted.x())),
                             min(self._scene_height() - radius - 57, max(radius + 77, wanted.y())))
            clipping = (wanted - center).manhattanLength()
            overlap = sum(max(0, 2 * (radius + 23) - math.hypot(center.x() - other.x(), center.y() - other.y()))
                          for other in other_centers)
            candidates.append((clipping + overlap * 3 + index * 8, index, center))
        _, _, center = min(candidates)
        self._menus[key] = HandMenu(point, center, time.monotonic(), side)

    def _menu_radius(self):
        return min(77, max(59, self._scene_height() * 0.124))

    def _menu_buttons(self, menu):
        radius = self._menu_radius()
        for index, (key, label) in enumerate(_MENU_ITEMS):
            angle = math.tau * index / len(_MENU_ITEMS) - math.pi / 2
            center = menu.center + QPointF(radius * math.cos(angle), radius * math.sin(angle))
            yield key, label, center

    def _inside_menu(self, menu, point):
        delta = point - menu.center
        return math.hypot(delta.x(), delta.y()) <= self._menu_radius() + 25

    def _menu_hit(self, menu, point):
        for key, _, center in self._menu_buttons(menu):
            if math.hypot(point.x() - center.x(), point.y() - center.y()) <= 18:
                return key
        return None

    def _select_menu(self, hand, target):
        self._menus.pop(hand, None)
        if not self._visible_hud:
            self._expose()
        if target in _CARD_LABELS:
            self._raise_surface(target)
        else:
            self._raise_surface("dial")
            self._activate(target)

    def mousePressEvent(self, event):
        point = event.position() / self._view_scale()
        if event.button() == Qt.MouseButton.LeftButton:
            if tab := self._tab_at(point):
                self._tab_grabs["mouse"] = tab
                return
            if self._mode == "workbench":
                self._workbench.mouse = self._workbench.press(
                    point, bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
                return
        if (event.button() == Qt.MouseButton.LeftButton and self._visible_hud
                and not any(self._inside_menu(menu, point) for menu in self._menus.values())
                and self._hit(point) is None and (surface := self._surface_at(point))):
            self._raise_surface(surface)
            self._flings.pop(surface, None)
            self._mouse_drag = (surface, point - self._surface_center(surface))

    def mouseMoveEvent(self, event):
        self._mouse = event.position() / self._view_scale()
        if self._mode == "workbench" and self._workbench.mouse is not None:
            self._workbench.mouse = self._workbench.move(self._workbench.mouse, self._mouse)
        if self._mouse_drag is not None:
            surface, anchor = self._mouse_drag
            self._move_surface(surface, self._mouse - anchor)
        self.update()

    def leaveEvent(self, event):
        self._mouse = None
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position() / self._view_scale()
            if tab := self._tab_grabs.pop("mouse", None):
                if self._tab_at(point) == tab:
                    self.command(tab)
                return
            if self._mode == "workbench":
                if self._workbench.mouse is not None:
                    grab, self._workbench.mouse = self._workbench.mouse, None
                    self._workbench.release(grab, point)
                self.update()
                return
            if self._mouse_drag is not None:
                self._mouse_drag = None
            else:
                for hand, menu in reversed(list(self._menus.items())):
                    if self._inside_menu(menu, event.position() / self._view_scale()):
                        target = self._menu_hit(menu, event.position() / self._view_scale())
                        if target:
                            self._select_menu(hand, target)
                        break
                else:
                    if not self._visible_hud:
                        self._expose()
                    elif (target := self._hit(event.position() / self._view_scale())) is not None:
                        self._activate(target)
            self.update()

    def wheelEvent(self, event):
        if self._mode == "workbench":
            amount = event.angleDelta().y() / 900
            self._workbench.explode = max(0, min(1, self._workbench.explode + amount))
            self.update()
            event.accept()
            return
        if self._visible_hud:
            self._zoom = min(1.38, max(0.7, self._zoom + event.angleDelta().y() / 1500))
            self.update()
            event.accept()

    def _activate(self, target: str):
        if target in dict(_PAGES):
            self._page = target
            if target == "reminders":
                self._load_reminders()
            if target == "news" and (not self._articles or time.monotonic() - self._news_at > 600):
                self._load_news()
        elif target == "timer_mode":
            self._timer_mode = "countdown" if self._timer_mode == "focus" else "focus"
        elif target in ("plus", "minus"):
            change = 1 if target == "plus" else -1
            if self._timer_mode == "focus":
                self._focus_minutes = min(180, max(1, self._focus_minutes + change))
                self._focus_notice = ""
            else:
                self._minutes = min(180, max(1, self._minutes + change))
                self._timer_notice = ""
        elif target == "timer":
            if self._deadline is not None:
                self._countdown.stop()
                self._deadline = None
                self._timer_notice = "Timer stopped"
            else:
                self._deadline = time.monotonic() + self._minutes * 60
                self._countdown.start(self._minutes * 60_000)
                self._timer_notice = ""
        elif target == "focus":
            self._start_or_stop_focus()
        elif target == "watch":
            now = time.monotonic()
            if self._stopwatch_start is None:
                self._stopwatch_start = now
            else:
                self._stopwatch_value += now - self._stopwatch_start
                self._stopwatch_start = None
        elif target == "reset":
            self._stopwatch_start = None
            self._stopwatch_value = 0.0
        elif target == "refresh":
            self._load_news()
        elif target.startswith("article:"):
            entry = self._articles[int(target.split(":")[1])]
            QDesktopServices.openUrl(QUrl(entry[2]))

    def _timer_finished(self):
        self._deadline = None
        self._timer_notice = "Timer completed"
        QApplication.beep()
        self._log("SYS: HoloDesk timer completed.")

    def _start_or_stop_focus(self):
        if self._focus_busy:
            return
        if not callable(self._run_tool):
            self._focus_notice = "The Jarvis session is not ready."
            return
        action = "stop" if self._pomodoro().get("running") else "start"
        self._focus_busy = True
        minutes = self._focus_minutes

        def run():
            try:
                reply = self._run_tool("pomodoro", {"action": action, "work_minutes": minutes, "break_minutes": 5})
            except Exception as exc:
                reply = f"Pomodoro: {exc}"
            self._focus_ready.emit(str(reply))

        threading.Thread(target=run, daemon=True, name="holodesk-pomodoro").start()

    def _receive_focus(self, text):
        self._focus_busy = False
        self._focus_notice = text

    def _load_news(self):
        if self._fetching:
            return
        self._fetching = True
        self._news_notice = "Fetching current headlines…"

        def run():
            try:
                articles = _headlines()
            except Exception:
                articles = []
            self._news_ready.emit(articles)

        threading.Thread(target=run, daemon=True, name="holodesk-news").start()

    def _receive_news(self, articles):
        self._fetching = False
        if articles:
            self._articles = articles
            self._news_at = time.monotonic()
        self._news_notice = "" if articles else "Headlines unavailable. Point and pinch Refresh to retry."

    def _text(self, p, rect, text, size, *, align=_CENTER, tint=None, mono=False, bold=False):
        font = (mono_font if mono else hud_font)(size, QFont.Weight.DemiBold if bold else None)
        p.setFont(font)
        p.setPen(QColor(tint or C.TEXT))
        label = QFontMetrics(font).elidedText(str(text), Qt.TextElideMode.ElideRight, int(rect.width()))
        p.drawText(rect, align, label)

    def _backdrop(self, p):
        viewport = QRectF(0, 0, self._scene_width(), self._scene_height())
        p.fillRect(viewport, QColor(C.BG))
        area = self._camera_rect()
        if self._frame is not None:
            rgb = self._frame.rgb
            height, width = rgb.shape[:2]
            image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888)
            p.setOpacity(0.76)
            p.drawImage(area, image)
            p.setOpacity(1)
        vignette = QLinearGradient(0, 0, 0, self._scene_height())
        vignette.setColorAt(0, _shade(C.BG, 183))
        vignette.setColorAt(0.32, _shade(C.BG, 18))
        vignette.setColorAt(0.63, _shade(C.BG, 28))
        vignette.setColorAt(1, _shade(C.BG, 235))
        p.fillRect(viewport, vignette)
        p.setPen(QPen(_shade(C.PRI, 65), 1))
        for x, dx in ((16, 1), (self._scene_width() - 16, -1)):
            for y, dy in ((64, 1), (self._scene_height() - 40, -1)):
                p.drawLine(QPointF(x, y), QPointF(x + 21 * dx, y))
                p.drawLine(QPointF(x, y), QPointF(x, y + 21 * dy))
        p.fillRect(QRectF(0, 0, self._scene_width(), 52), _shade(C.BG, 222))
        p.setPen(QPen(_shade(C.PRI, 105), 1))
        p.drawLine(QPointF(20, 52), QPointF(self._scene_width() - 20, 52))
        self._text(p, QRectF(21, 4, 131, 38), "HOLODESK", 16, align=_MIDDLE_LEFT, tint=C.WHITE, bold=True)
        for tab, rect in self._tabs().items():
            self._glass(p, rect, tab == self._mode)
            self._text(p, rect, tab.title(), 10, tint=C.WHITE if tab == self._mode else C.TEXT_MED)
        status = self._feed.status if self._feed is not None else "Camera off"
        self._text(p, QRectF(383, 5, self._scene_width() - 407, 38), status, 10,
                   align=_MIDDLE_RIGHT, tint=C.TEXT_MED)

    def _glass(self, p, rect, active=False):
        cut = 11
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        shape = QPainterPath()
        shape.moveTo(x + cut, y)
        shape.lineTo(x + w, y)
        shape.lineTo(x + w, y + h - cut)
        shape.lineTo(x + w - cut, y + h)
        shape.lineTo(x, y + h)
        shape.lineTo(x, y + cut)
        shape.closeSubpath()
        fill = QLinearGradient(rect.topLeft(), rect.bottomRight())
        fill.setColorAt(0, _shade(C.PRI_GHO, 219))
        fill.setColorAt(1, _shade(C.BG, 230))
        p.setPen(QPen(_shade(C.PRI, 218 if active else 106), 1.25))
        p.setBrush(fill)
        p.drawPath(shape)
        p.setPen(QPen(_shade(C.PRI, 210), 2))
        p.drawLine(QPointF(x + cut + 5, y), QPointF(x + cut + 31, y))

    def _draw_card(self, p, key):
        rect = self._card_rect(key)
        active = any(grab.mode == "drag" and grab.target == key for grab in self._grabs.values())
        self._glass(p, rect, active or (self._mouse_drag is not None and self._mouse_drag[0] == key))
        heading = {"tracker": "Hand tracking", "summary": "Next up",
                   "model": "Model preview", "preview": "Live camera"}[key]
        self._text(p, rect.adjusted(11, 5, -11, -rect.height() + 29), heading, 10,
                   align=_MIDDLE_LEFT, tint=C.WHITE, bold=True)
        p.setPen(QPen(_shade(C.PRI, 80), 1))
        p.drawLine(rect.topLeft() + QPointF(10, 31), rect.topRight() + QPointF(-9, 31))
        body = rect.adjusted(11, 37, -11, -10)
        if key == "model":
            self._draw_model(p, body)
        elif key == "preview":
            if self._frame is None:
                self._text(p, body, "Waiting for camera", 9, tint=C.TEXT_MED)
            else:
                rgb = self._frame.rgb
                height, width = rgb.shape[:2]
                image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888)
                size = min(body.width() / width, body.height() / height)
                preview = QRectF(0, 0, width * size, height * size)
                preview.moveCenter(body.center())
                p.drawImage(preview, image)
        elif key == "tracker":
            for i, side in enumerate(("Left", "Right")):
                seen = any(label == side for _, _, label in self._pointers.values())
                line = body.adjusted(0, i * 26, 0, i * 26 - body.height() + 25)
                self._text(p, line, side + (" · Tracked" if seen else " · Outside view"),
                           10, align=_MIDDLE_LEFT, tint=C.TEXT if seen else C.TEXT_DIM)
        else:
            if self._deadline is not None:
                primary, caption = _elapsed(math.ceil(self._deadline - time.monotonic())), "Countdown"
            elif self._reminders:
                due, primary = self._reminders[0]
                caption = QDateTime.fromSecsSinceEpoch(int(due)).toString("ddd · HH:mm")
            else:
                primary, caption = "Nothing upcoming", "Reminders"
            self._text(p, body.adjusted(0, 1, 0, 1 - body.height() + 29),
                       primary, 12, align=_MIDDLE_LEFT, tint=C.WHITE)
            self._text(p, body.adjusted(0, 29, 0, 29 - body.height() + 24),
                       caption, 9, align=_MIDDLE_LEFT, tint=C.TEXT_MED)

    def _draw_model(self, p, rect):
        phase = time.monotonic() * 0.72
        scale = min(rect.width(), rect.height()) * 0.24
        offset = rect.center()
        points = []
        for x, y, z in ((-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
                        (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)):
            u = x * math.cos(phase) + z * math.sin(phase)
            v = z * math.cos(phase) - x * math.sin(phase)
            points.append((offset + QPointF(u * scale, (y * 0.9 - v * 0.42) * scale), v))
        faces = ((0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4),
                 (2, 3, 7, 6), (1, 2, 6, 5), (0, 3, 7, 4))
        p.setPen(QPen(_shade(C.PRI, 175), 1.15))
        for i, face in enumerate(sorted(faces, key=lambda f: sum(points[j][1] for j in f))):
            p.setBrush(_shade(C.PRI if i % 2 else C.PRI_GHO, 52 + i * 15))
            polygon = QPainterPath()
            polygon.moveTo(points[face[0]][0])
            for j in face[1:]:
                polygon.lineTo(points[j][0])
            polygon.closeSubpath()
            p.drawPath(polygon)

    def _draw_menus(self, p):
        paint_order = sorted(self._menus.items(), key=lambda pair: pair[1].opened)
        for hand, menu in paint_order:
            radius = self._menu_radius()
            elapsed = max(0, time.monotonic() - menu.opened)
            reveal = 1 - (1 - min(1, elapsed / 0.19)) ** 3
            tint = C.PRI if menu.side == "Left" else C.AMB
            point = self._pointers.get(hand, (menu.origin,))[0]
            target = self._menu_hit(menu, point)
            p.save()
            p.setOpacity(min(1, reveal * 1.7))
            p.setPen(QPen(_shade(tint, 175), 1.25))
            p.drawLine(menu.origin, menu.center)
            p.translate(menu.center)
            p.scale(0.53 + 0.47 * reveal, 0.53 + 0.47 * reveal)
            p.translate(-menu.center)
            p.setBrush(_shade(C.BG, 241))
            p.drawEllipse(menu.center, radius + 24, radius + 24)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_shade(tint, 98), 1))
            p.drawEllipse(menu.center, radius - 22, radius - 22)
            p.drawEllipse(menu.center, radius + 19, radius + 19)
            self._text(p, QRectF(menu.center.x() - 41, menu.center.y() - 13, 82, 26),
                       dict(_MENU_ITEMS).get(target, menu.side), 9, tint=C.WHITE, bold=True)
            for key, _, center in self._menu_buttons(menu):
                p.setPen(QPen(_shade(tint, 245 if key == target else 160), 1.4))
                p.setBrush(_shade(C.PRI_GHO if key != target else tint, 238 if key != target else 122))
                p.drawEllipse(center, 17, 17)
                self._nav_icon(p, key, center, C.WHITE if key == target else tint)
            p.restore()

    def _ring(self, p, center, radius):
        body = QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
        p.setPen(QPen(_shade(C.PRI, 180), 1.5))
        p.setBrush(_shade(C.BG, 228))
        p.drawEllipse(body)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_shade(C.PRI, 95), 1))
        p.drawEllipse(center, radius * 0.88, radius * 0.88)
        p.drawEllipse(center, radius + 13, radius + 13)
        p.setPen(QPen(QColor(C.PRI), 2.5))
        start = int(time.monotonic() * 25) % 360
        for offset in (0, 120, 240):
            p.drawArc(body.adjusted(-8, -8, 8, 8), (start + offset) * 16, 46 * 16)
        for tick in range(24):
            angle = math.tau * tick / 24
            dx, dy = math.cos(angle), math.sin(angle)
            p.setPen(QPen(_shade(C.PRI, 180 if tick % 3 == 0 else 70), 1))
            p.drawLine(center + QPointF(dx * (radius + 16), dy * (radius + 16)),
                       center + QPointF(dx * (radius + 22), dy * (radius + 22)))

    def _draw_hands(self, p):
        if self._frame is None or not self._frame.hands:
            return
        from core.hands import HAND_EDGES

        height, width = self._frame.rgb.shape[:2]
        for hand in self._frame.hands:
            points = [self._position((xy[0] / width, xy[1] / height)) for xy in hand.points]
            tint = C.PRI if hand.side == "Left" else C.AMB
            p.setPen(QPen(_shade(tint, 180), 1.5))
            p.setBrush(_shade(tint, 195))
            for a, b in HAND_EDGES:
                p.drawLine(points[a], points[b])
            for point in points:
                p.drawEllipse(point, 2.2, 2.2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(points[0], 14, 14)

    def _reticles(self, p):
        now = time.monotonic()
        while self._ripples and now - self._ripples[0][1] >= 0.42:
            self._ripples.popleft()
        p.setBrush(Qt.BrushStyle.NoBrush)
        for point, start, side, released in self._ripples:
            age = min(1, (now - start) / 0.42)
            tint = C.PRI if side == "Left" else C.AMB
            radius = (18 if released else 9) + 41 * age
            p.setPen(QPen(_shade(tint, int(155 * (1 - age))), 1.5))
            p.drawEllipse(point, radius, radius)
        paired = [point for point, event, _ in self._pointers.values() if event.pinched]
        if self._zoom_anchor is not None and len(paired) == 2:
            p.setPen(QPen(_shade(C.PRI, 147), 1.4, Qt.PenStyle.DashLine))
            p.drawLine(*paired)
            middle = (paired[0] + paired[1]) * 0.5
            self._text(p, QRectF(middle.x() - 46, middle.y() - 34, 92, 21),
                       f"{self._zoom:.0%}", 9, tint=C.WHITE, mono=True)
        for point, event, side in self._pointers.values():
            tint = C.PRI if side == "Left" else C.AMB
            sizing = 19 if event.pinched else 11
            glow = QRadialGradient(point, sizing + 12)
            glow.setColorAt(0, _shade(tint, 180 if event.pinched else 90))
            glow.setColorAt(1, _shade(tint, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(point, sizing + 12, sizing + 12)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_shade(tint, 205), 1.2))
            p.drawEllipse(point, sizing, sizing)
            p.setBrush(QColor(C.WHITE if event.pinched else tint))
            p.drawEllipse(point, 2.8, 2.8)
            p.setBrush(Qt.BrushStyle.NoBrush)
            if event.pinched:
                p.setPen(QPen(QColor(tint), 2.25))
                progress = event.progress if not self._visible_hud else 1.0
                p.drawArc(QRectF(point.x() - 24, point.y() - 24, 48, 48),
                          90 * 16, -int(progress * 5760))
            self._text(p, QRectF(point.x() + sizing + 5, point.y() - 10, 25, 20),
                       side[0], 8, tint=tint, bold=True)

    def _readout(self, p, center, radius):
        def line(y, text, size, **opts):
            self._text(p, QRectF(center.x() - radius, center.y() + y, radius * 2, 42),
                       text, size, **opts)

        if not self._visible_hud:
            line(-42, "PINCH TO OPEN", 23, tint=C.WHITE, bold=True)
            line(1, "Touch thumb and index for a moment", 11, tint=C.TEXT_MED)
            return

        if self._page == "clock":
            now = QDateTime.currentDateTime()
            line(-63, "LOCAL TIME", 11, tint=C.TEXT_MED)
            line(-28, now.toString("HH:mm:ss"), 31, mono=True, bold=True, tint=C.WHITE)
            line(23, now.toString("dddd, dd MMMM yyyy"), 13, tint=C.TEXT)
            if self._reminders and self._deadline is not None:
                due, label = self._reminders[0]
                when = QDateTime.fromSecsSinceEpoch(int(due)).toString("ddd HH:mm")
                line(55, f"Next · {when} · {label}", 9, tint=C.TEXT_MED)
        elif self._page == "reminders":
            line(-102, "UPCOMING REMINDERS", 13, tint=C.WHITE, bold=True)
            for index, (due, label) in enumerate(self._reminders):
                when = QDateTime.fromSecsSinceEpoch(int(due)).toString("ddd, dd MMM · HH:mm")
                line(-63 + index * 41, label, 11, tint=C.TEXT)
                line(-44 + index * 41, when, 9, tint=C.TEXT_MED)
            if not self._reminders:
                line(-31, "No upcoming reminders", 11, tint=C.TEXT)
                line(6, "Say ‘Remind me to…’ to add one.", 9, tint=C.TEXT_MED)
        elif self._page == "timers":
            if self._timer_mode == "focus":
                focus = self._pomodoro()
                running = focus.get("running")
                phase = "Break" if focus.get("phase") == "break" else "Focus"
                label = phase if running else "5-minute breaks"
                remaining = math.ceil(focus["remaining"]) if focus.get("phase") else self._focus_minutes * 60
                line(-71, "POMODORO", 11, tint=C.TEXT_MED)
                line(-36, _elapsed(remaining), 29, mono=True, bold=True, tint=C.WHITE)
                line(12, label, 11, tint=C.TEXT_MED)
                if self._focus_notice and not running:
                    line(40, self._focus_notice, 9, tint=C.TEXT_MED)
            else:
                line(-71, "COUNTDOWN", 11, tint=C.TEXT_MED)
                remaining = (math.ceil(self._deadline - time.monotonic()) if self._deadline is not None
                             else self._minutes * 60)
                line(-36, _elapsed(remaining), 29, mono=True, bold=True, tint=C.WHITE)
                line(12, self._timer_notice or ("Countdown active" if self._deadline else "Set a countdown below"),
                     11, tint=C.TEXT_MED)
        elif self._page == "stopwatch":
            elapsed = self._stopwatch_value
            if self._stopwatch_start is not None:
                elapsed += time.monotonic() - self._stopwatch_start
            line(-65, "STOPWATCH", 11, tint=C.TEXT_MED)
            line(-20, f"{_elapsed(elapsed)}.{int(elapsed * 10) % 10}", 30, mono=True, bold=True, tint=C.WHITE)
        elif self._page == "news":
            line(-111, "HEADLINES", 15, tint=C.WHITE, bold=True)
            if not self._articles:
                line(-15, self._news_notice, 11, tint=C.TEXT_MED)
            elif self._news_notice:
                line(67, self._news_notice, 10, tint=C.TEXT_MED)

    def _nav_icon(self, p, key, point, tint):
        p.save()
        p.translate(point)
        p.setPen(QPen(QColor(tint), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)

        def line(x1, y1, x2, y2):
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        if key == "news":
            p.drawRoundedRect(QRectF(-8, -8, 16, 16), 2, 2)
            for y in (-3, 1, 5):
                line(-4, y, 4, y)
        elif key == "model":
            shape = QPainterPath(QPointF(0, -9))
            for x, y in ((8, -4), (8, 5), (0, 9), (-8, 5), (-8, -4), (0, -9)):
                shape.lineTo(x, y)
            p.drawPath(shape)
            line(-8, -4, 0, 1)
            line(8, -4, 0, 1)
            line(0, 1, 0, 9)
        elif key == "preview":
            p.drawRoundedRect(QRectF(-9, -6, 18, 12), 2, 2)
            p.drawEllipse(QPointF(), 3.4, 3.4)
            line(-4, -8, 1, -8)
        elif key == "tracker":
            p.drawEllipse(QPointF(), 7, 7)
            line(-9, 0, -4, 0)
            line(4, 0, 9, 0)
            line(0, -9, 0, -4)
        elif key == "reminders":
            p.drawRoundedRect(QRectF(-8, -7, 16, 15), 2, 2)
            line(-8, -2, 8, -2)
            line(-4, -9, -4, -5)
            line(4, -9, 4, -5)
            line(-4, 3, 3, 3)
        else:
            p.drawEllipse(QPointF(), 7.5, 7.5)
            line(0, 0, 0, -4)
            line(0, 0, 4, 2)
            if key in ("timers", "stopwatch"):
                line(-2, -10, 2, -10)
            if key == "stopwatch":
                line(6, -7, 8, -9)
        p.restore()

    def _draw_targets(self, p, *, articles=False):
        pages = dict(_PAGES)
        selected = {grab.target for grab in self._grabs.values() if grab.mode == 'select'}
        pointed = {self._hit(pointer) for pointer, _, _ in self._pointers.values()}
        hovered = self._hit(self._mouse) if self._mouse is not None else None
        for target in self._targets():
            if target.id.startswith("article:") != articles:
                continue
            active = target.id == self._page or target.id in pointed or target.id == hovered or target.id in selected
            tint = C.WHITE if active else C.TEXT if target.enabled else C.TEXT_DIM
            if target.id in pages:
                center = QPointF(target.rect.center().x(), target.rect.top() + 20)
                p.setPen(QPen(_shade(C.PRI, 230 if active else 114), 1.5))
                p.setBrush(_shade(C.PRI_GHO if active else C.PANEL, 230))
                p.drawEllipse(center, 20, 20)
                if active:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawArc(QRectF(center.x() - 24, center.y() - 24, 48, 48), -142 * 16, 104 * 16)
                self._nav_icon(p, target.id, center, tint)
                self._text(p, target.rect.adjusted(0, 40, 0, 0), target.label, 8, tint=tint, bold=active)
                continue
            self._glass(p, target.rect, active)
            if target.caption:
                self._text(p, target.rect.adjusted(10, 0, -10, -13), target.label, 10,
                           align=_MIDDLE_LEFT, tint=tint, bold=True)
                self._text(p, target.rect.adjusted(10, 18, -10, 0), target.caption, 8,
                           align=_MIDDLE_LEFT, tint=C.TEXT_MED)
            else:
                self._text(p, target.rect.adjusted(4, 0, -4, 0), target.label, 10, tint=tint, bold=active)

    def paintEvent(self, event):
        p = QPainter(self)
        scale = self._view_scale()
        p.scale(scale, scale)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self._backdrop(p)
        if self._mode == "workbench":
            self._workbench.paint(p)
            self._reticles(p)
            return
        self._draw_hands(p)
        center, radius = self._circle()
        if self._visible_hud:
            phase = min(1, max(0, (time.monotonic() - self._revealed_at) / 0.33))
            expansion = 1 - (1 - phase) ** 3
            p.setOpacity(min(1, phase * 1.6))
            for surface in self._surface_order:
                if surface == "dial":
                    self._ring(p, center, radius * (0.49 + expansion * 0.51))
                    if self._page == "news":
                        self._readout(p, center, radius)
                        self._draw_targets(p, articles=True)
                    else:
                        p.save()
                        p.translate(center)
                        p.scale(self._zoom, self._zoom)
                        self._readout(p, QPointF(), radius / self._zoom)
                        p.restore()
                else:
                    self._draw_card(p, surface)
            self._draw_targets(p)
            p.setOpacity(1)
            hint = "Pinch empty space for a menu · Pinch and drag a panel · Pinch the dial with both hands to zoom"
        else:
            if not self._menus:
                self._readout(p, center, radius)
            hint = "Pinch with either hand to open its menu · Slide to a control and release"
        self._draw_menus(p)
        self._reticles(p)
        p.fillRect(QRectF(0, self._scene_height() - 33, self._scene_width(), 33), _shade(C.BG, 224))
        self._text(p, QRectF(12, self._scene_height() - 33, self._scene_width() - 24, 32), hint, 10, tint=C.TEXT_MED)
