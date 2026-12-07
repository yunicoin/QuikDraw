"""
QuickDraws — рисование поверх любых окон в Windows.

Горячие клавиши настраиваются в приложении (кнопка «Горячие клавиши…»).
По умолчанию:
    Ctrl+Alt+D — вкл/выкл рисование
    Ctrl+Alt+Z — отменить последнюю фигуру
    Ctrl+Alt+X — очистить всё
    P / L / A / R / E / C / X — ручка / линия / стрелка / прямоугольник /
                                эллипс / окружность / ластик (пока включено рисование)
    D — пунктир вкл/выкл (пока включено рисование)
Shift при рисовании прямоугольника/эллипса — квадрат/круг.
"""
import contextlib
import math
import sys
from dataclasses import dataclass, field
from typing import List

from PyQt5.QtCore import (
    QAbstractNativeEventFilter, QPointF, QRect, QRectF, QSettings, Qt, QTimer,
    pyqtSignal,
)
from PyQt5.QtGui import (
    QColor, QCursor, QImage, QKeySequence, QPageSize, QPainter, QPainterPath,
    QPen, QPolygonF,
)
from PyQt5.QtPrintSupport import QPrinter
from PyQt5.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QDialog,
    QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QKeySequenceEdit,
    QLabel, QLayout, QMessageBox, QPushButton, QSlider, QVBoxLayout, QWidget,
)

IS_WIN = sys.platform == "win32"

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY = 0x0312

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short

    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_LAYERED = 0x00080000
    WS_EX_NOACTIVATE = 0x08000000
    WS_EX_TOOLWINDOW = 0x00000080
    VK_SHIFT = 0x10


def shift_down() -> bool:
    """Зажат ли Shift прямо сейчас (работает, даже если окно без фокуса)."""
    if IS_WIN:
        return bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
    return bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)


# ----------------------------------------------------------------- фигуры
@dataclass
class Shape:
    kind: str        # pen / line / arrow / rect / ellipse / circle / eraser
    color: QColor
    width: int
    dashed: bool
    pts: List[QPointF] = field(default_factory=list)


def draw_shape(p: QPainter, s: Shape, white_erase: bool = False):
    """Рисует фигуру. Ластик стирает (Clear); при экспорте в PDF — белая линия."""
    if not s.pts:
        return
    a, b = s.pts[0], s.pts[-1]

    if s.kind == "eraser":
        pen = QPen(Qt.white if white_erase else Qt.black, s.width,
                   Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.save()
        p.setPen(pen)
        if not white_erase:
            p.setCompositionMode(QPainter.CompositionMode_Clear)
        if len(s.pts) == 1:
            p.drawPoint(a)
        else:
            path = QPainterPath(a)
            for pt in s.pts[1:]:
                path.lineTo(pt)
            p.drawPath(path)
        p.restore()
        return

    pen = QPen(s.color, s.width)
    pen.setStyle(Qt.DashLine if s.dashed else Qt.SolidLine)
    pen.setCapStyle(Qt.FlatCap if s.dashed else Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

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


def dirty_rect(s: Shape, last_only: bool = False) -> QRect:
    """Область экрана, которую нужно перерисовать для фигуры."""
    m = s.width * 2 + 30
    if s.kind == "circle":
        a, b = s.pts[0], s.pts[-1]
        r = math.hypot(b.x() - a.x(), b.y() - a.y())
        rect = QRectF(a.x() - r, a.y() - r, 2 * r, 2 * r)
    else:
        pts = s.pts[-2:] if last_only else s.pts
        xs = [q.x() for q in pts]
        ys = [q.y() for q in pts]
        rect = QRectF(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    return rect.adjusted(-m, -m, m, m).toAlignedRect()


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
        self.setMouseTracking(True)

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
        self.hover = None             # позиция курсора-ластика
        self._dirty_prev = QRect()
        self._raw_end = QPointF()

        # Слой с уже нарисованным: нужен, чтобы ластик мог стирать пиксели.
        self.cache = self._new_cache()

        # Опрос Shift: окно без фокуса не получает события клавиатуры.
        self.shift_timer = QTimer(self)
        self.shift_timer.setInterval(30)
        self.shift_timer.timeout.connect(self._poll_shift)

    @property
    def eraser_size(self) -> int:
        return max(8, self.pen_width * 4)

    def _new_cache(self) -> QImage:
        dpr = self.devicePixelRatioF()
        img = QImage(max(1, int(self.width() * dpr)),
                     max(1, int(self.height() * dpr)),
                     QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.transparent)
        return img

    def _rebuild_cache(self):
        self.cache.fill(Qt.transparent)
        p = QPainter(self.cache)
        p.setRenderHint(QPainter.Antialiasing)
        for s in self.shapes:
            draw_shape(p, s)
        p.end()
        self.update()

    def _paint_on_cache(self, shape: Shape):
        p = QPainter(self.cache)
        p.setRenderHint(QPainter.Antialiasing)
        draw_shape(p, shape)
        p.end()

    # --- Win32: «сквозной» режим ---
    def _apply_click_through(self, through: bool):
        if not IS_WIN:
            return
        h = int(self.winId())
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
        if not on:
            self.hover = None
            self.current = None
            self.shift_timer.stop()
        self._apply_click_through(not on)
        self.setCursor(QCursor(Qt.CrossCursor if on else Qt.ArrowCursor))
        self.update()
        self.interacted.emit()

    # --- действия ---
    def undo(self):
        if self.shapes:
            self.shapes.pop()
            self._rebuild_cache()

    def clear(self):
        self.shapes.clear()
        self.current = None
        self._rebuild_cache()

    # --- Shift: квадрат / круг ---
    def _constrain(self, shape: Shape, raw: QPointF) -> QPointF:
        if shape.kind in ("rect", "ellipse") and shift_down():
            a = shape.pts[0]
            dx, dy = raw.x() - a.x(), raw.y() - a.y()
            side = max(abs(dx), abs(dy))
            sx = 1 if dx >= 0 else -1
            sy = 1 if dy >= 0 else -1
            return QPointF(a.x() + sx * side, a.y() + sy * side)
        return raw

    def _poll_shift(self):
        c = self.current
        if c is None or c.kind not in ("rect", "ellipse"):
            return
        new_end = self._constrain(c, self._raw_end)
        if new_end != c.pts[1]:
            c.pts[1] = new_end
            d = dirty_rect(c)
            self.update(d.united(self._dirty_prev))
            self._dirty_prev = d

    # --- ластик: вспомогательное ---
    def _circle_rect(self, pt: QPointF) -> QRect:
        r = self.eraser_size / 2 + 4
        return QRectF(pt.x() - r, pt.y() - r, 2 * r, 2 * r).toAlignedRect()

    def _set_hover(self, pt):
        old = self.hover
        self.hover = pt
        rect = QRect()
        if old is not None:
            rect = rect.united(self._circle_rect(old))
        if pt is not None:
            rect = rect.united(self._circle_rect(pt))
        if not rect.isNull():
            self.update(rect)

    def _erase_segment(self, a: QPointF, b: QPointF, size: int):
        p = QPainter(self.cache)
        p.setRenderHint(QPainter.Antialiasing)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.setPen(QPen(Qt.black, size, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(a, b)
        p.end()
        m = size / 2 + 6
        self.update(QRectF(a, b).normalized().adjusted(-m, -m, m, m).toAlignedRect())

    # --- события ---
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.drawing:
            # Почти невидимая заливка (alpha=1): Windows не пропускает клики
            # сквозь полностью прозрачные пиксели, поэтому без неё окно
            # в режиме рисования не получало бы мышь.
            p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        p.drawImage(QPointF(0, 0), self.cache)
        if self.current and self.current.kind != "eraser":
            draw_shape(p, self.current)
        if self.drawing and self.tool == "eraser" and self.hover is not None:
            r = self.eraser_size / 2
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 220), 3))
            p.drawEllipse(self.hover, r, r)
            p.setPen(QPen(QColor(0, 0, 0, 220), 1))
            p.drawEllipse(self.hover, r, r)

    def mousePressEvent(self, e):
        if not self.drawing:
            return
        if e.button() == Qt.RightButton:
            self.undo()
            return
        if e.button() != Qt.LeftButton:
            return
        pt = QPointF(e.pos())

        if self.tool == "eraser":
            self.current = Shape("eraser", QColor(), self.eraser_size, False, [pt])
            self._paint_on_cache(self.current)
            self._set_hover(pt)
            self.update(self._circle_rect(pt))
            return

        pts = [pt] if self.tool == "pen" else [pt, pt]
        self.current = Shape(self.tool, QColor(self.color), self.pen_width,
                             self.dashed, pts)
        self._raw_end = pt
        self._dirty_prev = dirty_rect(self.current)
        if self.tool in ("rect", "ellipse"):
            self.shift_timer.start()
        self.update(self._dirty_prev)

    def mouseMoveEvent(self, e):
        pt = QPointF(e.pos())
        c = self.current
        if c is None:
            if self.drawing and self.tool == "eraser":
                self._set_hover(pt)
            return

        if c.kind == "eraser":
            self._erase_segment(c.pts[-1], pt, c.width)
            c.pts.append(pt)
            self._set_hover(pt)
            return

        if c.kind == "pen":
            c.pts.append(pt)
            d = dirty_rect(c, last_only=True)
        else:
            self._raw_end = pt
            c.pts[1] = self._constrain(c, pt)
            d = dirty_rect(c)
        self.update(d.united(self._dirty_prev))
        self._dirty_prev = d

    def mouseReleaseEvent(self, e):
        c = self.current
        if c is None or e.button() != Qt.LeftButton:
            return
        self.shift_timer.stop()
        if c.kind != "eraser":
            self._paint_on_cache(c)
        self.shapes.append(c)
        self.current = None
        self.update(dirty_rect(c).united(self._dirty_prev))
        self.interacted.emit()

    def leaveEvent(self, _):
        if self.hover is not None:
            self._set_hover(None)

    # --- экспорт ---
    def export_pdf(self, path: str):
        W, H = float(self.width()), float(self.height())
        printer = QPrinter(QPrinter.HighResolution)
        printer.setOutputFormat(QPrinter.PdfFormat)
        printer.setOutputFileName(path)
        printer.setPageSize(QPageSize(QPageSize.A4))
        printer.setOrientation(QPrinter.Landscape if W >= H else QPrinter.Portrait)
        printer.setFullPage(True)

        painter = QPainter(printer)
        painter.setRenderHint(QPainter.Antialiasing)
        page = printer.pageRect()
        painter.fillRect(page, Qt.white)

        k = min(page.width() / W, page.height() / H)
        painter.translate((page.width() - W * k) / 2,
                          (page.height() - H * k) / 2)
        painter.scale(k, k)
        for s in self.shapes:
            draw_shape(painter, s, white_erase=True)  # фон белый → ластик белым
        painter.end()


# ------------------------------------------------------ горячие клавиши
# (id, название, комбинация по умолчанию, область действия)
#   global  — работает всегда
#   drawing — работает только пока включено рисование
ACTIONS = [
    ("toggle",      "Вкл/выкл рисование",  "Ctrl+Alt+D", "global"),
    ("undo",        "Отменить",            "Ctrl+Alt+Z", "global"),
    ("clear",       "Очистить всё",        "Ctrl+Alt+X", "global"),
    ("tool_pen",    "Ручка",               "P", "drawing"),
    ("tool_line",   "Линия",               "L", "drawing"),
    ("tool_arrow",  "Стрелка",             "A", "drawing"),
    ("tool_rect",   "Прямоугольник",       "R", "drawing"),
    ("tool_ellipse", "Эллипс",             "E", "drawing"),
    ("tool_circle", "Окружность",          "C", "drawing"),
    ("tool_eraser", "Ластик",              "X", "drawing"),
    ("dash",        "Пунктир вкл/выкл",    "D", "drawing"),
]

_SPECIAL_VK = {
    Qt.Key_Space: 0x20, Qt.Key_Escape: 0x1B, Qt.Key_Tab: 0x09,
    Qt.Key_Return: 0x0D, Qt.Key_Enter: 0x0D, Qt.Key_Backspace: 0x08,
    Qt.Key_Delete: 0x2E, Qt.Key_Insert: 0x2D, Qt.Key_Home: 0x24,
    Qt.Key_End: 0x23, Qt.Key_PageUp: 0x21, Qt.Key_PageDown: 0x22,
    Qt.Key_Left: 0x25, Qt.Key_Up: 0x26, Qt.Key_Right: 0x27, Qt.Key_Down: 0x28,
    Qt.Key_Plus: 0xBB, Qt.Key_Minus: 0xBD,
}


def parse_hotkey(text: str):
    """'Ctrl+Alt+D' -> (модификаторы Win32, виртуальный код). ValueError, если нельзя."""
    seq = QKeySequence(text, QKeySequence.PortableText)
    if seq.count() == 0:
        raise ValueError("пустая комбинация")
    combo = int(seq[0])
    mask = int(Qt.KeyboardModifierMask)
    qmods = combo & mask
    key = combo & ~mask

    mods = 0
    if qmods & int(Qt.ControlModifier):
        mods |= MOD_CONTROL
    if qmods & int(Qt.AltModifier):
        mods |= MOD_ALT
    if qmods & int(Qt.ShiftModifier):
        mods |= MOD_SHIFT
    if qmods & int(Qt.MetaModifier):
        mods |= MOD_WIN

    if 0x41 <= key <= 0x5A or 0x30 <= key <= 0x39:
        vk = key
    elif int(Qt.Key_F1) <= key <= int(Qt.Key_F24):
        vk = 0x70 + key - int(Qt.Key_F1)
    elif key in {int(k) for k in _SPECIAL_VK}:
        vk = next(v for k, v in _SPECIAL_VK.items() if int(k) == key)
    else:
        raise ValueError("эту клавишу нельзя использовать")
    return mods, vk


class HotkeyManager(QAbstractNativeEventFilter):
    """Глобальные горячие клавиши через RegisterHotKey (без прав администратора).
    Клавиши с областью «drawing» регистрируются только пока включено рисование,
    чтобы буквы не перехватывались у других программ."""

    def __init__(self, actions, callbacks, on_status=None):
        super().__init__()
        self.actions = actions
        self.callbacks = callbacks
        self.on_status = on_status
        self.settings = QSettings("QuickDraws", "QuickDraws")
        self.bindings = {}
        self.drawing = False
        self.suspended = False
        self._registered = {}          # id хоткея -> id действия
        self.load()

    # --- хранение ---
    def defaults(self):
        return {aid: default for aid, _, default, _ in self.actions}

    def load(self):
        self.bindings = self.defaults()
        for aid in self.bindings:
            v = self.settings.value("hotkeys/" + aid, None)
            if v is not None:
                self.bindings[aid] = str(v)

    def set_bindings(self, bindings: dict):
        self.bindings = dict(bindings)
        for aid, s in self.bindings.items():
            self.settings.setValue("hotkeys/" + aid, s)
        self.settings.sync()
        self.apply()

    def text(self, aid: str) -> str:
        return self.bindings.get(aid, "")

    # --- регистрация ---
    def unregister_all(self):
        if IS_WIN:
            for hid in list(self._registered):
                user32.UnregisterHotKey(None, hid)
        self._registered.clear()

    def apply(self):
        self.unregister_all()
        failed = []
        if not IS_WIN or self.suspended:
            return
        for idx, (aid, title, _, scope) in enumerate(self.actions, start=1):
            if scope == "drawing" and not self.drawing:
                continue
            text = self.bindings.get(aid, "")
            if not text:
                continue
            try:
                mods, vk = parse_hotkey(text)
            except ValueError:
                failed.append(f"{title} ({text})")
                continue
            if user32.RegisterHotKey(None, idx, mods | MOD_NOREPEAT, vk):
                self._registered[idx] = aid
            else:
                failed.append(f"{title} ({text})")
        if self.on_status:
            self.on_status(failed)

    def set_drawing(self, on: bool):
        self.drawing = on
        self.apply()

    def set_suspended(self, value: bool):
        self.suspended = value
        self.apply()

    # --- обработка сообщений ---
    def nativeEventFilter(self, event_type, message):
        if not IS_WIN:
            return False, 0
        if isinstance(event_type, str):
            et = event_type
        elif isinstance(event_type, (bytes, bytearray)):
            et = bytes(event_type).decode("ascii", "ignore")
        else:
            et = bytes(event_type.data()).decode("ascii", "ignore")
        if et in ("windows_generic_MSG", "windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                aid = self._registered.get(int(msg.wParam))
                if aid and aid in self.callbacks:
                    self.callbacks[aid]()
                    return True, 0
        return False, 0


class HotkeyDialog(QDialog):
    def __init__(self, mgr: HotkeyManager, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Горячие клавиши")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.mgr = mgr
        self.edits = {}
        self.result_bindings = None

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            "Щёлкните по полю и нажмите нужную комбинацию.\n"
            "Кнопка «✕» отключает клавишу."))

        grid = QGridLayout()
        for row, (aid, title, _, scope) in enumerate(mgr.actions):
            grid.addWidget(QLabel(title + ("  *" if scope == "drawing" else "")), row, 0)
            ed = QKeySequenceEdit(QKeySequence(mgr.bindings[aid], QKeySequence.PortableText))
            self.edits[aid] = ed
            grid.addWidget(ed, row, 1)
            clr = QPushButton("✕")
            clr.setFixedWidth(28)
            clr.clicked.connect(ed.clear)
            grid.addWidget(clr, row, 2)
        lay.addLayout(grid)

        note = QLabel("* действует только пока включено рисование "
                      "(чтобы не перехватывать клавиши в других программах).")
        note.setWordWrap(True)
        lay.addWidget(note)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel |
                               QDialogButtonBox.RestoreDefaults)
        box.accepted.connect(self._accept)
        box.rejected.connect(self.reject)
        box.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self._reset)
        lay.addWidget(box)

    def _reset(self):
        for aid, default in self.mgr.defaults().items():
            self.edits[aid].setKeySequence(QKeySequence(default, QKeySequence.PortableText))

    def _accept(self):
        result, seen = {}, {}
        titles = {aid: t for aid, t, _, _ in self.mgr.actions}
        for aid, ed in self.edits.items():
            seq = ed.keySequence()
            text = "" if seq.count() == 0 else \
                QKeySequence(int(seq[0])).toString(QKeySequence.PortableText)
            if text:
                try:
                    parse_hotkey(text)
                except ValueError as ex:
                    QMessageBox.warning(self, "Горячие клавиши",
                                        f"«{titles[aid]}»: {ex}.")
                    return
                if text in seen:
                    QMessageBox.warning(
                        self, "Горячие клавиши",
                        f"Комбинация {text} назначена дважды: "
                        f"«{titles[seen[text]]}» и «{titles[aid]}».")
                    return
                seen[text] = aid
            result[aid] = text
        self.result_bindings = result
        self.accept()


# ------------------------------------------------------------------ панель
PALETTE = [
    "#000000", "#444444", "#888888", "#cccccc", "#ffffff", "#7b3f00",
    "#ff0000", "#ff6600", "#ffaa00", "#ffee00", "#aaff00", "#00cc00",
    "#00aa77", "#00cccc", "#0099ff", "#0044ff", "#5500ff", "#9900ff",
    "#ff00ff", "#ff0088", "#ff8888", "#ffcc88", "#88ff88", "#88ccff",
]

TOOLS = [("pen", "✏ Ручка"), ("line", "╱ Линия"), ("arrow", "➜ Стрелка"),
         ("rect", "▭ Прямоуг."), ("ellipse", "⬭ Эллипс"),
         ("circle", "◯ Окружн."), ("eraser", "🧽 Ластик")]


class Panel(QWidget):
    def __init__(self, overlay: Overlay):
        super().__init__()
        self.ov = overlay
        self.hotkeys: HotkeyManager = None
        self.setWindowTitle("QuickDraws")
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)

        root = QVBoxLayout(self)
        root.setSizeConstraint(QLayout.SetFixedSize)

        self.btn_toggle = QPushButton()
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.clicked.connect(self.toggle)
        root.addWidget(self.btn_toggle)

        # инструменты
        grid = QGridLayout()
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.tool_buttons = {}
        for i, (key, title) in enumerate(TOOLS):
            b = QPushButton(title)
            b.setCheckable(True)
            b.setChecked(key == "pen")
            b.clicked.connect(lambda _, k=key: self.select_tool(k))
            self.group.addButton(b)
            self.tool_buttons[key] = b
            grid.addWidget(b, i // 3, i % 3)
        root.addLayout(grid)

        # толщина + пунктир
        row = QHBoxLayout()
        self.lbl_w = QLabel("Толщина: 4")
        sl = QSlider(Qt.Horizontal)
        sl.setRange(1, 30)
        sl.setValue(4)
        sl.valueChanged.connect(self.on_width)
        sl.setToolTip("Для ластика размер = толщина × 4")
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

        b = QPushButton("⌨ Горячие клавиши…")
        b.clicked.connect(self.open_hotkeys)
        root.addWidget(b)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#c00; font-size:11px;")
        self.status.hide()
        root.addWidget(self.status)

        self.ov.interacted.connect(self.raise_)
        self.refresh_labels()

    # --- связь с горячими клавишами ---
    def attach_hotkeys(self, mgr: HotkeyManager):
        self.hotkeys = mgr
        self.refresh_labels()

    def show_status(self, failed):
        if failed:
            self.status.setText("Не удалось назначить (занято другой программой "
                                "или недопустимо): " + ", ".join(failed))
            self.status.show()
        else:
            self.status.hide()

    def refresh_labels(self):
        on = self.ov.drawing
        hk = self.hotkeys.text("toggle") if self.hotkeys else ""
        suffix = f"  ({hk})" if hk else ""
        self.btn_toggle.setText(("■ Остановить рисование" if on
                                 else "▶ Начать рисование") + suffix)
        if self.hotkeys:
            for key, b in self.tool_buttons.items():
                t = self.hotkeys.text("tool_" + key)
                b.setToolTip(f"Горячая клавиша: {t}" if t else "Горячая клавиша не задана")
            d = self.hotkeys.text("dash")
            self.chk_dash.setToolTip(f"Горячая клавиша: {d}" if d else "")

    # --- действия ---
    @contextlib.contextmanager
    def passthrough(self):
        """На время диалогов делаем оверлей «сквозным», чтобы он не перекрывал их."""
        was = self.ov.drawing
        if was:
            self.ov._apply_click_through(True)
        try:
            yield
        finally:
            if was:
                self.ov._apply_click_through(False)

    def toggle(self):
        self.set_drawing(not self.ov.drawing)

    def set_drawing(self, on: bool):
        self.ov.set_drawing(on)
        self.btn_toggle.setChecked(on)
        if self.hotkeys:
            self.hotkeys.set_drawing(on)
        self.refresh_labels()

    def select_tool(self, key: str):
        self.ov.tool = key
        self.tool_buttons[key].setChecked(True)
        if key != "eraser":
            self.ov._set_hover(None)

    def toggle_dash(self):
        self.chk_dash.toggle()

    def on_width(self, v):
        self.ov.pen_width = v
        self.lbl_w.setText(f"Толщина: {v}")

    def set_color(self, c: QColor):
        self.ov.color = c
        self.preview.setStyleSheet(
            f"background:{c.name()}; border:1px solid #666;")

    def pick_color(self):
        with self.passthrough():
            c = QColorDialog.getColor(self.ov.color, self, "Выберите цвет")
        if c.isValid():
            self.set_color(c)

    def open_hotkeys(self):
        if not self.hotkeys:
            return
        self.hotkeys.set_suspended(True)   # чтобы клавиши не срабатывали в окне ввода
        try:
            with self.passthrough():
                dlg = HotkeyDialog(self.hotkeys, self)
                accepted = dlg.exec_() == QDialog.Accepted
        finally:
            self.hotkeys.suspended = False
        if accepted:
            self.hotkeys.set_bindings(dlg.result_bindings)   # внутри вызывает apply()
        else:
            self.hotkeys.apply()
        self.refresh_labels()

    def save_pdf(self):
        with self.passthrough():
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


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)

    overlay = Overlay()
    overlay.start()
    panel = Panel(overlay)

    callbacks = {
        "toggle": panel.toggle,
        "undo": overlay.undo,
        "clear": overlay.clear,
        "dash": panel.toggle_dash,
    }
    for key, _ in TOOLS:
        callbacks["tool_" + key] = (lambda k=key: panel.select_tool(k))

    mgr = HotkeyManager(ACTIONS, callbacks, on_status=panel.show_status)
    panel.attach_hotkeys(mgr)
    app.installNativeEventFilter(mgr)
    mgr.apply()
    app.aboutToQuit.connect(mgr.unregister_all)

    panel.show()
    panel.raise_()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
