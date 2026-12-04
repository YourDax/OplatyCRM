from math import cos, sin, tau

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QFrame, QTreeView

from appearance import HOLIDAY_PATTERNS


TREE = (
    (0, -1), (-0.46, -0.36), (-0.23, -0.36), (-0.62, 0.11), (-0.34, 0.11),
    (-0.82, 0.76), (-0.12, 0.76), (-0.12, 1), (0.12, 1), (0.12, 0.76),
    (0.82, 0.76), (0.34, 0.11), (0.62, 0.11), (0.23, -0.36), (0.46, -0.36),
)
SPARKLE = ((0, -0.95), (0.19, -0.19), (0.72, 0), (0.19, 0.19),
           (0, 0.95), (-0.19, 0.19), (-0.72, 0), (-0.19, -0.19))


def pattern_tile(appearance, *, header, scale):
    if appearance.scheme not in HOLIDAY_PATTERNS:
        return None
    shapes, tones = HOLIDAY_PATTERNS[appearance.scheme]
    spacing, height = (44, 44) if header else (68, 228)
    width = spacing * 12
    tile = QPixmap(round(width * scale), round(height * scale))
    tile.setDevicePixelRatio(scale)
    tile.fill(Qt.GlobalColor.transparent)
    paint = QPainter(tile)
    paint.setRenderHint(QPainter.RenderHint.Antialiasing)
    opacity = 0.43 if header else 0.23
    for row in range(1 if header else 4):
        offset = spacing // 2 if row % 2 else spacing // 3
        for column in range(12):
            index = row * 3 + column
            size = ((9, 14, 11, 12) if header else (14, 21, 17, 19))[index % 4]
            x = offset + spacing * column
            y = (height / 2 if header else 32 + row * 57) + (-4, 5, 0, -6)[index % 4]
            color = QColor(tones[index % len(tones)])
            color.setAlphaF(opacity)
            kind = shapes[index % len(shapes)]
            if kind == "snow":
                paint.setPen(QPen(color, 2))
                for arm in range(6):
                    angle = arm * tau / 6
                    dx, dy = cos(angle), sin(angle)
                    tip = QPointF(x + size * dx, y + size * dy)
                    paint.drawLine(QPointF(x, y), tip)
                    for side in (-1, 1):
                        paint.drawLine(tip, QPointF(x + size * (0.60 * dx - side * 0.25 * dy),
                                                    y + size * (0.60 * dy + side * 0.25 * dx)))
            else:
                points = TREE if kind == "tree" else SPARKLE
                paint.setPen(Qt.PenStyle.NoPen)
                paint.setBrush(color)
                paint.drawPolygon(QPolygonF([QPointF(x + dx * size, y + dy * size) for dx, dy in points]))
            faint = QColor(tones[0])
            faint.setAlphaF(opacity * 0.55)
            paint.setPen(Qt.PenStyle.NoPen)
            paint.setBrush(faint)
            paint.drawEllipse(QPointF(x + 21.5, y - 6.5), 1.5, 1.5)
    paint.end()
    return tile


class HolidayBackground:
    appearance = None
    cache_key = None
    tile = None

    def set_appearance(self, appearance):
        self.appearance = appearance
        self.update()
        if isinstance(self, QTreeView):
            self.viewport().update()

    def draw_pattern(self, widget, rect, *, header):
        if self.appearance is None or self.appearance.scheme not in HOLIDAY_PATTERNS:
            return
        scale = widget.devicePixelRatioF()
        key = self.appearance.scheme, scale
        if key != self.cache_key:
            self.tile = pattern_tile(self.appearance, header=header, scale=scale)
            self.cache_key = key
        paint = QPainter(widget)
        if header:
            height = round(self.tile.deviceIndependentSize().height())
            rect.setTop((widget.height() - height) // 2)
            rect.setHeight(height)
        paint.drawTiledPixmap(rect, self.tile)
        paint.end()


class HolidayHeader(QFrame, HolidayBackground):
    def paintEvent(self, event):
        super().paintEvent(event)
        self.draw_pattern(self, self.rect(), header=True)


class SchoolsTree(QTreeView, HolidayBackground):
    progress_requested = Signal(object)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space and self.currentIndex().isValid():
            if not event.isAutoRepeat():
                self.progress_requested.emit(self.currentIndex().siblingAtColumn(2))
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.model() is not None and not self.model().rowCount():
            viewport = self.viewport()
            rect = viewport.rect()
            rect.adjust(rect.width() // 10, int(rect.height() * 0.30),
                        -(rect.width() // 10), -int(rect.height() * 0.15))
            self.draw_pattern(viewport, rect, header=False)
