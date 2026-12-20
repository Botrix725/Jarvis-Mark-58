"""Native Network Radar view for the Jarvis desktop."""

import math
import threading

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSizePolicy,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from gui.style import hud_font, mono_font
from gui.theme import C


class Radar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(96, 130)
        self.devices = []
        self.angle = 0
        self.timer = QTimer(self)
        self.timer.setInterval(32)
        self.timer.timeout.connect(self.sweep)

    def sweep(self):
        self.angle = (self.angle + 4) % 360
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = min(self.width(), self.height()) * 0.43
        painter.setBrush(QColor(C.PANEL))
        painter.setPen(QPen(QColor(C.BORDER_B), 1))
        painter.drawEllipse(center, radius, radius)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for fraction in (0.25, 0.50, 0.75):
            painter.drawEllipse(center, radius * fraction, radius * fraction)
        for x, y in ((radius, 0), (0, radius)):
            offset = QPointF(x, y)
            painter.drawLine(center - offset, center + offset)
        if self.timer.isActive():
            surface = QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
            for i in range(9):
                color = QColor(C.PRI)
                color.setAlpha(9 + i * 3)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawPie(surface, (-self.angle + (8-i) * 4) * 16, 4 * 16)
        neighbors = [item for item in self.devices if item["role"] == "Neighbor"]
        for index, device in enumerate(neighbors[:72]):
            angle = index * 2.3999632
            distance = radius * (0.43 + 0.49 * math.sqrt((index + 1) / max(1, min(72, len(neighbors)))))
            point = center + QPointF(math.cos(angle) * distance, math.sin(angle) * distance)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(C.AMB))
            painter.drawEllipse(point, 3.2, 3.2)
        for device in self.devices[:2]:
            if device["role"] == "Neighbor":
                continue
            pc = device["role"] == "This PC"
            painter.setBrush(QColor(C.PRI if pc else C.GREEN))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(center if pc else center + QPointF(0, -radius * 0.42), 5, 5)


class NetworkRadar(QWidget):
    def __init__(self, parent, scan):
        super().__init__(parent)
        self.scan = scan
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setObjectName("embeddedNetworkRadar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(f"QWidget#embeddedNetworkRadar{{background:{C.BG};color:{C.TEXT};}}"
                           f"QLabel{{color:{C.TEXT};background:transparent;}} QTableWidget{{background:{C.PANEL};"
                           f"color:{C.WHITE};gridline-color:{C.BORDER};border:1px solid {C.BORDER_B};}}"
                           f"QHeaderView::section{{background:{C.PRI_GHO};color:{C.TEXT};padding:6px;border:0;}}"
                           f"QPushButton{{padding:7px 13px;background:{C.PRI_GHO};color:{C.TEXT};"
                           f"border:1px solid {C.BORDER_B};}} QPushButton:disabled{{color:{C.TEXT_DIM};}}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 8)
        layout.setSpacing(10)
        heading = QHBoxLayout()
        title = QLabel("NETWORK RADAR")
        title.setFont(hud_font(15))
        heading.addWidget(title, 1)
        self.rescan = QPushButton("Rescan")
        self.rescan.clicked.connect(self._rescan)
        heading.addWidget(self.rescan)
        layout.addLayout(heading)
        self.status = QLabel()
        self.status.setFont(hud_font(10))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.radar = Radar(self)
        sidebar = QVBoxLayout()
        sidebar.addWidget(self.radar, 1)
        legend = QLabel("● This PC   ● Gateway   ● Cached neighbor")
        legend.setAlignment(Qt.AlignmentFlag.AlignCenter)
        legend.setFont(hud_font(8))
        legend.setWordWrap(True)
        sidebar.addWidget(legend)
        self.body.addLayout(sidebar, 1)
        details = QVBoxLayout()
        self.details = QLabel()
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setWordWrap(True)
        self.details.setFont(hud_font(10))
        details.addWidget(self.details)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Address", "Role", "MAC address", "Cache state"))
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        for column in range(3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setFont(mono_font(9))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        details.addWidget(self.table)
        self.body.addLayout(details, 2)
        layout.addLayout(self.body, 1)
        note = QLabel("Schematic radar. Devices are from this PC’s active local IPv4 neighbor cache.")
        note.setFont(hud_font(8))
        note.setWordWrap(True)
        layout.addWidget(note)

    def resizeEvent(self, event):
        self.body.setDirection(QBoxLayout.Direction.TopToBottom if event.size().width() < 570
                               else QBoxLayout.Direction.LeftToRight)
        super().resizeEvent(event)

    def _rescan(self):
        if callable(self.scan):
            threading.Thread(target=self.scan, args=("network_radar", {}),
                             daemon=True, name="network-radar-rescan").start()

    def render_result(self, result):
        state = result["state"]
        self.rescan.setEnabled(state != "scanning")
        self.radar.devices = result.get("devices", [])
        if state == "scanning":
            self.status.setText("Scanning the active local network…")
            self.details.setText("")
            self.radar.timer.start()
        else:
            self.radar.timer.stop()
            if state == "error":
                self.status.setText(result.get("message", "Network Radar could not finish."))
                self.details.setText("")
            else:
                latency = result["latency"] or "unavailable"
                connected = "verified" if result["internet"] else "unverified"
                self.status.setText(f"Scan complete   •   Gateway {latency}   •   Internet {connected}")
                adapter = result["adapter"] + (f"  •  {result['ssid']}" if result["ssid"] else "")
                self.details.setText(f"{adapter}\nThis PC {result['ip']}   •   Gateway {result['gateway']}\nSubnet {result['network']}")
        self.table.setRowCount(len(self.radar.devices))
        for row, device in enumerate(self.radar.devices):
            for col, key in enumerate(("ip", "role", "mac", "state")):
                item = QTableWidgetItem(device[key] or "—")
                item.setToolTip(item.text())
                self.table.setItem(row, col, item)
        self.radar.update()

    def hideEvent(self, event):
        self.radar.timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.rescan.isEnabled():
            self.radar.timer.start()
