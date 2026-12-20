"""Machine Guard's in-window dashboard."""
from collections import deque
import csv
import math

from PyQt6.QtCore import QDateTime, QPointF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                             QPushButton, QScrollArea, QVBoxLayout, QWidget)

from gui.style import hud_font, mono_font


_BG, _CARD, _BORDER = "#0d1421", "#131f30", "#28394d"
_TEXT, _MUTED, _TEAL = "#e9f2ff", "#aec4dc", "#51dfc5"
_SENSORS = (
    ("Temperature", "temperature", "°C", 2, "#ffba76"),
    ("Vibration", "vibration_g", "g RMS", 4, _TEAL),
    ("Motor current", "current_A", "A", 3, "#a0b4ff"),
    ("Output", "output_V", "V", 3, "#dfabff"),
)


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e8 and math.isfinite(value)


def _label(text="", size=11, *, color=_TEXT, mono=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont((mono_font if mono else hud_font)(size))
    label.setStyleSheet(f"color:{color};background:transparent;")
    label.setWordWrap(True)
    return label


def _card():
    frame = QFrame()
    frame.setObjectName("machineGuardCard")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(6)
    return frame, layout


class Trend(QWidget):
    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.samples = deque(maxlen=60)
        self.setMinimumHeight(49)

    def paintEvent(self, _event):
        points = [value for value in self.samples if value is not None]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(_BORDER), 1))
        mid = self.height() // 2
        painter.drawLine(0, mid, self.width(), mid)
        if len(points) < 2:
            return
        low, high = min(points), max(points)
        path = QPainterPath()
        previous = False
        for index, value in enumerate(self.samples):
            if value is None:
                previous = False
                continue
            x = 2 + index * (self.width() - 4) / max(1, len(self.samples) - 1)
            fraction = (value - low) / (high - low) if high > low else 0.5
            point = QPointF(x, 4 + (1 - fraction) * (self.height() - 8))
            if previous:
                path.lineTo(point)
            else:
                path.moveTo(point)
            previous = True
        painter.setPen(QPen(self.color, 2))
        painter.drawPath(path)


class MachineGuardPanel(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("machineGuard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(f"""
            QWidget#machineGuard, QWidget#machineGuardBody, QScrollArea {{background:{_BG};border:0;}}
            QFrame#machineGuardCard {{background:{_CARD};border:1px solid {_BORDER};border-radius:12px;}}
            QPushButton {{padding:6px 12px;background:#22334a;border:1px solid #405671;
                          color:{_TEXT};border-radius:6px;}}
            QPushButton:hover {{border-color:{_TEAL};}}
            QPushButton:disabled {{color:{_MUTED};background:{_CARD};}}
        """)
        self._rows = deque(maxlen=7200)
        self._columns = 0
        self._above_limit = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        body = QWidget()
        body.setObjectName("machineGuardBody")
        self.scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.addWidget(_label("MachineGuard", 21, color=_TEAL), 1)
        self.connection = _label("Connecting…", 10, color=_MUTED)
        header.addWidget(self.connection)
        layout.addLayout(header)

        lead, lead_layout = _card()
        metadata = QHBoxLayout()
        self.status = _label("Waiting for device", 18)
        metadata.addWidget(self.status, 1)
        self.outputs = _label("", 10, color=_MUTED)
        self.outputs.setAlignment(Qt.AlignmentFlag.AlignRight)
        metadata.addWidget(self.outputs)
        lead_layout.addLayout(metadata)
        self.motor = _label("", 10, color=_MUTED)
        self.motor.hide()
        lead_layout.addWidget(self.motor)
        layout.addWidget(lead)

        self.grid = QGridLayout()
        self.grid.setSpacing(10)
        self.cards = []
        for title, key, unit, digits, color in _SENSORS:
            frame, card_layout = _card()
            title_label = _label(title, 11, color=_MUTED)
            reading = _label("—", 23, color=color, mono=True)
            card_layout.addWidget(title_label)
            card_layout.addWidget(reading)
            card_layout.addWidget(_label(unit, 10, color=_MUTED))
            trend = Trend(color)
            card_layout.addWidget(trend)
            self.cards.append((frame, title_label, reading, trend))
        layout.addLayout(self.grid)

        lower, lower_layout = _card()
        lower_layout.addWidget(_label("Alarm limits", 14))
        self.limits = _label("Jarvis alert above 32°C", 11, color=_MUTED)
        lower_layout.addWidget(self.limits)

        buttons = QHBoxLayout()
        reveal = QPushButton("Calibration and event log")
        reveal.setCheckable(True)
        buttons.addWidget(reveal)
        buttons.addStretch()
        self.export = QPushButton("Export CSV")
        self.export.setEnabled(False)
        self.export.clicked.connect(self._export_csv)
        buttons.addWidget(self.export)
        lower_layout.addLayout(buttons)
        self.details = _label("", 10, color=_MUTED)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.hide()
        reveal.toggled.connect(self.details.setVisible)
        lower_layout.addWidget(self.details)
        self.export_message = _label("", 10, color=_MUTED)
        self.export_message.hide()
        lower_layout.addWidget(self.export_message)
        layout.addWidget(lower)
        layout.addStretch()
        self._arrange(4)

    def _arrange(self, columns):
        if columns == self._columns:
            return
        for frame, *_ in self.cards:
            self.grid.removeWidget(frame)
        for index in range(4):
            self.grid.setColumnStretch(index, int(index < columns))
        for index, (frame, *_) in enumerate(self.cards):
            self.grid.addWidget(frame, index // columns, index % columns)
        self._columns = columns

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange(4 if event.size().width() >= 650 else 2)

    def update_readings(self, state, payload):
        if state != "reading":
            message = {"offline": "Dashboard unavailable", "stopped": "Monitoring paused",
                       "connecting": "Connecting…"}.get(state, "Waiting for device")
            self.connection.setText(message)
            self.status.setText(message)
            if self._above_limit:
                self._above_limit = False
                self.status.setStyleSheet(f"color:{_TEXT};background:transparent;")
            self.motor.hide()
            self.outputs.clear()
            self.details.clear()
            self.limits.setText("Jarvis alert above 32°C")
            for _, _, reading, trend in self.cards:
                reading.setText("—")
                trend.samples.append(None)
                trend.update()
            return
        telemetry = payload["telemetry"]
        uptime = telemetry.get("ms")
        connected = f"Connected · {int(uptime / 1000)} s" if _number(uptime) else "Connected"
        self.connection.setText(connected)
        self.status.setText(telemetry["status"] or "Machine status unavailable")
        above_limit = payload["above_limit"]
        if above_limit != self._above_limit:
            self._above_limit = above_limit
            color = "#ffba76" if above_limit else _TEXT
            self.status.setStyleSheet(f"color:{color};background:transparent;")
        motor = telemetry.get("motor")
        self.motor.setVisible(isinstance(motor, str) and bool(motor))
        self.motor.setText(f"Motor · {motor}" if isinstance(motor, str) and motor else "")
        board_alarm = "Board alarm on" if telemetry.get("alarm") else "Board alarm off"
        green = "Green indicator on" if telemetry.get("green") else "Green indicator off"
        self.outputs.setText(f"{board_alarm}\n{green}")

        simulated = telemetry.get("simulated")
        simulated = simulated if isinstance(simulated, list) else []
        values = telemetry["values"]
        sample = []
        for index, ((title, key, _, digits, _), (_, title_label, reading, trend)) in enumerate(zip(_SENSORS, self.cards)):
            value = (values[index] if index < len(values) else None)
            value = value if _number(value) else None
            sample.append(value)
            qualifier = " · SIM" if key in simulated else " · LIVE" if index == 0 else ""
            title_label.setText(title + qualifier)
            reading.setText(f"{value:.{digits}f}" if value is not None else "—")
            trend.samples.append(value)
            trend.update()

        limits = "Jarvis spoken alert above 32°C"
        temperature_limit, vibration_limit = telemetry.get("t"), telemetry.get("v")
        if _number(temperature_limit) and _number(vibration_limit):
            limits += f"\nBoard demo limits · {temperature_limit:g}°C · {vibration_limit:g} g RMS"
        self.limits.setText(limits)
        self.details.setText("\n".join(payload["details"]))
        now = QDateTime.currentDateTime().toString(Qt.DateFormat.ISODate)
        self._rows.append((now, uptime, *sample, telemetry["status"], " ".join(
            name for name in simulated if isinstance(name, str))))
        self.export.setEnabled(True)

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Machine Guard history", "MachineGuard.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.writer(file)
                writer.writerow(("recorded_at", "uptime_ms", "temperature_C", "vibration_g_RMS",
                                 "motor_current_A", "output_V", "machine_status", "simulated_channels"))
                for row in self._rows:
                    status = row[-2]
                    # Device text must remain plain text when the file is opened in Excel.
                    if status.lstrip().startswith(("=", "+", "-", "@")):
                        status = "'" + status
                    simulated = row[-1]
                    if simulated.lstrip().startswith(("=", "+", "-", "@")):
                        simulated = "'" + simulated
                    writer.writerow((*row[:-2], status, simulated))
            self.export_message.setText(f"Saved {len(self._rows)} samples.")
        except OSError as error:
            self.export_message.setText(f"Could not save samples. {error}")
        self.export_message.show()

