from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile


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
    warning: str
    warning_text: str
    disabled: str
    disabled_text: str


SCHEMES = {
    "teal": ("Бирюза", Palette(
        canvas="#EDF2F8", surface="#FFFFFF", text="#263A55", muted="#536B82",
        title="#162A45", header="#162A45", header_text="#FFFFFF", header_muted="#D0DFEE",
        border="#CCD9E7", stripe="#F2F6FB", hover="#E0EAF5", accent="#09796F",
        accent_hover="#07665E", on_accent="#FFFFFF", selection="#D5EEE9",
        warning="#FFF2D6",
        warning_text="#65400D", disabled="#DDE7EE", disabled_text="#536B82",
    )),
    "graphite": ("Графит", Palette(
        canvas="#191D25", surface="#232A35", text="#EBF0F7", muted="#B5C4D7",
        title="#F3F7FC", header="#151B25", header_text="#F3F7FC", header_muted="#B5C4D7",
        border="#536178", stripe="#2D3645", hover="#39475B", accent="#9CCDFF",
        accent_hover="#C2E0FF", on_accent="#13253A", selection="#365879",
        warning="#503D22",
        warning_text="#FFE2A3", disabled="#313A48", disabled_text="#AAB8C8",
    )),
    "sage": ("Шалфей", Palette(
        canvas="#EFEEE6", surface="#FFFDF8", text="#26392F", muted="#4E6558",
        title="#233B30", header="#304A3D", header_text="#FFFDF8", header_muted="#DBE6D9",
        border="#B8C6BA", stripe="#F1F4EB", hover="#E4EDDE", accent="#3C6754",
        accent_hover="#2E5242", on_accent="#FFFFFF", selection="#D9EACD",
        warning="#F7EBC9",
        warning_text="#5F4416", disabled="#E3E9DF", disabled_text="#526759",
    )),
    "pickme": ("Пикми 🎀", Palette(
        canvas="#F8EAF1", surface="#FFF9FC", text="#472F42", muted="#70546A",
        title="#502747", header="#582D51", header_text="#FFF9FC", header_muted="#F3D5E6",
        border="#D7B5CA", stripe="#F9EFF5", hover="#F4DFED", accent="#813565",
        accent_hover="#6B2853", on_accent="#FFFFFF", selection="#F3D3E5",
        warning="#FFF0D0",
        warning_text="#68430E", disabled="#F0E2EB", disabled_text="#70546A",
    )),
    "fir": ("Ёлка", Palette(
        canvas="#EDF0E6", surface="#FFFCF3", text="#263B32", muted="#52675B",
        title="#173D30", header="#103D32", header_text="#FFF9E8", header_muted="#F7D589",
        border="#B7C7B5", stripe="#F4F4E9", hover="#E5EDE1", accent="#A02E46",
        accent_hover="#85233B", on_accent="#FFFFFF", selection="#D7EBD9",
        warning="#FDE9BE",
        warning_text="#65400E", disabled="#E3E9DF", disabled_text="#52675B",
    )),
    "fir_dark": ("Еловый праздник", Palette(
        canvas="#0C211B", surface="#142E25", text="#FFF3DC", muted="#C4D2BC",
        title="#FFF3DC", header="#142E25", header_text="#FFF3DC", header_muted="#D3DDC8",
        border="#57745E", stripe="#19392D", hover="#1C3E32", accent="#F3CE83",
        accent_hover="#FFE0A2", on_accent="#242214", selection="#385746",
        warning="#41351F",
        warning_text="#FFDD96", disabled="#263C32", disabled_text="#A4B9A7",
    )),
    "frost": ("Морозное утро", Palette(
        canvas="#E8F2F6", surface="#FBFEFF", text="#17354B", muted="#405D72",
        title="#17354B", header="#133853", header_text="#F4FBFF", header_muted="#E1F3FA",
        border="#8CAEBE", stripe="#E9F4F8", hover="#E3F2F8", accent="#155E79",
        accent_hover="#104C63", on_accent="#FFFFFF", selection="#C9E5F0",
        warning="#FFF1D2",
        warning_text="#734F10", disabled="#E2ECF4", disabled_text="#4D697D",
    )),
    "new_year_night": ("Полярная ночь", Palette(
        canvas="#11152A", surface="#1B223D", text="#F1F3FF", muted="#C6CEE8",
        title="#F6F2FF", header="#19233D", header_text="#F6F2FF", header_muted="#DADEFA",
        border="#596E9A", stripe="#232E4C", hover="#283558", accent="#B7CFFF",
        accent_hover="#D6E3FF", on_accent="#141D38", selection="#394971",
        warning="#433448",
        warning_text="#F9D595", disabled="#2B3654", disabled_text="#AAB8DF",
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
                      muted, accent, on_accent, border, selection, accent_hover=None):
    palette = replace(
        base, canvas=page, surface=surface, text=text, title=text, muted=muted,
        header=surface, header_text=text, header_muted=muted, border=border,
        stripe=stripe, hover=selection, accent=accent, accent_hover=accent_hover or accent,
        on_accent=on_accent, selection=selection, disabled=stripe,
        disabled_text=muted,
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
    "banana": illustrated_theme(
        "Банан 🍌", ("🍌", "✨", "🌿"), base=replace(
            DARK, warning="#584422", warning_text="#FFDE99",
        ),
        page="#1B1811", surface="#272217", stripe="#332A1B", text="#FFF4D6",
        muted="#D2C29C", accent="#FFD36A", accent_hover="#FFE293", on_accent="#2B1E08",
        border="#6D572E", wash="#82602B", selection="#514024",
    ),
}
SCHEMES.update({key: (theme.title, theme.palette) for key, theme in ILLUSTRATED_THEMES.items()})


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
