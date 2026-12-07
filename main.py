"""
QuickDraws  — рисование поверх любых окон в Windows.

Горячие клавиши (работают глобально, права администратора не нужны):
    Ctrl+Alt+D — вкл/выкл рисование
    Ctrl+Alt+Z — отменить последнюю фигуру
    Ctrl+Alt+X — очистить всё
"""
import math
import sys
from dataclasses import dataclass, field
from typing import List

from PyQt5.QtCore import (
    QAbstractNativeEventFilter, QPointF, QRectF, QSizeF, Qt, pyqtSignal,
)
from PyQt5.QtGui import (
    QColor, QCursor, QPageSize, QPainter, QPainterPath, QPen, QPolygonF,
)
from PyQt5.QtPrintSupport import QPrinter
from PyQt5.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QFileDialog,
    QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider,
    QVBoxLayout, QWidget,
)

IS_WIN = sys.platform == "win32"

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]

    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_LAYERED = 0x00080000
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_TOOLWINDOW = 0x00000080
    WM_HOTKEY = 0x0312
    MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000


# ----------------------------------------------------------------- фигуры
@dataclass
class Shape:
    kind: str                    # pen / line / arrow / rect / ellipse / circle
    color: QColor
    width: int
    dashed: bool
    pts: List[QPointF] = field(default_factory=list)


def draw_shape(p: QPainter, s: Shape):
    if not s.pts:
        return
    pen = QPen(s.color, s.width)
    pen.setStyle(Qt.DashLine if s.dashed else Qt.SolidLine)
    pen.setCapStyle(Qt.FlatCap if s.dashed else Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    a = s.pts[0]
    b = s.pts[-1]
    if s.kind == "pen":
        if len(s.pts) == 1:
            p.drawPoint(a)
            return
        path = QPainterPath(a)
        for pt in s.pts[1:]:
            path.lineTo(pt)
        p.drawPath(path)
    elif s.kind == "line":
        p.drawLine(a, b)
    elif s.kind == "arrow":
        p.drawLine(a, b)
        ang = math.atan2(b.y() - a.y(), b.x() - a.x())
        size = 10 + s.width * 2
        spread = math.radians(25)
        p1 = QPointF(b.x() - size * math.cos(ang - spread),
                     b.y() - size * math.sin(ang - spread))
        p2 = QPointF(b.x() - size * math.cos(ang + spread),
                     b.y() - size * math.sin(ang + spread))
        pen.setStyle(Qt.SolidLine)
        p.setPen(pen)
        p.setBrush(s.color)
        p.drawPolygon(QPolygonF([b, p1, p2]))
    elif s.kind == "rect":
        p.drawRect(QRectF(a, b).normalized())
    elif s.kind == "ellipse":
        p.drawEllipse(QRectF(a, b).normalized())
    elif s.kind == "circle":
        r = math.hypot(b.x() - a.x(), b.y() - a.y())
        p.drawEllipse(a, r, r)


# ---------------------------------------------------------------- оверлей
class Overlay(QWidget):
    interacted = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

        # охватываем все мониторы
        rect = QRectF()
        for scr in QApplication.screens():
            rect = rect.united(QRectF(scr.geometry()))
        self.setGeometry(rect.toRect())

        self.shapes: List[Shape] = []
        self.current: Shape = None
        self.drawing = False
        self.tool = "pen"
        self.color = QColor("#ff2d2d")
        self.pen_width = 4
        self.dashed = False

    # --- Win32: «сквозной» режим ---
    def _hwnd(self):
        return int(self.winId())

    def _apply_click_through(self, through: bool):
        if not IS_WIN:
            return
        h = self._hwnd()
        ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
        ex |= WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        if through:
            ex |= WS_EX_TRANSPARENT
        else:
            ex &= ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(h, GWL_EXSTYLE, ex)

    def start(self):
        self.show()
        self.set_drawing(False)

    def set_drawing(self, on: bool):
        self.drawing = on
        self._apply_click_through(not on)
        self.setCursor(QCursor(Qt.CrossCursor if on else Qt.ArrowCursor))
        self.update()
        self.interacted.emit()

    # --- действия ---
    def undo(self):
        if self.shapes:
            self.shapes.pop()
            self.update()

    def clear(self):
        self.shapes.clear()
        self.current = None
        self.update()

    # --- события ---
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.drawing:
            # Почти невидимая заливка (alpha=1): Windows не пропускает клики
            # сквозь полностью прозрачные пиксели, поэтому без неё окно
            # в режиме рисования не получало бы мышь.
            p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        for s in self.shapes:
            draw_shape(p, s)
        if self.current:
            draw_shape(p, self.current)

    def mousePressEvent(self, e):
        if not self.drawing:
            return
        if e.button() == Qt.RightButton:
            self.undo()
            return
        if e.button() != Qt.LeftButton:
            return
        pt = QPointF(e.pos())
        pts = [pt] if self.tool == "pen" else [pt, pt]
        self.current = Shape(self.tool, QColor(self.color), self.pen_width,
                             self.dashed, pts)
        self.update()

    def mouseMoveEvent(self, e):
        if not self.current:
            return
        pt = QPointF(e.pos())
        if self.current.kind == "pen":
            self.current.pts.append(pt)
        else:
            self.current.pts[1] = pt
        self.update()

    def mouseReleaseEvent(self, e):
        if self.current and e.button() == Qt.LeftButton:
            self.shapes.append(self.current)
            self.current = None
            self.update()
            self.interacted.emit()

    # --- экспорт ---
    def export_pdf(self, path: str):
        printer = QPrinter(QPrinter.HighResolution)
        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setOutputFileName(path)
        printer.setPageSize(QPageSize(QPageSize.A4))
        printer.setOrientation(
            QPrinter.Landscape if self.width_px() >= self.height_px()
            else QPrinter.Portrait
        )
        printer.setFullPage(True)

        painter = QPainter(printer)
        painter.setRenderHint(QPainter.Antialiasing)
        page = printer.pageRect()
        painter.fillRect(page, Qt.white)

        W, H = float(self.width_px()), float(self.height_px())
        k = min(page.width() / W, page.height() / H)
        painter.translate((page.width() - W * k) / 2,
                          (page.height() - H * k) / 2)
        painter.scale(k, k)
        for s in self.shapes:
            draw_shape(painter, s)
        painter.end()

    def width_px(self):
        return self.width()

    def height_px(self):
        return self.height()


# ------------------------------------------------------------------ панель
PALETTE = [
    "#000000", "#444444", "#888888", "#cccccc", "#ffffff", "#7b3f00",
    "#ff0000", "#ff6600", "#ffaa00", "#ffee00", "#aaff00", "#00cc00",
    "#00aa77", "#00cccc", "#0099ff", "#0044ff", "#5500ff", "#9900ff",
    "#ff00ff", "#ff0088", "#ff8888", "#ffcc88", "#88ff88", "#88ccff",
]

TOOLS = [("pen", "✏ Ручка"), ("line", "╱ Линия"), ("arrow", "➜ Стрелка"),
         ("rect", "▭ Прямоуг."), ("ellipse", "⬭ Эллипс"),
         ("circle", "◯ Окружн.")]


class Panel(QWidget):
    def __init__(self, overlay: Overlay):
        super().__init__()
        self.ov = overlay
        self.setWindowTitle("QuickDraws")
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)

        root = QVBoxLayout(self)

        self.btn_toggle = QPushButton("▶ Начать рисование  (Ctrl+Alt+D)")
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.clicked.connect(self.toggle)
        root.addWidget(self.btn_toggle)

        # инструменты
        grid = QGridLayout()
        self.group = QButtonGroup(self)
        for i, (key, title) in enumerate(TOOLS):
            b = QPushButton(title)
            b.setCheckable(True)
            b.setChecked(key == "pen")
            b.clicked.connect(lambda _, k=key: setattr(self.ov, "tool", k))
            self.group.addButton(b)
            grid.addWidget(b, i // 3, i % 3)
        self.group.setExclusive(True)
        root.addLayout(grid)

        # толщина + пунктир
        row = QHBoxLayout()
        self.lbl_w = QLabel("Толщина: 4")
        sl = QSlider(Qt.Horizontal)
        sl.setRange(1, 30)
        sl.setValue(4)
        sl.valueChanged.connect(self.on_width)
        self.chk_dash = QCheckBox("Пунктир")
        self.chk_dash.toggled.connect(lambda v: setattr(self.ov, "dashed", v))
        row.addWidget(self.lbl_w)
        row.addWidget(sl, 1)
        row.addWidget(self.chk_dash)
        root.addLayout(row)

        # палитра
        pal = QGridLayout()
        pal.setSpacing(2)
        for i, c in enumerate(PALETTE):
            b = QPushButton()
            b.setFixedSize(24, 24)
            b.setStyleSheet(f"background:{c}; border:1px solid #666;")
            b.clicked.connect(lambda _, col=c: self.set_color(QColor(col)))
            pal.addWidget(b, i // 12, i % 12)
        root.addLayout(pal)

        row = QHBoxLayout()
        self.preview = QLabel()
        self.preview.setFixedSize(40, 24)
        row.addWidget(self.preview)
        b = QPushButton("Другой цвет…")
        b.clicked.connect(self.pick_color)
        row.addWidget(b, 1)
        root.addLayout(row)
        self.set_color(self.ov.color)

        # действия
        row = QHBoxLayout()
        for title, fn in (("↶ Отменить", self.ov.undo),
                          ("🗑 Очистить", self.ov.clear)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
        root.addLayout(row)

        b = QPushButton("💾 Сохранить в PDF")
        b.clicked.connect(self.save_pdf)
        root.addWidget(b)

        self.ov.interacted.connect(self.raise_)
        self.adjustSize()
        self.setFixedSize(self.sizeHint())

    def toggle(self):
        self.set_drawing(not self.ov.drawing)

    def set_drawing(self, on: bool):
        self.ov.set_drawing(on)
        self.btn_toggle.setChecked(on)
        self.btn_toggle.setText(
            "■ Остановить рисование  (Ctrl+Alt+D)" if on
            else "▶ Начать рисование  (Ctrl+Alt+D)")

    def on_width(self, v):
        self.ov.pen_width = v
        self.lbl_w.setText(f"Толщина: {v}")

    def set_color(self, c: QColor):
        self.ov.color = c
        self.preview.setStyleSheet(
            f"background:{c.name()}; border:1px solid #666;")

    def pick_color(self):
        c = QColorDialog.getColor(self.ov.color, self, "Выберите цвет")
        if c.isValid():
            self.set_color(c)

    def save_pdf(self):
        if not self.ov.shapes:
            QMessageBox.information(self, "QuickDraws", "Нечего сохранять — "
                                    "сначала нарисуйте что-нибудь.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить в PDF", "drawing.pdf", "PDF (*.pdf)")
        if path:
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            try:
                self.ov.export_pdf(path)
            except Exception as ex:  # noqa
                QMessageBox.critical(self, "Ошибка", str(ex))

    def closeEvent(self, e):
        QApplication.quit()
        e.accept()


# ------------------------------------------------- глобальные горячие клавиши
class HotkeyFilter(QAbstractNativeEventFilter):
    """RegisterHotKey + native event filter: без библиотеки keyboard
    и без прав администратора."""

    def __init__(self, handlers):
        super().__init__()
        self.handlers = handlers  # {id: callable}

    def nativeEventFilter(self, event_type, message):
        if IS_WIN and event_type == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                fn = self.handlers.get(msg.wParam)
                if fn:
                    fn()
                    return True, 0
        return False, 0


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)

    overlay = Overlay()
    overlay.start()
    panel = Panel(overlay)
    panel.show()
    panel.raise_()

    hk_filter = None
    if IS_WIN:
        keys = {1: (0x44, lambda: panel.toggle()),          # D
                2: (0x5A, overlay.undo),                    # Z
                3: (0x58, overlay.clear)}                   # X
        for hid, (vk, _) in keys.items():
            user32.RegisterHotKey(None, hid, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, vk)
        hk_filter = HotkeyFilter({hid: fn for hid, (_, fn) in keys.items()})
        app.installNativeEventFilter(hk_filter)
        app.aboutToQuit.connect(
            lambda: [user32.UnregisterHotKey(None, h) for h in keys])

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

