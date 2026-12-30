"""KDFP paragraph profile. IDs are the template's actual Word style IDs."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Role:
    style: str
    comments: tuple
    # Direct run properties superseded by the template. Never strip emphasis
    # from body text, mathematical runs, or named character styles.
    overrides: tuple = ("rFonts", "sz", "szCs")


HEAD = Role.overrides + ("b", "bCs", "i", "iCs", "caps", "smallCaps")
PROFILE = {
    "service": Role("Ctrl0", (27, 42, 47, 66, 74, 80, 127, 133, 143), HEAD),
    "chapter": Role("Ctrl1", (93,), HEAD),
    "subsection": Role("2Ctrl2", (98, 113), HEAD),
    "level3": Role("3Ctrl3", (), HEAD),
    "level4": Role("4Ctrl4", (), HEAD),
    "body": Role("CtrlAlt0", (68, 75, 114)),
    "figure": Role("CtrlAltR", (84, 102)),
    "caption": Role("CtrlAltT", (86, 106)),
    "bullet": Role("CtrlAlt1", ()),
    "number": Role("CtrlAlt2", (128,)),
    "header": Role("CtrlShift1", (50, 59, 87, 107), ()),
    "cell": Role("CtrlShift2", (52, 61, 88, 108), ()),
    "formula": Role("CtrlAltF", (120,), ()),
    "appendix": Role("CtrlAltP", (138,), ()),
}
BY_STYLE = {r.style: r for r in PROFILE.values()}
LEVELS = tuple(PROFILE[k].style for k in ("chapter", "subsection", "level3", "level4"))
SERVICE = ("СОДЕРЖАНИЕ", "ИНФОРМАЦИЯ ОБ ИСПОЛНИТЕЛЕ", "СПРАВКА О СООТВЕТСТВИИ",
           "ВВЕДЕНИЕ", "СПИСОК ИСПОЛЬЗУЕМЫХ МАТЕРИАЛОВ", "СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ")
REGISTERS = ("ПЕРЕЧЕНЬ ПРИЛОЖЕНИЙ", "ПЕРЕЧЕНЬ ГРАФИЧЕСКОЙ ЧАСТИ")
CAPTION = re.compile(r"^(таблица|рисунок)\s+(?:[А-ЯA-Z][.-])?\d+(?:[.-]\d+)*\s*[–—-]\s*\D", re.I)
HEADING = re.compile(r"^(\d+(?:\.\d+){1,3})\.?\s+[А-ЯЁ][^.;:!?]{2,135}$")


def explicit_heading(text):
    match = HEADING.fullmatch(text)
    if match and not re.search(r"\d{4}\s|[=<>]", text):
        return LEVELS[match[1].count(".")]


def prose(text):
    return len(re.findall(r"[А-Яа-яЁё]{2,}", text)) >= 3 and text.endswith((".", ":", ";", "!", "?"))
