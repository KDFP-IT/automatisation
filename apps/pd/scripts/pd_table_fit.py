"""Fit fixed-width text tables to their own Word section before pagination."""
from itertools import accumulate
from zipfile import ZipFile

import check_pd as c


def _mm(twips):
    return round(twips * 25.4 / 1440, 2)


def _available(section):
    # Word stores section properties at the end of the section. pgSz already
    # contains the physical width of a landscape sheet.
    if section is None or c.xp(section, "./w:cols/w:col | ./w:sectPrChange"):
        return None
    if c.one(section, "./w:cols/@w:num", "1") != "1":
        return None
    margins = c.one(section, "./w:pgMar")
    try:
        page = int(c.one(section, "./w:pgSz/@w:w"))
        left, right = (int(c.val(margins, side)) for side in ("left", "right"))
        gutter = int(c.val(margins, "gutter") or 0)
    except (TypeError, ValueError):
        return None
    if min(left, right, gutter) < 0:
        return None
    return page - left - right - gutter


def _resize(table, width, padding=None):
    if not width or width < 0 or c.one(table, "./w:tblPr/w:tblLayout/@w:type") != "fixed":
        return None
    if c.xp(table, "./w:tblPr/w:tblpPr | .//w:tbl | .//w:drawing | .//w:pict | .//w:object"
                    " | .//w:gridBefore | .//w:gridAfter | .//w:tblCellSpacing | .//w:tblGridChange"
                    " | ./w:sdt | ./w:tr/w:sdt | ./w:tr/w:tblPrEx/w:tblW"):
        return None
    preferred = c.one(table, "./w:tblPr/w:tblW[@w:type='dxa']")
    grid = c.xp(table, "./w:tblGrid/w:gridCol")
    rows = table.findall(c.w("tr"))
    if preferred is None or len(grid) < 2 or not rows:
        return None
    indent = c.one(table, "./w:tblPr/w:tblInd")
    if indent is not None:
        if c.val(indent, "type") != "dxa" or int(c.val(indent, "w")) < 0:
            return None
        if c.one(table, "./w:tblPr/w:jc/@w:val", "left") in ("left", "start"):
            width -= int(c.val(indent, "w"))
    columns = [int(c.val(col, "w")) for col in grid]
    original = sum(columns)
    if min(columns) <= 0 or abs(int(c.val(preferred, "w")) - original) > len(grid):
        return None
    # Ignore sub-2 mm differences between renderers. Major reductions can
    # make narrow headers illegible; leave those for visual review.
    if _mm(original-width) <= 2 or width < original * .8:
        return None
    # Scale cumulative boundaries so all spanned widths add up exactly.
    old = [0, *accumulate(columns)]
    new = [(x * width + original // 2) // original for x in old]
    if any(b <= a for a, b in zip(new, new[1:])):
        return None
    changes = [(preferred, width)]
    changes.extend((col, new[i+1]-new[i]) for i, col in enumerate(grid))
    for row in rows:
        start = 0
        for cell in row.findall(c.w("tc")):
            span = int(c.one(cell, "./w:tcPr/w:gridSpan/@w:val", "1"))
            end = start + span
            if span < 1 or end > len(grid):
                return None
            # The generated graph-number row has noWrap on its short labels.
            if c.element_on(c.one(cell, "./w:tcPr/w:noWrap")) and len(c.flat(c.plain(cell))) > 3:
                return None
            tcw = c.one(cell, "./w:tcPr/w:tcW")
            if tcw is not None and c.val(tcw, "type") != "auto":
                if c.val(tcw, "type") != "dxa":
                    return None
                changes.append((tcw, new[end] - new[start]))
            start = end
        if start != len(grid):
            return None
    for node, value in changes:
        node.set(c.w("w"), str(value))
    # Keep the usable line length when a wide grid contracts. Only spend
    # inherited horizontal padding, never modify explicit cell settings,
    # vertical spacing or fonts. Leave at least 0.95 mm on each side.
    if padding and padding > 54 and not c.xp(
            table, "./w:tblPr/w:tblStyle|.//w:tblCellMar|.//w:tcMar"):
        loss = max(size - (new[i+1] - new[i]) for i, size in enumerate(columns))
        inset = max(54, padding - (loss + 1)//2)
        margins = c.ET.Element(c.w("tblCellMar"))
        for side in ("left", "right"):
            c.ET.SubElement(margins, c.w(side), {c.w("type"): "dxa", c.w("w"): str(inset)})
        c.one(table, "./w:tblPr/w:tblLayout").addnext(margins)
    return _mm(original), _mm(width)


def fit(source, output):
    """Write a new package only when every row of an affected table maps to its grid."""
    reports = []
    with ZipFile(source) as archive:
        tree = c.read(archive, c.MAIN)
        padding = None
        if c.STYLES in archive.namelist():
            style = c.one(c.read(archive, c.STYLES),
                          "./w:style[@w:type='table' and @w:default='1']/w:tblPr/w:tblCellMar")
            if style is not None:
                sides = c.xp(style, "./*[self::w:left or self::w:right][@w:type='dxa']/@w:w")
                if len(sides) == 2 and sides[0] == sides[1] and sides[0].isdecimal():
                    padding = int(sides[0])
        width = None
        for block in reversed(tree.find(c.w("body"))):
            if block.tag == c.w("sectPr"):
                width = _available(block)
            elif block.tag == c.w("p"):
                section = c.one(block, "./w:pPr/w:sectPr")
                if section is not None:
                    width = _available(section)
            elif block.tag == c.w("tbl"):
                try:
                    change = _resize(block, width, padding)
                except (TypeError, ValueError):
                    # Invalid or unit-qualified measures: don't guess the scale.
                    continue
                if change:
                    prev = block.getprevious()
                    label = c.flat(c.plain(prev)).lstrip("–—‒- ") if prev is not None and prev.tag == c.w("p") else ""
                    if not label:
                        label = c.flat(c.plain(block.find(c.w("tr"))))
                    reports.append(dict(label=label[:100] or "Таблица",
                                        before_mm=change[0], after_mm=change[1]))
        if reports:
            c.write_package(archive, output, {c.MAIN: c.serialize(tree)})
    return reports[::-1]
