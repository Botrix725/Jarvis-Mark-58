"""Native CAD workbench drawn on the HoloDesk camera canvas."""
from __future__ import annotations

import math
import time
import threading
from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPen, QPolygonF
from PyQt6.QtWidgets import QFileDialog

from core.holodesk_mesh import demo_parts, load_parts
from gui.theme import C


def _rotation(x, y, z=0):
    cx, sx = math.cos(x), math.sin(x)
    cy, sy = math.cos(y), math.sin(y)
    cz, sz = math.cos(z), math.sin(z)
    pitch = np.array(((1, 0, 0), (0, cx, -sx), (0, sx, cx)))
    yaw = np.array(((cy, 0, sy), (0, 1, 0), (-sy, 0, cy)))
    roll = np.array(((cz, -sz, 0), (sz, cz, 0), (0, 0, 1)))
    return roll @ pitch @ yaw


class Workbench:
    def __init__(self, desk):
        self.desk = desk
        self.parts = demo_parts()
        self.filename = "Gear train demo"
        self.notice = ""
        self.loading = False
        self.picks = []
        self.controls = {}
        self.panels = {}
        self.panel_positions = {}
        self.panel_order = ["assembly", "bay", "system"]
        self.hands = {}
        self.mouse = None
        self.pair = None
        self.reset()
        self._layout()

    def reset(self):
        self.rotation = _rotation(-.47, -.36, -.12)
        self.explode = 0.0
        self._display_explode = 0.0
        self.selected = None
        self.isolated = None
        self.offsets = {}
        self.part_rotations = {}
        self.cancel_gestures()

    def cancel_gestures(self):
        self.hands.clear()
        self.mouse = self.pair = self._palm_roll = None

    def set_model(self, path, parts, error):
        self.loading = False
        if error:
            self.notice = error
        else:
            self.filename = Path(path).name
            self.parts = parts
            self.notice = ""
            self.reset()
        self.desk.update()

    def load(self):
        if self.loading:
            return
        filename, _ = QFileDialog.getOpenFileName(self.desk, "Load model", "", "Mesh models (*.obj *.stl)")
        if not filename:
            return
        self.loading = True
        self.notice = "Reading model…"

        def read():
            try:
                parts = load_parts(filename)
            except (OSError, ValueError, IndexError, OverflowError) as error:
                self.desk._mesh_ready.emit(filename, None, str(error))
            else:
                self.desk._mesh_ready.emit(filename, parts, "")

        threading.Thread(target=read, name="holodesk-mesh", daemon=True).start()

    def command(self, action):
        if action == "load":
            self.load()
        elif action == "toggle":
            self.explode = 0 if self.explode > .5 else 1
        elif action == "explode":
            self.explode = 1
        elif action == "assemble":
            self.explode = 0
        elif action == "reset_view":
            self.reset()
        elif action == "return_part":
            self.isolated = None
        elif action in ("rotate_left", "rotate_right"):
            self.rotation = _rotation(0, -.35 if action == "rotate_left" else .35) @ self.rotation
        self.desk.update()

    def _panel_rect(self, name, rect):
        position = self.panel_positions.get(name, rect.topLeft())
        width, height = self.desk._scene_width(), self.desk._scene_height()
        rect.moveTo(max(10, min(position.x(), width - rect.width() - 10)),
                    max(78, min(position.y(), height - rect.height() - 66)))
        self.panels[name] = rect
        return rect

    def _layout(self):
        width, height = self.desk._scene_width(), self.desk._scene_height()
        rail = min(252, width * .28)
        self.stage = QRectF(18, 74, width - rail - 52, height - 153)
        self._panel_rect("assembly", QRectF(width - rail - 22, 80, rail, 123))
        self._panel_rect("bay", QRectF(width - rail - 22, 215, rail, min(186, height - 288)))
        self._panel_rect("system", QRectF(width - rail - 22, height - 130, rail, 58))
        self.controls = {
            "load": QRectF(20, height - 61, 116, 27),
            "toggle": QRectF(145, height - 61, 100, 27),
            "reset_view": QRectF(254, height - 61, 106, 27),
        }
        if self.isolated is not None:
            bay = self.panels["bay"]
            self.controls["return_part"] = QRectF(bay.right() - 79, bay.top() + 7, 69, 21)

    def _model(self, painter, rect, indices, *, bay=False):
        if not indices:
            return
        origin = rect.center()
        scale = min(rect.width(), rect.height()) * (.34 if bay else .21)
        batches = []
        for index in indices:
            part = self.parts[index]
            faces = part.faces
            center = (faces.min(axis=(0, 1)) + faces.max(axis=(0, 1))) / 2
            pose = self.part_rotations.get(index)
            if pose is not None:
                faces = (faces - center) @ pose.T + center
            if bay:
                normalized = max(.1, float(np.ptp(faces.reshape(-1, 3), axis=0).max()))
                faces = (faces - center) * (1.7 / normalized)
            else:
                faces = faces + part.offset * self._display_explode + self.offsets.get(index, 0)
            view = faces @ self.rotation.T
            xy = view[..., :2] * (scale, -scale) + (origin.x(), origin.y())
            normals = np.cross(view[:, 1] - view[:, 0], view[:, 2] - view[:, 0])
            length = np.linalg.norm(normals, axis=1)
            light = np.abs(normals[:, 2]) / np.maximum(length, 1e-12)
            depth = view[..., 2].mean(axis=1)
            tint = QColor(C.AMB if index == self.selected or bay else C.PRI)
            if not bay:
                hull = cv2.convexHull(xy.astype(np.float32).reshape(-1, 2)).reshape(-1, 2)
                self.picks.append((float(depth.mean()), index, QPolygonF([QPointF(*point) for point in hull])))
            batches.extend((z, triangle, tint, shade) for z, triangle, shade in zip(depth, xy, light))
        painter.save()
        painter.setClipRect(rect)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setRenderHint(painter.RenderHint.Antialiasing, False)
        for _, triangle, base, light in sorted(batches, key=lambda row: row[0]):
            color = base.darker(round(211 - light * 90))
            color.setAlpha(225)
            painter.setBrush(color)
            painter.drawPolygon(QPolygonF([QPointF(*point) for point in triangle]))
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        if not bay:
            for _, index, hull in self.picks:
                if index == self.selected:
                    painter.setPen(QPen(QColor(C.AMB), 1.1))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawPolygon(hull)
        painter.restore()

    def paint(self, painter):
        self._layout()
        self._display_explode += (self.explode - self._display_explode) * .27
        desk, stage = self.desk, self.stage
        clock = time.strftime("%a %d %b   %H:%M:%S")
        desk._text(painter, QRectF(20, 48, stage.width(), 24), clock.upper(), 10,
                   align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, tint=C.TEXT_MED, mono=True)
        fill = QColor(C.BG)
        fill.setAlpha(125)
        painter.setPen(QPen(QColor(C.PRI_DIM), 1))
        painter.setBrush(fill)
        painter.drawRect(stage)
        center = stage.center()
        painter.save()
        painter.setClipRect(stage.adjusted(1, 1, -1, -1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for i, factor in enumerate((.54, .71, .91)):
            radius = min(stage.width(), stage.height()) * factor / 2
            color = QColor(C.PRI)
            color.setAlpha(60 + i * 15)
            painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine if i == 1 else Qt.PenStyle.SolidLine))
            painter.drawEllipse(center, radius, radius)
        painter.restore()

        self.picks = []
        self._model(painter, stage.adjusted(5, 5, -5, -5),
                    [i for i in range(len(self.parts)) if i != self.isolated])
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        titles = {"assembly": "ASSEMBLY", "bay": "PART BAY", "system": "TRACKING"}
        for key in self.panel_order:
            rect = self.panels[key]
            desk._glass(painter, rect)
            desk._text(painter, QRectF(rect.x() + 12, rect.y() + 5, rect.width() - 24, 24),
                       titles[key], 10, tint=C.WHITE, align=left, bold=True)
            painter.setPen(QPen(QColor(C.BORDER_B), 1))
            painter.drawLine(QPointF(rect.left() + 12, rect.top() + 33),
                             QPointF(rect.right() - 12, rect.top() + 33))
            painter.save()
            painter.setClipRect(rect.adjusted(1, 34, -1, -1))
            self._panel_content(painter, key, rect, left)
            painter.restore()
            if key == "bay" and self.isolated is not None:
                self._button(painter, "return_part", "Return")

        labels = {"load": "Load OBJ / STL", "toggle": "Assemble" if self.explode > .5 else "Explode",
                  "reset_view": "Reset view"}
        for key, label in labels.items():
            self._button(painter, key, label)
        hint = self.notice or "Pinch or drag parts • Spread two pinches to explode • Twist to turn • Shift-drag rotates a part"
        desk._text(painter, QRectF(20, self.desk._scene_height() - 31, self.desk._scene_width() - 40, 23),
                   hint, 9, tint=C.TEXT_MED, align=left)

    def _panel_content(self, painter, key, rect, left):
        desk = self.desk
        if key == "assembly":
            lines = (self.filename, f"{len(self.parts)} parts · {sum(part.total for part in self.parts):,} triangles",
                     f"Explode {round(self.explode * 100)}%" if self.selected is None else self.parts[self.selected].name)
            for i, line in enumerate(lines):
                desk._text(painter, QRectF(rect.x() + 12, rect.y() + 39 + 23 * i,
                                           rect.width() - 24, 22), line, 9,
                           align=left, tint=C.AMB if i == 2 else C.TEXT)
        elif key == "bay":
            bay = rect.adjusted(8, 37, -8, -8)
            if self.isolated is None:
                desk._text(painter, bay, "Drag a part here to isolate it", 9, tint=C.TEXT_MED)
            else:
                self._model(painter, bay.adjusted(0, 0, 0, -20), [self.isolated], bay=True)
                desk._text(painter, bay.adjusted(2, bay.height() - 22, -2, 0),
                           self.parts[self.isolated].name, 9, tint=C.AMB)
        else:
            sides = " + ".join(sorted({item[2] for item in desk._pointers.values()}))
            desk._text(painter, rect.adjusted(12, 33, -12, -4), sides or "No hands in view", 9,
                       tint=C.TEXT, align=left)

    def _button(self, painter, key, label):
        rect = self.controls[key]
        self.desk._glass(painter, rect, key == "toggle" and self.explode > .5)
        self.desk._text(painter, rect.adjusted(4, 0, -4, 0), label, 9, tint=C.TEXT)

    def _pick(self, point):
        for key in reversed(self.panel_order):
            box = self.panels[key]
            if box.contains(point):
                if key == "bay" and self.controls.get("return_part", QRectF()).contains(point):
                    return "control", "return_part"
                return ("panel", key) if point.y() < box.top() + 34 else ("none", None)
        for key, box in self.controls.items():
            if key != "return_part" and box.contains(point):
                return "control", key
        if self.stage.contains(point):
            for _, index, polygon in sorted(self.picks, key=lambda item: item[0], reverse=True):
                if polygon.containsPoint(point, Qt.FillRule.OddEvenFill):
                    return "part", index
            return "rotate", None
        return "none", None

    def press(self, point, shift=False):
        kind, key = self._pick(point)
        if kind == "part":
            self.selected = key
            if shift:
                kind = "part_rotate"
        origin = None
        if kind == "panel":
            self.panel_order.remove(key)
            self.panel_order.append(key)
            origin = self.panels[key].topLeft()
        return kind, key, point, origin, point

    def move(self, grab, point):
        kind, key, first, origin, last = grab
        dx, dy = (point.x() - last.x()), (point.y() - last.y())
        if kind == "part":
            scale = max(1, min(self.stage.width(), self.stage.height()) * .21)
            self.offsets[key] = self.offsets.get(key, 0) + self.rotation.T @ np.array([dx / scale, -dy / scale, 0])
        elif kind == "part_rotate":
            turn = self.rotation.T @ _rotation(dy * .012, dx * .012) @ self.rotation
            self.part_rotations[key] = turn @ self.part_rotations.get(key, np.eye(3))
        elif kind == "rotate":
            self.rotation = _rotation(dy * .012, dx * .012) @ self.rotation
        elif kind == "panel":
            self.panel_positions[key] = origin + point - first
        return kind, key, first, origin, point

    def release(self, grab, point):
        kind, key, *_ = grab
        if kind == "part" and self.panels["bay"].contains(point):
            self.isolated = key
            self.offsets.pop(key, None)
        elif kind == "control" and self.controls.get(key, QRectF()).contains(point):
            self.command(key)

    def gestures(self, events, pointers, hands=None):
        active = [key for key, event in events.items() if event.pinched and key in pointers]
        if hands is not None and not active and len(hands) == 1:
            self._turn_cupped_hand(next(iter(hands.values())).points)
        else:
            self._palm_roll = None
        if len(active) == 2 and all(self.stage.contains(pointers[key][0]) for key in active):
            delta = pointers[active[1]][0] - pointers[active[0]][0]
            distance, angle = math.hypot(delta.x(), delta.y()), math.atan2(delta.y(), delta.x())
            if self.pair is not None:
                last_distance, last_angle = self.pair
                self.explode = max(0., min(1., self.explode + (distance - last_distance) / (self.stage.width() * .45)))
                self.rotation = _rotation(0, 0, last_angle - angle) @ self.rotation
            self.pair = distance, angle
            self.hands.clear()
            return
        self.pair = None
        for key, event in events.items():
            if event.cancelled:
                self.hands.pop(key, None)
            if key not in pointers:
                continue
            point = pointers[key][0]
            if event.pressed:
                grab = self.press(point)
                if grab[0] != "none":
                    self.hands[key] = grab
            elif key in self.hands:
                if event.released:
                    self.release(self.hands.pop(key), point)
                elif event.pinched:
                    self.hands[key] = self.move(self.hands[key], point)


    def _turn_cupped_hand(self, points):
        if self.selected is None:
            self._palm_roll = None
            return
        # Bent middle, ring and little fingers distinguish a cupped palm from
        # an open hand moving around the workspace.
        wrist = points[0]
        bent = sum(math.dist(points[tip], wrist) < math.dist(points[tip - 2], wrist) * 1.12
                   for tip in (12, 16, 20))
        if bent < 3:
            self._palm_roll = None
            return
        angle = math.atan2(points[17][1] - points[5][1], points[17][0] - points[5][0])
        if self._palm_roll is not None:
            delta = (self._palm_roll - angle + math.pi) % (2 * math.pi) - math.pi
            if abs(delta) < .45:
                turn = self.rotation.T @ _rotation(0, 0, delta) @ self.rotation
                self.part_rotations[self.selected] = turn @ self.part_rotations.get(self.selected, np.eye(3))
        self._palm_roll = angle
