from __future__ import annotations

import json
from dataclasses import dataclass, replace
from math import cos, sin, tau
from pathlib import Path
from tempfile import NamedTemporaryFile
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from weakref import WeakKeyDictionary


@dataclass(frozen=True)
class Palette:
    canvas: str
    surface: str
    text: str
    muted: str
    title: str
    header: str
    header_text: str
    header_muted: str
    border: str
    stripe: str
    hover: str
    accent: str
    accent_hover: str
    on_accent: str
    selection: str
    group: str
    done: str
    done_group: str
    done_text: str
    warning: str
    warning_text: str
    disabled: str
    disabled_text: str
    scroll: str


SCHEMES = {
    "teal": ("Бирюза", Palette(
        canvas="#EDF2F8", surface="#FFFFFF", text="#263A55", muted="#536B82",
        title="#162A45", header="#162A45", header_text="#FFFFFF", header_muted="#D0DFEE",
        border="#CCD9E7", stripe="#F2F6FB", hover="#E0EAF5", accent="#09796F",
        accent_hover="#07665E", on_accent="#FFFFFF", selection="#D5EEE9", group="#E8F5F3",
        done="#D8F3DE", done_group="#AFE3B9", done_text="#155532", warning="#FFF2D6",
        warning_text="#65400D", disabled="#DDE7EE", disabled_text="#536B82", scroll="#DBE6F1",
    )),
    "graphite": ("Графит", Palette(
        canvas="#191D25", surface="#232A35", text="#EBF0F7", muted="#B5C4D7",
        title="#F3F7FC", header="#151B25", header_text="#F3F7FC", header_muted="#B5C4D7",
        border="#536178", stripe="#2D3645", hover="#39475B", accent="#9CCDFF",
        accent_hover="#C2E0FF", on_accent="#13253A", selection="#365879", group="#2D3F53",
        done="#254638", done_group="#2C5742", done_text="#B9F2D2", warning="#503D22",
        warning_text="#FFE2A3", disabled="#313A48", disabled_text="#AAB8C8", scroll="#596C83",
    )),
    "sage": ("Шалфей", Palette(
        canvas="#EFEEE6", surface="#FFFDF8", text="#26392F", muted="#4E6558",
        title="#233B30", header="#304A3D", header_text="#FFFDF8", header_muted="#DBE6D9",
        border="#B8C6BA", stripe="#F1F4EB", hover="#E4EDDE", accent="#3C6754",
        accent_hover="#2E5242", on_accent="#FFFFFF", selection="#D9EACD", group="#E7EFE0",
        done="#DDEED8", done_group="#C8E6BE", done_text="#235234", warning="#F7EBC9",
        warning_text="#5F4416", disabled="#E3E9DF", disabled_text="#526759", scroll="#C5D3C3",
    )),
    "pickme": ("Пикми 🎀", Palette(
        canvas="#F8EAF1", surface="#FFF9FC", text="#472F42", muted="#70546A",
        title="#502747", header="#582D51", header_text="#FFF9FC", header_muted="#F3D5E6",
        border="#D7B5CA", stripe="#F9EFF5", hover="#F4DFED", accent="#813565",
        accent_hover="#6B2853", on_accent="#FFFFFF", selection="#F3D3E5", group="#F7E5F0",
        done="#DAEEDF", done_group="#C5E5D1", done_text="#30533D", warning="#FFF0D0",
        warning_text="#68430E", disabled="#F0E2EB", disabled_text="#70546A", scroll="#E3C5D7",
    )),
    "fir": ("Ёлка", Palette(
        canvas="#EDF0E6", surface="#FFFCF3", text="#263B32", muted="#52675B",
        title="#173D30", header="#103D32", header_text="#FFF9E8", header_muted="#F7D589",
        border="#B7C7B5", stripe="#F4F4E9", hover="#E5EDE1", accent="#A02E46",
        accent_hover="#85233B", on_accent="#FFFFFF", selection="#D7EBD9", group="#E4EFE1",
        done="#D7EFDD", done_group="#B8DFC4", done_text="#164D32", warning="#FDE9BE",
        warning_text="#65400E", disabled="#E3E9DF", disabled_text="#52675B", scroll="#C5D6C5",
    )),
    "fir_dark": ("Еловый праздник", Palette(
        canvas="#0C211B", surface="#142E25", text="#FFF3DC", muted="#C4D2BC",
        title="#FFF3DC", header="#142E25", header_text="#FFF3DC", header_muted="#D3DDC8",
        border="#57745E", stripe="#19392D", hover="#1C3E32", accent="#F3CE83",
        accent_hover="#FFE0A2", on_accent="#242214", selection="#385746", group="#213E33",
        done="#234A38", done_group="#295640", done_text="#A7E8BB", warning="#41351F",
        warning_text="#FFDD96", disabled="#263C32", disabled_text="#A4B9A7", scroll="#57745E",
    )),
    "frost": ("Морозное утро", Palette(
        canvas="#E8F2F6", surface="#FBFEFF", text="#17354B", muted="#405D72",
        title="#17354B", header="#133853", header_text="#F4FBFF", header_muted="#E1F3FA",
        border="#8CAEBE", stripe="#E9F4F8", hover="#E3F2F8", accent="#155E79",
        accent_hover="#104C63", on_accent="#FFFFFF", selection="#C9E5F0", group="#E0F0F6",
        done="#DAEFEA", done_group="#BDE3D9", done_text="#20694F", warning="#FFF1D2",
        warning_text="#734F10", disabled="#E2ECF4", disabled_text="#4D697D", scroll="#A6C6D5",
    )),
    "new_year_night": ("Полярная ночь", Palette(
        canvas="#11152A", surface="#1B223D", text="#F1F3FF", muted="#C6CEE8",
        title="#F6F2FF", header="#19233D", header_text="#F6F2FF", header_muted="#DADEFA",
        border="#596E9A", stripe="#232E4C", hover="#283558", accent="#B7CFFF",
        accent_hover="#D6E3FF", on_accent="#141D38", selection="#394971", group="#263552",
        done="#244B42", done_group="#285D4F", done_text="#CAF4DF", warning="#433448",
        warning_text="#F9D595", disabled="#2B3654", disabled_text="#AAB8DF", scroll="#596E9A",
    )),
}

LIGHT = replace(SCHEMES["teal"][1], canvas="#EFEFEC", surface="#FFFFFF", text="#1C1C1C",
                title="#1C1C1C", muted="#5F5F5C", header="#F6F6F4", header_text="#1C1C1C",
                header_muted="#5F5F5C", border="#C6C6C1", stripe="#F6F6F4", hover="#F3F5F8",
                accent="#1D5FA8", accent_hover="#174D8A", selection="#E6EDF6")
DARK = replace(SCHEMES["graphite"][1], canvas="#18191B", surface="#212225", text="#E6E6E3",
               title="#E6E6E3", muted="#B0B0AC", header="#26272B", header_text="#E6E6E3",
               header_muted="#B0B0AC", border="#55565E", stripe="#26272B", hover="#2A2D33",
               accent="#6AA2E0", accent_hover="#91BBED", selection="#334863")
SCHEMES.update({"system": ("Как в системе", LIGHT), "light": ("Светлая", LIGHT), "dark": ("Тёмная", DARK)})

@dataclass(frozen=True)
class IllustratedTheme:
    title: str
    palette: Palette
    wash: str
    motifs: tuple[str, str, str]


def illustrated_theme(title, motifs, *, base, wash, page, surface, stripe, text,
                      muted, accent, on_accent, border, selection):
    palette = replace(
        base, canvas=page, surface=surface, text=text, title=text, muted=muted,
        header=surface, header_text=text, header_muted=muted, border=border,
        stripe=stripe, hover=selection, accent=accent, accent_hover=accent,
        on_accent=on_accent, selection=selection, group=stripe, disabled=stripe,
        disabled_text=muted, scroll=border,
    )
    return IllustratedTheme(title, palette, wash, motifs)


# Colors and motifs from the MeiiijasFinance theme catalog, adapted to Qt color roles.
ILLUSTRATED_THEMES = {
    "new-year": illustrated_theme(
        "Новогодняя", ("🎄", "❄", "🎁"), base=SCHEMES["fir_dark"][1],
        page="#102721", surface="#17382E", stripe="#21483C", text="#FFF7E6",
        muted="#C1D6C9", accent="#FFC97A", on_accent="#3D2614", border="#3F6253",
        wash="#A73747", selection="#285643",
    ),
    "pick-me": illustrated_theme(
        "Пикми", ("🎀", "🫧", "💗"), base=LIGHT,
        page="#FBE2F1", surface="#FFF8FC", stripe="#F9E3F2", text="#47213B",
        muted="#79506D", accent="#AB2D71", on_accent="#FFFFFF", border="#DBA8C9",
        wash="#E6C1FA", selection="#F8CFE9",
    ),
    "aurora": illustrated_theme(
        "Северное сияние", ("🌙", "✨", "🌌"), base=DARK,
        page="#11182F", surface="#1B2541", stripe="#293653", text="#F2F6FF",
        muted="#BECBE7", accent="#8AEBCE", on_accent="#112D2B", border="#405274",
        wash="#427E83", selection="#273F54",
    ),
    "ocean": illustrated_theme(
        "Океан", ("🐚", "🪼", "🫧"), base=LIGHT,
        page="#D7EFF2", surface="#F4FCFD", stripe="#DDF2F4", text="#163943",
        muted="#40616B", accent="#146B81", on_accent="#FFFFFF", border="#9BC7D1",
        wash="#8CCFDF", selection="#BCE7EC",
    ),
    "matcha": illustrated_theme(
        "Матча-сад", ("🍵", "🍃", "🌿"), base=LIGHT,
        page="#E4EBD0", surface="#F8FAEE", stripe="#E8EEDB", text="#293B26",
        muted="#526349", accent="#426739", on_accent="#FFFFFF", border="#B7C7A1",
        wash="#A9C788", selection="#DBE8C6",
    ),
    "coffee": illustrated_theme(
        "Кофейня", ("☕", "🥐", "🤎"), base=LIGHT,
        page="#F0DFCE", surface="#FFF9F0", stripe="#F1E4D7", text="#402D25",
        muted="#6F5446", accent="#884D32", on_accent="#FFFFFF", border="#D3B398",
        wash="#E1B99C", selection="#EFDBC5",
    ),
    "sunset": illustrated_theme(
        "Закат в пустыне", ("🌵", "☀", "🏜"), base=DARK,
        page="#301E32", surface="#402A39", stripe="#553649", text="#FFF2E8",
        muted="#EBC7C1", accent="#FFBB91", on_accent="#412434", border="#765362",
        wash="#A45E65", selection="#664051",
    ),
    "sakura": illustrated_theme(
        "Сакура", ("🌸", "🍃", "🏮"), base=LIGHT,
        page="#F6E8E9", surface="#FFFAFA", stripe="#F9E9EB", text="#472B33",
        muted="#77515C", accent="#A23C5E", on_accent="#FFFFFF", border="#DDB3BE",
        wash="#E5A7BC", selection="#F6DDE2",
    ),
    "noir": illustrated_theme(
        "Арт-деко", ("✦", "♢", "✧"), base=DARK,
        page="#19171C", surface="#262229", stripe="#353037", text="#FFF4DF",
        muted="#D7C8B3", accent="#E9C282", on_accent="#332419", border="#625541",
        wash="#655135", selection="#453B34",
    ),
    "neon": illustrated_theme(
        "Неоновый город", ("🌃", "⚡", "💿"), base=DARK,
        page="#18142D", surface="#251D3E", stripe="#372B53", text="#FBF3FF",
        muted="#D1C3E6", accent="#E3A8FF", on_accent="#351C48", border="#604D78",
        wash="#962C7B", selection="#4A2D63",
    ),
}
SCHEMES.update({key: (theme.title, theme.palette) for key, theme in ILLUSTRATED_THEMES.items()})


HOLIDAY_EMOJI = {"fir": "🎄", "fir_dark": "🎄", "frost": "❄️", "new_year_night": "✨"}
HOLIDAY_PATTERNS = {
    "fir": (("tree", "snow", "tree", "sparkle"), ("#308769", "#E8818B", "#F8C567")),
    "fir_dark": (("tree", "snow", "tree", "sparkle"), ("#308769", "#E8818B", "#F8C567")),
    "frost": (("snow", "tree", "snow", "sparkle"), ("#478FC7", "#97C7E9", "#8B87CF")),
    "new_year_night": (("sparkle", "snow", "tree", "sparkle"), ("#F3C46D", "#B6A1F0", "#EA9FC1")),
}



@dataclass(frozen=True)
class Appearance:
    design: str = "modern"
    scheme: str = "teal"

    @property
    def modern(self):
        return self.design == "modern"

    @property
    def palette(self):
        return SCHEMES[self.scheme][1]

    @property
    def window_heading(self):
        emoji = HOLIDAY_EMOJI.get(self.scheme)
        return f"{emoji}  Оплаты по школам" if emoji else "Оплаты по школам"


def load_appearance(path: Path, *, default: Appearance = Appearance()) -> Appearance:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(data, dict):
        return default
    design = data.get("design")
    scheme = data.get("scheme")
    return Appearance(
        design if design in ("modern", "classic") else default.design,
        scheme if isinstance(scheme, str) and scheme in SCHEMES else default.scheme,
    )


def save_appearance(path: Path, appearance: Appearance):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump({"design": appearance.design, "scheme": appearance.scheme}, file)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class HolidayPattern(tk.Canvas):
    """Draw muted winter ornaments on a solid palette background."""

    def __init__(self, parent, *, header=False, **options):
        super().__init__(parent, highlightthickness=0, borderwidth=0, takefocus=False, **options)
        self.header = header
        self.appearance = Appearance()
        self.bind("<Configure>", self.redraw)

    def set_appearance(self, appearance):
        if self.appearance != appearance:
            self.appearance = appearance
            self.redraw()

    def redraw(self, _event=None):
        self.delete("all")
        appearance = self.appearance
        backdrop = appearance.palette.header if self.header else appearance.palette.surface
        self.configure(background=backdrop)
        if appearance.scheme not in HOLIDAY_PATTERNS:
            return

        shapes, tones = HOLIDAY_PATTERNS[appearance.scheme]
        width, height = self.winfo_width(), self.winfo_height()
        spacing = 44 if self.header else 68
        opacity = 0.43 if self.header else 0.23
        colors = [self.blend(backdrop, tone, opacity) for tone in tones]
        faint = self.blend(backdrop, tones[0], opacity * 0.55)
        rows = (height * 0.5,) if self.header else range(32, height - 12, 57)
        for row, y in enumerate(rows):
            offset = spacing // 2 if row % 2 else spacing // 3
            for column, x in enumerate(range(offset, width, spacing)):
                index = row * 3 + column
                size = (9, 14, 11, 12)[index % 4] if self.header else (14, 21, 17, 19)[index % 4]
                position = y + (-4, 5, 0, -6)[index % 4]
                self.draw_ornament(shapes[index % len(shapes)], x, position, size, colors[index % len(colors)])
                self.create_oval(x + 20, position - 8, x + 23, position - 5, fill=faint, outline="")

    @staticmethod
    def blend(backdrop, shade, opacity):
        channels = (
            round(int(backdrop[index:index + 2], 16) * (1 - opacity) + int(shade[index:index + 2], 16) * opacity)
            for index in (1, 3, 5)
        )
        return "#" + "".join(f"{value:02x}" for value in channels)

    def draw_ornament(self, kind, x, y, size, color):
        if kind == "tree":
            points = (
                (0, -1), (-0.46, -0.36), (-0.23, -0.36), (-0.62, 0.11), (-0.34, 0.11),
                (-0.82, 0.76), (-0.12, 0.76), (-0.12, 1), (0.12, 1), (0.12, 0.76),
                (0.82, 0.76), (0.34, 0.11), (0.62, 0.11), (0.23, -0.36), (0.46, -0.36),
            )
        elif kind == "sparkle":
            points = ((0, -0.95), (0.19, -0.19), (0.72, 0), (0.19, 0.19),
                      (0, 0.95), (-0.19, 0.19), (-0.72, 0), (-0.19, -0.19))
        else:
            for index in range(6):
                angle = tau * index / 6
                dx, dy = cos(angle), sin(angle)
                tip_x, tip_y = x + size * dx, y + size * dy
                self.create_line(x, y, tip_x, tip_y, fill=color, width=2)
                for side in (-1, 1):
                    self.create_line(tip_x, tip_y, x + size * (0.60 * dx - side * 0.25 * dy),
                                     y + size * (0.60 * dy + side * 0.25 * dx), fill=color, width=2)
            return
        coords = [coordinate for dx, dy in points for coordinate in (x + dx * size, y + dy * size)]
        self.create_polygon(coords, fill=color, outline="")


class Theme:
    """Apply Tk colors and tree tags in place alongside the shared ttk styles."""

    def __init__(self, root, appearance):
        self.appearance = appearance
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.widgets = WeakKeyDictionary()
        self.tags = WeakKeyDictionary()
        self.apply(appearance)

    def paint(self, widget, **roles):
        self.widgets.setdefault(widget, {}).update(roles)
        widget.configure(**self.colors(roles))
        return widget

    def tag(self, tree, name, **roles):
        self.tags.setdefault(tree, {})[name] = roles
        tree.tag_configure(name, **self.colors(roles))

    def colors(self, roles):
        palette = self.appearance.palette
        return {option: getattr(palette, role) for option, role in roles.items()}

    def apply(self, appearance):
        self.appearance = appearance
        self.configure_styles()
        for widget, roles in list(self.widgets.items()):
            if widget.winfo_exists():
                widget.configure(**self.colors(roles))
        for tree, tags in list(self.tags.items()):
            if tree.winfo_exists():
                for name, roles in tags.items():
                    tree.tag_configure(name, **self.colors(roles))

    def configure_styles(self):
        p = self.appearance.palette
        modern = self.appearance.modern
        style = self.style
        style.configure(".", font=("Segoe UI", 10), foreground=p.text, background=p.surface,
                        darkcolor=p.border, lightcolor=p.border, troughcolor=p.canvas,
                        bordercolor=p.border, focuscolor=p.accent, selectbackground=p.selection,
                        selectforeground=p.title)
        style.configure("TButton", background=p.stripe)
        self.configure_density()
        style.map("TButton", background=[("disabled", p.disabled), ("pressed", p.selection), ("active", p.hover)],
                  foreground=[("disabled", p.disabled_text)])
        style.configure("Accent.TButton", font=("Segoe UI Semibold", 10), background=p.accent,
                        foreground=p.on_accent, bordercolor=p.accent, focuscolor=p.on_accent)
        style.map("Accent.TButton",
                  background=[("disabled", p.disabled), ("pressed", p.accent_hover), ("active", p.accent_hover)],
                  foreground=[("disabled", p.disabled_text), ("!disabled", p.on_accent)])
        style.configure("Header.TButton", padding=(10, 4))
        style.configure("Mode.Header.TButton", padding=(9, 4), width=0)
        style.configure("ModeActive.Accent.TButton", padding=(9, 4), width=0)
        style.map("ModeActive.Accent.TButton",
                  background=[("disabled", p.accent), ("pressed", p.accent_hover), ("active", p.accent_hover)],
                  foreground=[("disabled", p.on_accent), ("!disabled", p.on_accent)])
        style.configure("Warning.TButton", background=p.warning, foreground=p.warning_text,
                        bordercolor=p.warning, focuscolor=p.warning_text, anchor="w")
        style.map("Warning.TButton", background=[("active", p.warning)], foreground=[("active", p.warning_text)])
        style.configure("TEntry", fieldbackground=p.surface, insertcolor=p.text)
        style.map("TEntry", fieldbackground=[("disabled", p.disabled)],
                  bordercolor=[("focus", p.accent)])
        style.configure("Treeview", borderwidth=0, background=p.surface,
                        fieldbackground=p.surface, foreground=p.text)
        style.configure("Treeview.Heading", font=("Segoe UI Semibold", 10),
                        background=p.stripe, bordercolor=p.stripe)
        style.map("Treeview.Heading", background=[("active", p.hover)])
        style.map("Treeview", background=[("selected", p.selection)],
                  foreground=[("selected", p.title)])
        for orient in ("Vertical", "Horizontal"):
            style.configure(f"{orient}.TScrollbar", background=p.scroll, bordercolor=p.surface,
                            arrowcolor=p.text)
            style.map(f"{orient}.TScrollbar", background=[("active", p.hover)])
        style.configure("TPanedwindow", background=p.canvas)
        style.configure("TNotebook", background=p.surface, bordercolor=p.border)
        style.configure("TNotebook.Tab", padding=(10, 3) if modern else (6, 2), background=p.stripe)
        style.map("TNotebook.Tab", background=[("selected", p.selection), ("active", p.hover)],
                  foreground=[("selected", p.title)])
        style.configure("TRadiobutton", background=p.surface, foreground=p.text,
                        indicatorcolor=p.surface)
        style.map("TRadiobutton", background=[("active", p.hover)],
                  indicatorcolor=[("selected", p.accent), ("!selected", p.surface)])

    def configure_density(self, compact_classic=False):
        compact = self.appearance.modern or compact_classic
        self.style.configure("TButton", padding=(8, 3) if compact else (12, 8), width=0 if compact else -11)
        self.style.configure("TEntry", padding=(6, 4) if compact else (7, 7))
        self.style.configure("Treeview", rowheight=22 if compact_classic else 27)
        self.style.configure("Treeview.Heading", padding=(7, 3 if compact else 6))


class AppearanceDialog(simpledialog.Dialog):
    def __init__(self, parent, theme, apply):
        self.theme = theme
        self.save = apply
        self.design = tk.StringVar(parent, value=theme.appearance.design)
        self.scheme = tk.StringVar(parent, value=theme.appearance.scheme)
        super().__init__(parent, "Настройки")

    def body(self, frame):
        self.theme.paint(self, background="surface")
        self.theme.paint(frame, background="surface")
        content = ttk.Frame(frame, padding=(12, 8))
        content.pack(fill="both", expand=True)
        ttk.Label(content, text="Оформление", font=("Segoe UI Semibold", 16)).pack(anchor="w")
        ttk.Label(content, text="Дизайн").pack(anchor="w", pady=(12, 4))
        designs = ttk.Frame(content)
        designs.pack(fill="x")
        first = None
        for value, label in (("modern", "Новый"), ("classic", "Классический")):
            button = ttk.Radiobutton(designs, text=label, value=value,
                                     variable=self.design, command=self.preview)
            button.pack(side="left", padx=(0, 14))
            if first is None:
                first = button
        standard = [key for key in SCHEMES if key not in HOLIDAY_EMOJI]
        self.add_schemes(content, "Цветовая схема", standard)
        self.add_schemes(content, "Новогодние темы", HOLIDAY_EMOJI)
        ttk.Label(content, text="Предпросмотр").pack(anchor="w", pady=(12, 4))
        self.sample = tk.Frame(content, padx=10, pady=10, highlightthickness=1)
        self.sample.pack(fill="x")
        self.sample_heading = tk.Label(self.sample, anchor="w", padx=8, pady=5, font=("Segoe UI Semibold", 10))
        self.sample_heading.pack(fill="x", pady=(0, 8))
        self.sample_pattern = HolidayPattern(self.sample, header=True, width=100, height=30)
        self.sample_button = tk.Label(self.sample, text="Скопировать должников",
                                      font=("Segoe UI Semibold", 10))
        self.sample_button.pack(anchor="w")
        self.sample_row = tk.Label(self.sample, text="1 Б   ·   8 оплат", anchor="w", padx=8, pady=4)
        self.sample_row.pack(fill="x", pady=(8, 4))
        self.sample_warning = tk.Label(self.sample, text="Требуется проверка   ·   1 оплата",
                                       anchor="w", padx=8, pady=4)
        self.sample_warning.pack(fill="x")
        self.preview()
        return first

    def add_schemes(self, content, title, keys):
        ttk.Label(content, text=title).pack(anchor="w", pady=(12, 4))
        choices = ttk.Frame(content)
        choices.pack(fill="x")
        for index, key in enumerate(keys):
            label = SCHEMES[key][0]
            if emoji := HOLIDAY_EMOJI.get(key):
                label = f"{emoji}  {label}"
            ttk.Radiobutton(choices, text=label, value=key, variable=self.scheme,
                            command=self.preview).grid(row=index // 2, column=index % 2, sticky="w",
                                                       padx=(0, 18), pady=2)

    def preview(self):
        appearance = Appearance(self.design.get(), self.scheme.get())
        palette = appearance.palette
        modern = appearance.modern
        self.sample.configure(bg=palette.surface, highlightbackground=palette.border)
        self.sample_heading.configure(text=appearance.window_heading, bg=palette.header, fg=palette.header_text)
        if appearance.scheme in HOLIDAY_PATTERNS:
            self.sample_pattern.set_appearance(appearance)
            self.sample_pattern.pack(fill="x", before=self.sample_button, pady=(0, 8))
        else:
            self.sample_pattern.pack_forget()
        self.sample_button.configure(bg=palette.accent if modern else palette.stripe,
                                     fg=palette.on_accent if modern else palette.text,
                                     padx=9 if modern else 12, pady=5 if modern else 8)
        self.sample_row.configure(bg=palette.selection, fg=palette.title)
        self.sample_warning.configure(bg=palette.warning, fg=palette.warning_text)

    def buttonbox(self):
        bar = ttk.Frame(self, padding=(16, 0, 16, 12))
        bar.pack(fill="x")
        ttk.Button(bar, text="Отмена", command=self.cancel).pack(side="right")
        ttk.Button(bar, text="Применить", style="Accent.TButton", command=self.ok).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", self.cancel)

    def validate(self):
        try:
            self.save(Appearance(self.design.get(), self.scheme.get()))
        except OSError:
            messagebox.showerror("Настройки", "Не удалось сохранить оформление. Проверьте доступ к папке профиля.",
                                 parent=self)
            return False
        return True
