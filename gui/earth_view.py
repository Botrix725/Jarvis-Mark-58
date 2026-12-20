"""Earth workspace rendered directly in the Jarvis HUD."""
from __future__ import annotations

import json
import math
import threading
from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from core.geography import km_between
from gui.style import btn_css, hud_font, mono_font
from gui.theme import C


# NASA Earth Observatory Blue Marble Next Generation (July 2004) and
# Natural Earth 1:110m Admin 0 countries (v5.1.2), rasterized for picking.
_ASSETS = Path(__file__).with_name("assets") / "earth"


def _image(name, mode):
    return cv2.imdecode(np.frombuffer((_ASSETS / name).read_bytes(), np.uint8), mode)


def _unit(point):
    lat, lon = np.radians(point)
    return np.array([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)])


def _coordinates(vector):
    x, y, z = vector
    return math.degrees(math.asin(float(np.clip(z, -1, 1)))), math.degrees(math.atan2(y, x))


def _great_circle(start, end):
    a, b = _unit(start), _unit(end)
    dot = float(np.clip(a @ b, -1, 1))
    angle = math.acos(dot)
    tangent = b - dot * a
    size = np.linalg.norm(tangent)
    if size < 1e-10:
        if dot > 0:
            return np.array([a, b])
        tangent = np.eye(3)[np.argmin(np.abs(a))]
        tangent -= (tangent @ a) * a
        size = np.linalg.norm(tangent)
    steps = np.linspace(0, angle, 100)[:, None]
    return np.cos(steps) * a + np.sin(steps) * (tangent / size)


class EarthCanvas(QWidget):
    selected = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.mode = "globe"
        self.latitude, self.longitude = 18.0, 35.0
        self.zoom = 1.0
        self.points = []
        self.route = None
        self.flight_center = None
        self.aircraft = []
        self._press = None
        self._frame_key = None
        self._frame = None
        self._last_position = None
        self._moving = False

        self.country_ids = _image("countries.png", cv2.IMREAD_GRAYSCALE)
        self.country_names = json.loads((_ASSETS / "countries.json").read_text(encoding="utf-8"))
        self.photo = cv2.cvtColor(_image("blue-marble.jpg", cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
        red, green, blue = self.photo.transpose(2, 0, 1)
        open_water = (red < 30) & (green < 45) & (blue < 96) & (blue > green) & (blue > red)
        self.photo[open_water] = self.photo[open_water] + np.array([3, 17, 32], dtype=np.uint8)
        swatches = np.array([
            [13, 36, 57], [24, 126, 137], [31, 101, 134], [30, 112, 122],
            [33, 81, 117], [39, 123, 156], [26, 99, 143], [51, 113, 137],
        ], dtype=np.uint8)
        self.colors = swatches[np.r_[0, 1 + (np.arange(255) * 37 + 3) % 7]]

    def _basis(self):
        lat, lon = np.radians((self.latitude, self.longitude))
        east = np.array([-np.sin(lon), np.cos(lon), 0])
        north = np.array([-np.sin(lat) * np.cos(lon), -np.sin(lat) * np.sin(lon), np.cos(lat)])
        return east, north, _unit((self.latitude, self.longitude))

    def _geometry(self):
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = max(1, min(self.width(), self.height()) / 2 - 13) * self.zoom
        return center, radius

    def _unproject(self, pixel):
        center, radius = self._geometry()
        x, y = (pixel.x() - center.x()) / radius, (center.y() - pixel.y()) / radius
        z_sq = 1 - x * x - y * y
        if z_sq < 0:
            return None
        east, north, front = self._basis()
        return _coordinates(x * east + y * north + math.sqrt(z_sq) * front)

    def place_name(self, point):
        lat, lon = point
        height, width = self.country_ids.shape
        x = round((lon + 180) * (width - 1) / 360)
        y = round((90 - lat) * (height - 1) / 180)
        return self.country_names[self.country_ids[y, x]]

    def focus_on(self, point):
        self.latitude, self.longitude = point
        self.update()

    def reset_selection(self):
        self.points.clear()
        self.route = None
        self.update()
        self.selected.emit(self.points.copy())

    def _render(self, center, radius):
        key = self.width(), self.height(), self.latitude, self.longitude, self.zoom, self.mode
        if key == self._frame_key:
            return self._frame
        # Cap internal raster dimensions so dragging is responsive in a fullscreen HUD.
        scale = min(1.0, 650 / max(1, self.width(), self.height()))
        width, height = max(1, round(self.width() * scale)), max(1, round(self.height() * scale))
        x = ((np.arange(width, dtype=np.float32) + 0.5) / scale - center.x()) / radius
        y = ((np.arange(height, dtype=np.float32) + 0.5) / scale - center.y()) / -radius
        x, y = np.meshgrid(x, y)
        z_sq = 1 - x * x - y * y
        z = np.sqrt(np.maximum(0, z_sq))
        east, north, front = np.asarray(self._basis(), dtype=np.float32)
        unit = x[..., None] * east + y[..., None] * north + z[..., None] * front
        lat = np.arcsin(np.clip(unit[..., 2], -1, 1))
        lon = np.arctan2(unit[..., 1], unit[..., 0])
        u, v = (lon / np.pi + 1) * 0.5, 0.5 - lat / np.pi

        if self.mode == "satellite":
            h, w = self.photo.shape[:2]
            rgb = cv2.remap(self.photo, u * (w - 1), v * (h - 1), cv2.INTER_LINEAR)
        else:
            h, w = self.country_ids.shape
            ids = cv2.remap(self.country_ids, u * (w - 1), v * (h - 1), cv2.INTER_NEAREST)
            rgb = self.colors[ids]
            border = np.zeros_like(ids, dtype=bool)
            border[:, 1:] = ids[:, 1:] != ids[:, :-1]
            border[1:, :] |= ids[1:, :] != ids[:-1, :]
            rgb[border] = [98, 183, 192]
            meridian = np.abs((np.degrees(lon) + 15) % 30 - 15) < 0.22
            parallel = np.abs((np.degrees(lat) + 15) % 30 - 15) < 0.22
            rgb[(ids == 0) & (meridian | parallel) & ~border] = [27, 64, 87]

        light = np.clip(0.54 + z * 0.46 - x * 0.12 + y * 0.12, 0.35, 1.12)
        rgba = np.empty((height, width, 4), np.uint8)
        rgba[..., :3] = np.clip(rgb * light[..., None], 0, 255)
        rgba[..., 3] = np.clip((z_sq * radius * scale / 2 + 0.5) * 255, 0, 255)
        self._frame = QImage(rgba.data, width, height, rgba.strides[0], QImage.Format.Format_RGBA8888).copy()
        self._frame_key = key
        return self._frame

    def paintEvent(self, _event):
        center, radius = self._geometry()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(C.BG))
        painter.drawImage(QRectF(self.rect()), self._render(center, radius))
        painter.setPen(QPen(QColor(C.PRI_DIM), 1.4))
        painter.drawEllipse(center, radius, radius)
        east, north, front = self._basis()

        def horizontal(vector):
            return QPointF(center.x() + radius * (vector @ east),
                           center.y() - radius * (vector @ north))

        if self.route is not None:
            path = QPainterPath()
            active = False
            for vector in self.route:
                if vector @ front < 0:
                    active = False
                    continue
                point = horizontal(vector)
                if active:
                    path.lineTo(point)
                else:
                    path.moveTo(point)
                active = True
            painter.setPen(QPen(QColor("#f9ce79"), 2))
            painter.drawPath(path)

        marks = [(point, str(i), "#f9ce79") for i, point in enumerate(self.points, 1)]
        if self.flight_center is not None:
            marks.append((self.flight_center, "＋", C.PRI))
        marks.extend((row["point"], "", "#7ee8c9") for row in self.aircraft[:20])
        painter.setFont(mono_font(10))
        for point, label, color in marks:
            vector = _unit(point)
            if vector @ front < 0:
                continue
            pixel = horizontal(vector)
            painter.setPen(QPen(QColor(color), 2))
            painter.setBrush(QColor(C.BG))
            marker_radius = 6 if label else 3
            painter.drawEllipse(pixel, marker_radius, marker_radius)
            if label:
                painter.drawText(pixel + QPointF(9, -7), label)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = self._last_position = event.position()
            self._moving = False

    def mouseMoveEvent(self, event):
        if self._press is None:
            return
        position = event.position()
        if not self._moving and (position - self._press).manhattanLength() < 5:
            return
        self._moving = True
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        delta = position - self._last_position
        _, radius = self._geometry()
        speed = 65 / radius
        self.longitude = (self.longitude - delta.x() * speed + 180) % 360 - 180
        self.latitude = max(-90.0, min(90.0, self.latitude + delta.y() * speed))
        self._last_position = position
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        click = not self._moving and (event.position() - self._press).manhattanLength() < 5
        self._press = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if click:
            point = self._unproject(event.position())
            if point is not None:
                if len(self.points) == 2:
                    self.points.clear()
                    self.route = None
                self.points.append(point)
                if len(self.points) == 2:
                    self.route = _great_circle(*self.points)
                self.selected.emit(self.points.copy())
                self.update()

    def wheelEvent(self, event):
        self.zoom = max(1.0, min(6.0, self.zoom * 1.15 ** (event.angleDelta().y() / 120)))
        self.update()
        event.accept()


class EarthView(QWidget):
    def __init__(self, parent, run_tool):
        super().__init__(parent)
        self.run_tool = run_tool
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 10)
        layout.setSpacing(7)

        toolbar = QHBoxLayout()
        self.globe_button = QPushButton("Globe")
        self.satellite_button = QPushButton("Satellite")
        self.globe_button.clicked.connect(lambda: self.set_mode("globe"))
        self.satellite_button.clicked.connect(lambda: self.set_mode("satellite"))
        toolbar.addWidget(self.globe_button)
        toolbar.addWidget(self.satellite_button)
        toolbar.addStretch()
        self.reset_button = QPushButton("Clear points")
        self.reset_button.setStyleSheet(btn_css("off"))
        self.reset_button.setEnabled(False)
        toolbar.addWidget(self.reset_button)
        layout.addLayout(toolbar)

        self.canvas = EarthCanvas(self)
        self.canvas.selected.connect(self._show_distance)
        self.reset_button.clicked.connect(self.canvas.reset_selection)
        layout.addWidget(self.canvas, 1)

        self.distance = self._label(mono_font(11), C.TEXT)
        self._show_distance([])
        layout.addWidget(self.distance)
        flight_row = QHBoxLayout()
        self.flights_button = QPushButton("Flights near center")
        self.flights_button.setStyleSheet(btn_css("off"))
        self.flights_button.setEnabled(callable(run_tool))
        self.flights_button.setToolTip("Look up live aircraft around the center of the globe")
        self.flights_button.clicked.connect(self._flights_near_center)
        flight_row.addWidget(self.flights_button)
        self.credit = self._label(hud_font(8), C.TEXT_DIM)
        self.credit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        flight_row.addWidget(self.credit, 1)
        layout.addLayout(flight_row)
        self.flight_result = self._label(hud_font(10), C.TEXT)
        self.flight_result.hide()
        layout.addWidget(self.flight_result)
        self.set_mode("globe")

    def _label(self, font, color):
        label = QLabel()
        label.setFont(font)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet(f"color:{color};background:transparent;")
        return label

    def set_mode(self, mode):
        self.canvas.mode = mode
        self.globe_button.setStyleSheet(btn_css("on" if mode == "globe" else "off"))
        self.satellite_button.setStyleSheet(btn_css("on" if mode == "satellite" else "off"))
        credit = "NASA Earth Observatory · Blue Marble" if mode == "satellite" else "Natural Earth · country boundaries"
        self.credit.setText(credit)
        self.canvas.update()

    def _show_distance(self, points):
        self.reset_button.setEnabled(bool(points))
        if not points:
            self.distance.setText("Drag to rotate. Scroll to zoom. Click two places to measure.")
            return
        start = self._point_label(points[0])
        if len(points) == 1:
            self.distance.setText(f"{start}   →   Choose a second point")
        else:
            end = self._point_label(points[1])
            self.distance.setText(f"{start}   →   {end}\n{km_between(*points):,.1f} km across Earth's surface")

    def _point_label(self, point):
        return self.canvas.place_name(point) or f"{point[0]:.2f}°, {point[1]:.2f}°"

    def _flights_near_center(self):
        if callable(self.run_tool):
            request = {"action": "aircraft", "latitude": self.canvas.latitude,
                       "longitude": self.canvas.longitude}
            threading.Thread(target=self.run_tool, args=("globe_view", request),
                             daemon=True, name="earth-flight-control").start()

    def set_checking(self):
        self.flights_button.setEnabled(False)
        self.flight_result.setText("Checking the live aircraft feed…")
        self.flight_result.show()

    def set_flights(self, result, recenter):
        self.flights_button.setEnabled(callable(self.run_tool))
        self.flight_result.setText(result["message"] + "\nSource: adsb.lol · coverage varies")
        self.flight_result.show()
        self.canvas.flight_center = result["point"]
        self.canvas.aircraft = result["aircraft"]
        if result["point"] is not None and recenter:
            self.canvas.focus_on(result["point"])
        self.canvas.update()

