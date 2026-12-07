# -*- coding: utf-8 -*-
"""
QuickDraws for Windows — рисование поверх всех окон.
Требуется: Python 3.8+, PyQt5, (опционально) keyboard.
Запуск: python main.py
"""

import sys
import math
import ctypes
from ctypes import wintypes

from PyQt5.QtCore import (
    Qt, QPointF, QRectF, QObject, pyqtSignal
)
from PyQt5.QtGui import (
    QPainter, QPen, QColor, QPainterPath, QPdfWriter,
    QPagedPaintDevice, QPolygonF, QBrush
)
from PyQt5.QtWidgets import (
    QApplication, QWidget, QPushButton, QLabel, QSpinBox, QCheckBox,
    QComboBox, QFileDialog, QHBoxLayout, QVBoxLayout, QGridLayout,
    QColorDialog
)


# ============================================================
#  Windows API: сквозные клики (click-through) для оверлея
# ============================================================
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
SWP_FLAGS = 0x0020 | 0x0002 | 0x0001 | 0x0004  # FRAMECHANGED|NOMOVE|NOSIZE|NOZORDER


class _WinAPI:
    """Тонкая обёртка над user32 для смены Extended Style окна."""

    def __init__(self):
        user32 = ctypes.windll.user32
        self._user32 = user32

        if ctypes.sizeof(ctypes.c_void_p) == 8:  # 64-bit Python
            self._get = user32.GetWindowLongPtrW
            self._set = user32.SetWindowLongPtrW
            self._get.restype = ctypes.c_void_p
            self._get.argtypes = [wintypes.HWND, ctypes.c_int]
            self._set.restype = ctypes.c_void_p
            self._set.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        else:  # 32-bit Python
            self._get = user32.GetWindowLongW
            self._set = user32.SetWindowLongW
            self._get.restype = ctypes.c_long
            self._get.argtypes = [wintypes.HWND, ctypes.c_int]
            self._set.restype = ctypes.c_long
            self._set.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]

        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

    def set_click_through(self, hwnd: int, enable: bool) -> None:
        style = self._get(hwnd, GWL_EXSTYLE) or 0
        if enable:
            new_style = style | WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            new_style = (style | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT
        self._set(hwnd, GWL_EXSTYLE, new_style)
        # Принудительно применяем новый стиль
        self._user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_FLAGS)


# ============================================================
#  Оверлей — прозрачное окно поверх всего
# ============================================================
class Overlay(QWidget):
    def __init__(self):
        super().__init__()

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setCursor(Qt.CrossCursor)

        screen = QApplication.primaryScreen()
        self.setGeometry(screen.geometry())

        # Инструменты и настройки (управляются панелью)
        self.tool = "pen"          # pen | line | arrow | rect | ellipse | circle
        self.color = QColor("#ff2222")
        self.width = 5
        self.dash = False

        # Данные рисования
        self.shapes = []           # завершённые фигуры
        self.current = None        # фигура в процессе рисования
        self.drawing = False

        self._enabled = False
        self._api = _WinAPI()

    # --------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        hwnd = int(self.winId())
        # Когда рисование выключено — клики проходят сквозь окно
        self._api.set_click_through(hwnd, enable=(not enabled))
        self.update()

    # --------------------------------------------------------
    #  Кисти и рисование фигур
    # --------------------------------------------------------
    def _make_pen(self, color, width, dash) -> QPen:
        pen = QPen(QColor(color), float(width),
                   Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        if dash:
            pen.setStyle(Qt.CustomDashLine)
            pen.setDashPattern([6, 4])
        return pen

    def _draw_shape(self, painter: QPainter, s: dict) -> None:
        painter.setPen(self._make_pen(s["color"], s["width"], s["dash"]))
        painter.setBrush(Qt.NoBrush)
        t = s["tool"]

        if t == "pen":
            pts = s["points"]
            if len(pts) >= 2:
                path = QPainterPath(pts[0])
                for p in pts[1:]:
                    path.lineTo(p)
                painter.drawPath(path)

        elif t == "line":
            painter.drawLine(s["start"], s["end"])

        elif t == "arrow":
            self._draw_arrow(painter, s["start"], s["end"], s["width"])

        elif t == "rect":
            painter.drawRect(QRectF(s["start"], s["end"]).normalized())

        elif t == "ellipse":
            painter.drawEllipse(QRectF(s["start"], s["end"]).normalized())

        elif t == "circle":
            painter.drawEllipse(s["center"], s["radius"], s["radius"])

    def _draw_arrow(self, painter, a: QPointF, b: QPointF, width: float) -> None:
        painter.drawLine(a, b)
        angle = math.atan2(b.y() - a.y(), b.x() - a.x())
        size = max(12.0, width * 3.0)
        p1 = QPointF(
            b.x() - size * math.cos(angle - math.pi / 7),
            b.y() - size * math.sin(angle - math.pi / 7),
        )
        p2 = QPointF(
            b.x() - size * math.cos(angle + math.pi / 7),
            b.y() - size * math.sin(angle + math.pi / 7),
        )
        head = QPolygonF([b, p1, p2])
        painter.setBrush(QBrush(painter.pen().color()))
        painter.drawPolygon(head)
        painter.setBrush(Qt.NoBrush)

    # --------------------------------------------------------
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        for s in self.shapes:
            self._draw_shape(painter, s)
        if self.drawing and self.current is not None:
            self._draw_shape(painter, self.current)

    # --------------------------------------------------------
    #  События мыши
    # --------------------------------------------------------
    def mousePressEvent(self, e):
        if not self._enabled or e.button() != Qt.LeftButton:
            return
        p = QPointF(e.pos())
        self.drawing = True

        base = {
            "tool": self.tool,
            "color": QColor(self.color),
            "width": self.width,
            "dash": self.dash,
        }
        if self.tool == "pen":
            self.current = {**base, "points": [p]}
        elif self.tool == "circle":
            self.current = {**base, "center": p, "radius": 0.0}
        else:
            self.current = {**base, "start": p, "end": p}
        self.update()

    def mouseMoveEvent(self, e):
        if not self.drawing or self.current is None:
            return
        p = QPointF(e.pos())
        t = self.current["tool"]
        if t == "pen":
            self.current["points"].append(p)
        elif t == "circle":
            c = self.current["center"]
            self.current["radius"] = math.hypot(p.x() - c.x(), p.y() - c.y())
        else:
            self.current["end"] = p
        self.update()

    def mouseReleaseEvent(self, e):
        if not self.drawing or self.current is None:
            return
        self.drawing = False
        s = self.current
        t = s["tool"]

        keep = False
        if t == "pen":
            keep = len(s["points"]) >= 2
        elif t == "circle":
            keep = s["radius"] > 1.0
        else:
            dx = s["end"].x() - s["start"].x()
            dy = s["end"].y() - s["start"].y()
            keep = abs(dx) + abs(dy) > 2

        if keep:
            self.shapes.append(s)
        self.current = None
        self.update()

    # --------------------------------------------------------
    #  Действия
    # --------------------------------------------------------
    def undo(self) -> None:
        if self.shapes:
            self.shapes.pop()
            self.update()

    def clear_all(self) -> None:
        self.shapes.clear()
        self.current = None
        self.drawing = False
        self.update()

    def save_pdf(self, path: str) -> None:
        writer = QPdfWriter(path)
        writer.setPageSize(QPagedPaintDevice.A4)
        writer.setResolution(300)

        painter = QPainter(writer)
        painter.setRenderHint(QPainter.Antialiasing, True)

        w, h = writer.width(), writer.height()
        sw, sh = self.width(), self.height()
        scale = min(w / sw, h / sh)
        painter.translate((w - sw * scale) / 2, (h - sh * scale) / 2)
        painter.scale(scale, scale)

        for s in self.shapes:
            self._draw_shape(painter, s)
        painter.end()


# ============================================================
#  Панель управления
# ============================================================
PALETTE = [
    "#000000", "#FFFFFF", "#FF3B30", "#FF9500", "#FFCC00", "#34C759",
    "#00C7BE", "#007AFF", "#5856D6", "#AF52DE", "#FF2D55", "#A2845E",
    "#7F8C8D", "#2C3E50", "#E74C3C", "#E67E22", "#F1C40F", "#2ECC71",
    "#1ABC9C", "#3498DB", "#9B59B6", "#E91E63", "#795548", "#607D8B",
]

TOOLS = [
    ("Ручка",         "pen"),
    ("Линия",         "line"),
    ("Стрелка",       "arrow"),
    ("Прямоугольник", "rect"),
    ("Эллипс",        "ellipse"),
    ("Окружность",    "circle"),
]


class ControlPanel(QWidget):
    def __init__(self, overlay: Overlay):
        super().__init__()
        self.overlay = overlay

        self.setWindowTitle("QuickDraws")
        self.setWindowFlags(Qt.WindowStaysOnTopHint)
        self.setMinimumWidth(380)

        root = QVBoxLayout(self)

        # --- Кнопка вкл/выкл ---
        self.btn_toggle = QPushButton("▶  Начать рисование  (Ctrl+Alt+D)")
        self.btn_toggle.setMinimumHeight(38)
        self.btn_toggle.clicked.connect(self.toggle_drawing)
        root.addWidget(self.btn_toggle)

        # --- Инструмент ---
        row = QHBoxLayout()
        row.addWidget(QLabel("Инструмент:"))
        self.combo_tool = QComboBox()
        for title, key in TOOLS:
            self.combo_tool.addItem(title, key)
        self.combo_tool.currentIndexChanged.connect(self._on_tool)
        row.addWidget(self.combo_tool, 1)
        root.addLayout(row)

        # --- Толщина и пунктир ---
        row = QHBoxLayout()
        row.addWidget(QLabel("Толщина:"))
        self.spin_width = QSpinBox()
        self.spin_width.setRange(1, 50)
        self.spin_width.setValue(5)
        self.spin_width.valueChanged.connect(self._on_width)
        row.addWidget(self.spin_width)

        self.chk_dash = QCheckBox("Пунктир")
        self.chk_dash.toggled.connect(self._on_dash)
        row.addWidget(self.chk_dash)
        row.addStretch(1)
        root.addLayout(row)

        # --- Палитра ---
        root.addWidget(QLabel("Цвет:"))
        grid = QGridLayout()
        grid.setSpacing(3)
        for i, col in enumerate(PALETTE):
            b = QPushButton()
            b.setFixedSize(26, 26)
            b.setStyleSheet(
                f"background-color:{col};"
                f"border:1px solid #333;border-radius:3px;"
            )
            b.clicked.connect(lambda _=False, c=col: self._on_color(c))
            grid.addWidget(b, i // 6, i % 6)
        root.addLayout(grid)

        # --- Кнопки действий ---
        row = QHBoxLayout()
        btn_more = QPushButton("Другой цвет…")
        btn_more.clicked.connect(self._choose_color)
        row.addWidget(btn_more)

        btn_undo = QPushButton("Отменить")
        btn_undo.clicked.connect(self.overlay.undo)
        row.addWidget(btn_undo)

        btn_clear = QPushButton("Очистить")
        btn_clear.clicked.connect(self.overlay.clear_all)
        row.addWidget(btn_clear)
        root.addLayout(row)

        btn_pdf = QPushButton("💾  Сохранить в PDF")
        btn_pdf.setMinimumHeight(34)
        btn_pdf.clicked.connect(self.save_pdf)
        root.addWidget(btn_pdf)

        self.resize(400, 360)

    # --- обработчики ---
    def _on_tool(self, idx):
        self.overlay.tool = self.combo_tool.itemData(idx)

    def _on_width(self, v):
        self.overlay.width = v

    def _on_dash(self, on):
        self.overlay.dash = bool(on)

    def _on_color(self, hex_color):
        self.overlay.color = QColor(hex_color)

    def _choose_color(self):
        c = QColorDialog.getColor(self.overlay.color, self, "Выбор цвета")
        if c.isValid():
            self.overlay.color = c

    def toggle_drawing(self):
        new_state = not self.overlay.enabled
        self.overlay.set_enabled(new_state)
        if new_state:
            self.btn_toggle.setText("■  Остановить рисование  (Ctrl+Alt+D)")
            self.overlay.raise_()
            self.raise_()
            self.activateWindow()
        else:
            self.btn_toggle.setText("▶  Начать рисование  (Ctrl+Alt+D)")

    def save_pdf(self):
        if not self.overlay.shapes:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "QuickDraws — сохранить в PDF", "quickdraws.pdf", "PDF (*.pdf)"
        )
        if path:
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            self.overlay.save_pdf(path)


# ============================================================
#  Мост для глобальных горячих клавиш (keyboard → Qt)
# ============================================================
class _HotkeyBridge(QObject):
    toggle = pyqtSignal()
    undo = pyqtSignal()
    clear = pyqtSignal()


# ============================================================
#  Точка входа
# ============================================================
def main():
    app = QApplication(sys.argv)
    app.setApplicationName("QuickDraws")
    app.setApplicationDisplayName("QuickDraws")

    overlay = Overlay()
    overlay.show()

    panel = ControlPanel(overlay)
    panel.show()

    # Начальное состояние — сквозные клики (не мешаем работать)
    QApplication.processEvents()
    overlay.set_enabled(False)

    # Глобальные горячие клавиши (если установлена библиотека keyboard)
    try:
        import keyboard

        bridge = _HotkeyBridge()
        bridge.toggle.connect(panel.toggle_drawing)
        bridge.undo.connect(overlay.undo)
        bridge.clear.connect(overlay.clear_all)

        keyboard.add_hotkey("ctrl+alt+d", bridge.toggle.emit)
        keyboard.add_hotkey("ctrl+alt+z", bridge.undo.emit)
        keyboard.add_hotkey("ctrl+alt+x", bridge.clear.emit)
        print("QuickDraws — горячие клавиши: "
              "Ctrl+Alt+D — рисование, "
              "Ctrl+Alt+Z — отменить, "
              "Ctrl+Alt+X — очистить")
    except Exception as e:
        print("QuickDraws: глобальные горячие клавиши недоступны "
              "(установите 'keyboard' через pip):", e)

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
