"""Recognise a natural end of prose or a list before a new KDFP section."""
import re

import check_pd as c

_GLYPHS = str.maketrans({"\x02": "-", "\u2011": "-", "\u00ad": "", "\uf02d": "", "\uf0b7": ""})
_MARKER = re.compile(r"^(?:[-–—•]|\d+[.)])\s+")


def _key(text):
    # PDFium substitutes characters for line-end hyphens and Symbol list bullets.
    return "".join(text.casefold().split()).translate(_GLYPHS)


def _body_texts(window):
    # The portal's PDF contains the sheet number and repeated letterhead before
    # the body. Remove only lines repeated across all three neighbouring sheets.
    lines = [[line.strip() for line in raw.splitlines() if line.strip()] for raw, _ in window]
    if all(sheet and sheet[0].isdigit() for sheet in lines):
        lines = [sheet[1:] for sheet in lines]
    repeated = 0
    for shared in zip(*lines):
        if len(set(map(_key, shared))) != 1:
            break
        repeated += 1
    return ["\n".join(sheet[repeated:]) for sheet in lines]


def _starts_page(p, styles):
    flag = c.one(p, "./w:pPr/w:pageBreakBefore")
    if flag is None:
        flag = c.inherit(styles, c.style(p), "./w:pPr/w:pageBreakBefore")
    return c.element_on(flag)


def _matches_end(heading, styles, previous, current):
    """Match the entire short body backwards, then anchor it on the preceding page."""
    p = heading.getprevious()
    blank = False
    while p is not None and p.tag == c.w("p"):
        if (c.xp(p, ".//w:br|.//w:sectPr|.//w:drawing|.//w:pict|.//w:object|.//w:fldChar")
                or _starts_page(p, styles)):
            return False
        raw = c.plain(p).strip()
        text = _key(raw)
        if not text:
            if blank:
                return False
            blank = True
        elif c.style(p) not in ("CtrlAlt0", "CtrlAlt1", "CtrlAlt2"):
            return False
        elif not current:
            # Do not dismiss a detached second half of a list item typed as
            # two paragraphs, e.g. "- Выполнен" followed by the contractor.
            if _MARKER.match(raw) and not text.endswith((".", ";", "!", "?")):
                return False
            return len(text) >= 16 and previous.endswith(text)
        elif current.endswith(text):
            blank = False
            current = current[:-len(text)]
        else:
            # A single long paragraph may flow over the break, but not a
            # split list item. Require an exact join of its two visible parts.
            prefix = text[:-len(current)]
            return (c.style(p) == "CtrlAlt0" and not c.xp(p, "./w:pPr/w:numPr")
                    and not _MARKER.match(raw)
                    and len(prefix) >= 16 and previous.endswith(prefix) and text.endswith(current))
        p = p.getprevious()
    return False


def explain(tree, styles, pages, page):
    """Return a reason for accepting only this sheet's sparse-content warning."""
    if not 2 <= page < len(pages):
        return None
    window = pages[page-2:page+1]
    if not (window[0][1] >= .65 and 0 < window[1][1] < .21 and window[2][1] > 0):
        return None
    before, tail, after = _body_texts(window)
    previous, current = _key(before), _key(tail)
    if len(current) < 40 or not current.endswith((".", "!", "?", "…")):
        return None
    # A paragraph whose first words resemble the heading is not a match.
    first = re.sub(r"^\d+(?:\.\d+)*[.)]?\s+", "", after).splitlines()
    titles = {_key("".join(first[:n])) for n in range(1, min(16, len(first)) + 1)}
    matches = []
    for p in c.xp(tree, "./w:body/w:p[w:pPr/w:pStyle[@w:val='Ctrl1' or @w:val='Ctrl0']]"):
        title = _key(c.plain(p))
        if (len(title) >= 8 and title in titles and _starts_page(p, styles)
                and _matches_end(p, styles, previous, current)):
            matches.append(p)
    if len(matches) != 1:
        return None
    return (f"На листе {page} завершается текст предыдущего раздела. "
            f"Следующий раздел по стилю шаблона начинается с листа {page+1}.")
