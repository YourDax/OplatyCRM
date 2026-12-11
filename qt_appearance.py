from collections import deque
from math import cos, sin, tau
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QMovie, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRadialGradient, QRegion
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QTreeView, QVBoxLayout, QWidget

from appearance import HOLIDAY_PATTERNS, ILLUSTRATED_THEMES, SCHEMES, IllustratedTheme


BANANA_GIF = Path(__file__).with_name("assets") / "banana-loop.gif"
# Position, relative size and frame delay for each dancer.
BANANA_SPRITES = (
    (.09, .17, .85, 0), (.32, .21, 1.00, 13), (.59, .14, .75, 6), (.88, .22, 1.02, 19),
    (.20, .52, 1.06, 19), (.44, .48, .82, 6), (.70, .52, 1.02, 13), (.96, .54, .77, 0),
    (.08, .85, .79, 6), (.35, .81, .89, 0), (.62, .83, 1.05, 19), (.88, .88, .81, 13),
)


TREE = (
    (0, -1), (-0.46, -0.36), (-0.23, -0.36), (-0.62, 0.11), (-0.34, 0.11),
    (-0.82, 0.76), (-0.12, 0.76), (-0.12, 1), (0.12, 1), (0.12, 0.76),
    (0.82, 0.76), (0.34, 0.11), (0.62, 0.11), (0.23, -0.36), (0.46, -0.36),
)
SPARKLE = ((0, -0.95), (0.19, -0.19), (0.72, 0), (0.19, 0.19),
           (0, 0.95), (-0.19, 0.19), (-0.72, 0), (-0.19, -0.19))
FESTIVE_COLORS = {
    "fir": ("#274D38", "#C5964E", "#A02E46"),
    "fir_dark": ("#29523C", "#F3CE83", "#D56F78"),
    "new_year_night": ("#43396C", "#B7D5FF", "#D7ADF7"),
    "frost": ("#21617A", "#D3F0FF", "#A2DACB"),
}

WINTER_WORKSPACE_MOTIFS = {
    "fir": ("🎄", "❄", "🎁"),
    "fir_dark": ("🎄", "❄", "🎁"),
    "frost": ("❄", "✧", "❅"),
    "new_year_night": ("✨", "❄", "🌙"),
}
WORKSPACE_THEMES = {
    **ILLUSTRATED_THEMES,
    **{scheme: IllustratedTheme(*SCHEMES[scheme], FESTIVE_COLORS[scheme][2], motifs)
       for scheme, motifs in WINTER_WORKSPACE_MOTIFS.items()},
}


def paint_theme_art(paint, bounds, theme, *, header=False):
    palette = theme.palette
    paint.save()
    paint.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint.setClipRect(bounds, Qt.ClipOperation.IntersectClip)
    gradient = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
    gradient.setColorAt(0, QColor(palette.surface))
    gradient.setColorAt(.5, QColor(palette.surface if header else palette.stripe))
    wash = QColor(theme.wash)
    wash.setAlphaF(.17 if header else .65)
    gradient.setColorAt(1, wash)
    if not header:
        paint.fillRect(bounds, QColor(palette.canvas))
    paint.fillRect(bounds, gradient)

    # Keep the text area of the header and the centre of the upload banner quiet.
    if header:
        positions = ((.56, .42, 26), (.79, .76, 19), (.96, .24, 23))
    else:
        positions = ((.18, .42, 37), (.80, .35, 29), (.89, .73, 21))
    paint.setOpacity(.14 if header else .40)
    paint.setPen(QColor(palette.accent))
    for motif, (x, y, size) in zip(theme.motifs, positions):
        draw_motif(paint, bounds.left() + bounds.width() * x, bounds.top() + bounds.height() * y, size, motif)
    paint.restore()


def draw_motif(paint, x, y, size, motif):
    font = QFont("Segoe UI Emoji")
    font.setPixelSize(size)
    paint.setFont(font)
    area = QRectF(x - size, y - size, 2 * size, 2 * size)
    paint.drawText(area, Qt.AlignmentFlag.AlignCenter, motif)


def dotted_background(paint, width, height, color, spacing, *, petals=False):
    paint.setPen(Qt.PenStyle.NoPen)
    paint.setBrush(color)
    for row, y in enumerate(range(8, height, spacing)):
        for column, x in enumerate(range(8 + (row % 2) * (spacing // 2), width, spacing)):
            radius = (1.3, 2.5, 1.8)[(row * 2 + column) % 3]
            paint.drawEllipse(QPointF(x, y), radius * (2 if petals else 1), radius)


def glow(paint, bounds, center, radius, color, opacity):
    edge = QColor(color)
    edge.setAlpha(0)
    color = QColor(color)
    color.setAlphaF(opacity)
    gradient = QRadialGradient(center, radius)
    gradient.setColorAt(0, color)
    gradient.setColorAt(1, edge)
    paint.fillRect(bounds, gradient)


def paint_workspace(paint, width, height, scheme, *, show_motifs=True):
    theme = WORKSPACE_THEMES[scheme]
    palette = theme.palette
    bounds = QRectF(0, 0, width, height)
    paint.setRenderHint(QPainter.RenderHint.Antialiasing)

    background = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
    background.setColorAt(0, QColor(palette.selection))
    background.setColorAt(.55, QColor(palette.canvas))
    background.setColorAt(1, QColor(palette.stripe))
    paint.fillRect(bounds, background)
    glow(paint, bounds, QPointF(.88 * width, .16 * height), .67 * width, theme.wash, .58)
    glow(paint, bounds, QPointF(.02 * width, .82 * height), .44 * width, palette.accent, .20)

    ink = QColor(palette.accent)
    ink.setAlphaF(.24)
    paint.setPen(QPen(ink, 1.2))
    paint.setBrush(Qt.BrushStyle.NoBrush)
    if scheme in ("new-year", "aurora", "sakura") or scheme in WINTER_WORKSPACE_MOTIFS:
        dotted_background(paint, width, height, ink, 27, petals=scheme == "sakura")
    elif scheme == "banana":
        dotted_background(paint, width, height, ink, 42)
        if show_motifs:
            paint.setOpacity(.32)
            for motif, (x, y, size) in zip(theme.motifs, ((.16, .32, 24), (.52, .69, 24), (.81, .39, 26))):
                draw_motif(paint, width * x, height * y, size, motif)
            paint.setOpacity(1)
    elif scheme in ("pick-me", "matcha", "noir"):
        reach = height if scheme == "matcha" else 2 * height // 3
        step = 18 if scheme == "noir" else 26
        for x in range(-reach, width + reach, step):
            paint.drawLine(QPointF(x, 0), QPointF(x + reach, height))
            if scheme == "noir":
                paint.drawLine(QPointF(x, 0), QPointF(x - reach, height))
    elif scheme in ("ocean", "coffee"):
        center = QPointF(.84 * width, -.12 * height) if scheme == "ocean" else QPointF(.12 * width, .8 * height)
        for radius in range(24, width + height // 2, 28 if scheme == "ocean" else 46):
            paint.drawEllipse(center, radius, radius * (.62 if scheme == "ocean" else .91))
    elif scheme == "neon":
        for x in range(0, width, 27):
            paint.drawLine(x, 0, x, height)
        for y in range(0, height, 27):
            paint.drawLine(0, y, width, y)

    if scheme in ("aurora", "new_year_night"):
        for displacement, opacity in ((0, .20), (17, .12), (33, .07)):
            ribbon = QPainterPath(QPointF(0, .68 * height + displacement))
            ribbon.cubicTo(.35 * width, .17 * height + displacement,
                           .64 * width, .71 * height + displacement, width, .18 * height + displacement)
            tint = QColor(palette.accent)
            tint.setAlphaF(opacity)
            paint.strokePath(ribbon, QPen(tint, 13))
    elif scheme == "sunset":
        glow(paint, bounds, QPointF(.77 * width, .28 * height), .28 * height, palette.accent, .7)
        paint.setPen(Qt.PenStyle.NoPen)
        paint.setBrush(ink)
        paint.drawEllipse(QPointF(.61 * width, 1.24 * height), .72 * width, .59 * height)

    if not show_motifs or scheme == "banana":
        return
    paint.setOpacity(.64)
    paint.setPen(QColor(palette.accent))
    size = min(112, max(54, height // 6))
    for motif, (x, y, factor) in zip(theme.motifs, ((.963, .18, 1), (.036, .47, .77), (.955, .89, .93))):
        draw_motif(paint, width * x, height * y, round(size * factor), motif)


class ThemeWorkspace(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("themeWorkspace")
        self.scheme = None
        self.backdrop = None
        self.backdrop_key = None
        self.banana_movie = None
        self.banana_frames = deque(maxlen=1 + max(delay for _, _, _, delay in BANANA_SPRITES))

    def set_scheme(self, scheme):
        if self.scheme != scheme:
            self.scheme = scheme
            self.backdrop = self.backdrop_key = None
            if self.banana_movie is not None:
                self.banana_movie.stop()
                self.banana_movie.deleteLater()
                self.banana_movie = None
                self.banana_frames.clear()
            if scheme == "banana":
                self.banana_movie = QMovie(str(BANANA_GIF), parent=self)
                self.banana_movie.frameChanged.connect(self.update_banana)
                if self.isVisible() and self.banana_movie.isValid():
                    self.banana_movie.start()
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self.banana_movie is not None and self.banana_movie.isValid():
            if self.banana_movie.state() == QMovie.MovieState.Paused:
                self.banana_movie.setPaused(False)
            else:
                self.banana_movie.start()

    def hideEvent(self, event):
        if self.banana_movie is not None:
            self.banana_movie.setPaused(True)
        super().hideEvent(event)

    def banana_sprites(self):
        size = min(self.width() / 7, self.height() * .28, 180)
        for x, y, scale, delay in BANANA_SPRITES:
            height = size * scale
            width = height * 144 / 218
            yield QRectF(self.width() * x - width / 2, self.height() * y - height / 2,
                         width, height), delay

    def update_banana(self):
        frame = self.banana_movie.currentPixmap()
        if frame.isNull():
            return
        self.banana_frames.appendleft(frame)
        dirty = QRegion()
        for bounds, _ in self.banana_sprites():
            dirty += QRegion(bounds.toAlignedRect())
        self.update(dirty)

    def paint_bananas(self, paint):
        paint.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        paint.setOpacity(.62)
        for bounds, delay in self.banana_sprites():
            frame = self.banana_frames[min(delay, len(self.banana_frames) - 1)]
            paint.drawPixmap(bounds, frame, QRectF(frame.rect()))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.scheme is None or self.size().isEmpty():
            return
        scale = self.devicePixelRatioF()
        width, height = self.width(), self.height()
        key = (width, height, scale)
        if self.backdrop_key != key:
            self.backdrop = QPixmap(round(width * scale), round(height * scale))
            self.backdrop.setDevicePixelRatio(scale)
            self.backdrop.fill(QColor(WORKSPACE_THEMES[self.scheme].palette.canvas))
            with QPainter(self.backdrop) as paint:
                paint_workspace(paint, width, height, self.scheme)
            self.backdrop_key = key
        with QPainter(self) as paint:
            paint.drawPixmap(0, 0, self.backdrop)
            if self.banana_frames:
                self.paint_bananas(paint)



THEME_PREVIEW_SIZE = QSize(120, 58)


def theme_preview_icon(scheme, scale):
    theme = ILLUSTRATED_THEMES[scheme]
    width, height = THEME_PREVIEW_SIZE.width(), THEME_PREVIEW_SIZE.height()
    pixmap = QPixmap(round(width * scale), round(height * scale))
    pixmap.setDevicePixelRatio(scale)
    palette = theme.palette
    pixmap.fill(QColor(palette.canvas))
    with QPainter(pixmap) as paint:
        paint_workspace(paint, width, height, scheme, show_motifs=False)
        paint.setPen(Qt.PenStyle.NoPen)
        paint.setBrush(QColor(palette.surface))
        paint.drawRoundedRect(QRectF(8, 8, 55, 42), 5, 5)
        paint.setBrush(QColor(palette.accent))
        paint.drawRoundedRect(QRectF(14, 15, 29, 4), 2, 2)
        paint.setBrush(QColor(palette.stripe))
        for y in (24, 34):
            paint.drawRoundedRect(QRectF(14, y, 42, 7), 2, 2)
        paint.setPen(QColor(palette.accent))
        banana = QPixmap(str(BANANA_GIF)) if scheme == "banana" else QPixmap()
        if banana.isNull():
            draw_motif(paint, 87, 28, 31, theme.motifs[0])
        else:
            paint.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            paint.setOpacity(.54)
            paint.drawPixmap(QRectF(64, 15, 23, 35), banana, QRectF(banana.rect()))
            paint.setOpacity(1)
            paint.drawPixmap(QRectF(83, 4, 30, 45), banana, QRectF(banana.rect()))
        draw_motif(paint, 105, 41, 17, theme.motifs[1])
    return QIcon(pixmap)


def paint_banner(paint, rect, appearance, *, focused=False, startup=False):
    palette = appearance.palette
    festive = FESTIVE_COLORS.get(appearance.scheme)
    paint.setRenderHint(QPainter.RenderHint.Antialiasing)
    bounds = QRectF(rect).adjusted(1, 1, -1, -1)
    frame = QPainterPath()
    frame.addRoundedRect(bounds, 9, 9)
    gradient = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
    dark_banner = startup or (festive and appearance.scheme != "fir")
    gradient.setColorAt(0, QColor(palette.header if dark_banner else palette.surface))
    gradient.setColorAt(1, QColor(festive[0] if festive and dark_banner else
                                 palette.header if startup else palette.stripe))
    paint.fillPath(frame, gradient)
    theme = ILLUSTRATED_THEMES.get(appearance.scheme)
    if theme:
        paint.save()
        paint.setClipPath(frame)
        paint_theme_art(paint, bounds, theme, header=startup)
        paint.restore()
    paint.setPen(QPen(QColor(festive[1] if focused and festive else
                             palette.accent if focused else palette.border), 2 if focused else 1))
    paint.drawPath(frame)
    if not festive:
        return
    paint.save()
    paint.setClipPath(frame)
    width, height = bounds.width(), bounds.height()
    positions = ((.85, .27, 8), (.92, .56, 5)) if startup else (
        (.13, .36, 12), (.21, .64, 5), (.80, .28, 5), (.87, .60, 10))
    for index, (x, y, radius) in enumerate(positions):
        cx, cy = bounds.left() + width * x, bounds.top() + height * y
        color = QColor(festive[1 + index % 2])
        color.setAlphaF(.75)
        if appearance.scheme == "frost":
            paint.setPen(QPen(color, 1.4))
            for arm in range(3):
                dx, dy = radius * cos(arm * tau / 6), radius * sin(arm * tau / 6)
                paint.drawLine(QPointF(cx - dx, cy - dy), QPointF(cx + dx, cy + dy))
        else:
            paint.setPen(Qt.PenStyle.NoPen)
            paint.setBrush(color)
            paint.drawPolygon(QPolygonF([QPointF(cx + dx * radius, cy + dy * radius) for dx, dy in SPARKLE]))
    paint.restore()


class UploadBanner(QPushButton):
    prompt = "Перетащите сюда выгрузку оплат .xlsx"

    def __init__(self):
        super().__init__(self.prompt)
        self.setObjectName("uploadBanner")
        self.setAccessibleName("Загрузить выгрузку оплат Excel")
        self.setAccessibleDescription(self.prompt + " или нажмите, чтобы выбрать файл")
        self.setFixedHeight(132)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.appearance = None
        self.dragging = False

    def set_appearance(self, appearance):
        self.appearance = appearance
        self.update()

    def paintEvent(self, event):
        if self.appearance is None:
            super().paintEvent(event)
            return
        with QPainter(self) as paint:
            paint_banner(paint, self.rect(), self.appearance,
                         focused=self.isEnabled() and (self.dragging or self.hasFocus() or self.underMouse()))
            palette = self.appearance.palette
            dark_banner = self.appearance.scheme in FESTIVE_COLORS and self.appearance.scheme != "fir"
            paint.setPen(QColor(palette.header_text if dark_banner else palette.title))
            paint.setFont(QFont("Segoe UI", 15, QFont.Weight.DemiBold))
            title = self.prompt if self.isEnabled() else "Читаю Excel…"
            center = self.height() / 2
            paint.drawText(QRectF(0, center - 25, self.width(), 32), Qt.AlignmentFlag.AlignCenter, title)
            if self.isEnabled():
                paint.setPen(QColor(palette.header_muted if dark_banner else palette.muted))
                paint.setFont(QFont("Segoe UI", 10))
                paint.drawText(QRectF(0, center + 7, self.width(), 28), Qt.AlignmentFlag.AlignCenter,
                               "или нажмите, чтобы выбрать файл")


class StartupSplash(QDialog):
    def __init__(self, appearance, icon):
        super().__init__(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        self.appearance = appearance
        self.setWindowTitle("Оплаты по школам")
        self.setFixedSize(460, 172)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(25, 16, 25, 16)
        layout.setSpacing(18)
        badge = QLabel()
        badge.setPixmap(icon.pixmap(62, 62))
        layout.addWidget(badge)
        copy = QVBoxLayout()
        copy.setSpacing(2)
        copy.addStretch()
        palette = appearance.palette
        title = QLabel("Оплаты по школам")
        title.setFont(QFont("Segoe UI", 18, QFont.Weight.DemiBold))
        title.setStyleSheet(f"color: {palette.header_text}")
        copy.addWidget(title)
        subtitle = QLabel("Ежедневная сверка оплат из Excel")
        subtitle.setStyleSheet(f"color: {palette.header_muted}")
        copy.addWidget(subtitle)
        copy.addSpacing(9)
        self.status = QLabel("Проверяю обновления…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color: {palette.header_muted}")
        copy.addWidget(self.status)
        self.skip_update = QPushButton("Открыть текущую версию")
        copy.addWidget(self.skip_update, alignment=Qt.AlignmentFlag.AlignLeft)
        copy.addStretch()
        layout.addLayout(copy, 1)

    def paintEvent(self, event):
        with QPainter(self) as paint:
            paint_banner(paint, self.rect(), self.appearance, startup=True)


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
    opacity = 0.18 if header else 0.13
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
        if self.appearance is None:
            return
        theme = ILLUSTRATED_THEMES.get(self.appearance.scheme)
        if theme:
            with QPainter(self) as paint:
                paint_theme_art(paint, QRectF(self.rect()), theme, header=True)
        else:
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
