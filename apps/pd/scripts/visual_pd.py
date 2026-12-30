"""Page checks against the actual preview, with a reversible DOCX repair pass."""
import re
from collections import Counter
from threading import RLock
from zipfile import ZipFile

import pypdfium2 as pdfium

import check_pd as c
from layout_repairs import norm, is_number_row

PDF_LOCK = RLock()  # PDFium is not thread safe, including across documents.
CONT = re.compile(r"^продолжение\s+таблицы\s+([\w.\-]+)", re.I | re.M)
SERVICE = ("приложения", "графическаячасть", "списокисполнителей",
           "переченьрисунков", "переченьтаблиц", "переченьчертежей", "содержание")


def page_data(pdf, i):
    with PDF_LOCK:
        page = pdf[i]
        try:
            tp = page.get_textpage()
            try:
                raw = tp.get_text_bounded()
            finally:
                tp.close()
            width, height = page.get_size()
            bitmap = page.render(scale=min(.7, 750 / max(width, height)))
            try:
                img = bitmap.to_pil().convert("L")
            finally:
                bitmap.close()
        finally:
            page.close()
    # Ignore running letterhead and footer. Include non-text scans and drawings.
    w, h = img.size
    body = img.crop((0, int(h*.11), w, int(h*.88)))
    bounds = body.point(lambda x: 255 if x < 207 else 0).getbbox()
    used = (bounds[3]-bounds[1]) / body.height if bounds else 0
    return raw, used


def scan(path, cancel):
    result = []
    with PDF_LOCK:
        doc = pdfium.PdfDocument(path)
        size = len(doc)
    try:
        for i in range(size):
            cancel()
            text, used = page_data(doc, i)
            result.append((text, used))
    finally:
        with PDF_LOCK:
            doc.close()
    return result


def starts_page(p, styles):
    setting = c.one(p, "./w:pPr/w:pageBreakBefore")
    if setting is None:
        setting = c.inherit(styles, c.style(p), "./w:pPr/w:pageBreakBefore")
    return c.element_on(setting)


def short_sections(tree, styles, pages):
    """Require both Word page starts and the complete intervening text in the PDF."""
    # PDFium can expose the hyphen at a line break as U+0002.
    texts = [norm(t).replace("\x02", "-") for t, _ in pages]
    nodes = list(tree.find(c.w("body")))
    heads = [i for i, p in enumerate(nodes)
             if p.tag == c.w("p") and c.style(p) in ("Ctrl1", "Ctrl0")]
    for start, end in zip(heads, heads[1:]):
        first, following = nodes[start], nodes[end]
        if c.style(first) != "Ctrl1" or not all(starts_page(p, styles) for p in (first, following)):
            continue
        parts = nodes[start:end]
        if any(p.tag != c.w("p") or c.xp(p, ".//w:br[@w:type='page']|.//w:sectPr|.//w:drawing|.//w:pict")
               for p in parts):
            continue
        words = [norm(c.plain(p)) for p in parts if c.flat(c.plain(p))]
        next_title = norm(c.plain(following))
        if len(words) < 2 or len(words[0]) < 8 or len(next_title) < 8:
            continue
        for i, (_, used) in enumerate(pages[:-1]):
            if not 0 < used < .21 or next_title not in texts[i+1]:
                continue
            # A heading in the contents alone is insufficient evidence.
            if texts[i].endswith("".join(words)):
                yield i+1


def notices(pages, tree=None, styles=None):
    items = []
    accepted = set(short_sections(tree, styles, pages)) if tree is not None else set()
    for i, (text, used) in enumerate(pages):
        flat = norm(text)
        if i < 2 or any(x in flat for x in SERVICE + ("переченьграфическойчасти", "списокиспользованныхисточников")):
            continue
        def add(kind, message):
            items.append(dict(page=i+1, kind=kind, message=message))
        match = CONT.search(text)
        if match:
            first = text[match.end():].splitlines()[:16]
            if not any(len(line.split()) >= 2 and line.split() == list(map(str, range(1,len(line.split())+1))) for line in first):
                add("columns", "Под продолжением таблицы не видна последовательная нумерация граф.")
        lines = [s.strip() for s in text.splitlines() if s.strip()]
        if lines and i+1 < len(pages) and re.match(r"^Таблица\s+[А-ЯA-Z0-9][.\d-]*\s+[А-Яа-яЁё–—-]", lines[-1]):
            add("caption", "Название таблицы может быть оторвано от самой таблицы.")
        if used < .21 and i+1 not in accepted and not re.search(r"приложение\s+\w\s*\n", text, re.I):
            add("empty" if not used else "sparse", "В основной области нет видимого содержимого." if not used
                else "Занято меньше 21% высоты основной области. Проверьте разрыв или окончание раздела.")
    return items


def next_part(table):
    p = table.getnext()
    if p is None or p.tag != c.w("p") or c.flat(c.plain(p)) or not c.page_break(p):
        return None
    t = p.getnext()
    if t is None or t.tag != c.w("tbl"):
        return None
    if c.xp(t, "./w:tblGrid/w:gridCol/@w:w") != c.xp(table, "./w:tblGrid/w:gridCol/@w:w"):
        return None
    return t


def orphan_groups(tree, pages):
    """Only unambiguous single-cell group headings followed by actual data."""
    texts = [norm(t) for t, _ in pages]
    for table in c.xp(tree, "./w:body/w:tbl"):
        grid = len(c.xp(table, "./w:tblGrid/w:gridCol"))
        rows = table.findall(c.w("tr"))
        if grid < 2 or not any(is_number_row(r, grid) for r in rows):
            continue
        for j, row in enumerate(rows):
            if j < 2 or len(row.findall(c.w("tc"))) != 1:
                continue
            if c.one(row,"./w:tc/w:tcPr/w:gridSpan/@w:val") != str(grid):
                continue
            if c.xp(row, ".//w:vMerge|.//w:tbl|.//w:drawing|.//w:fldChar|.//w:bookmarkStart|.//w:bookmarkEnd|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:instrText"):
                continue
            label = c.flat(c.plain(row))
            key = norm(label)
            if not 8 <= len(key) <= 150 or not any(a.isalpha() for a in key):
                continue
            if re.match(r"^(итого|всего|примечани|окончание|продолжение|источник)",key):
                continue
            hits = [i for i,t in enumerate(texts) if key in t]
            if len(hits)!=1:
                continue
            i = hits[0]
            if i+1 == len(pages) or not texts[i].endswith(key):
                continue
            caption = CONT.search(pages[i+1][0])
            if not caption:
                continue
            dest = None
            if j+1 < len(rows):
                following = rows[j+1]
            else:
                part = next_part(table)
                if part is None:
                    continue
                group = part.findall(c.w("tr"))
                if len(group)<3 or not c.is_continuation_title(group[0]) or norm(c.plain(group[0])) != norm(caption[0]):
                    continue
                if not is_number_row(group[1], grid):
                    continue
                following = dest = group[2]
            token = c.flat(c.plain(following.find(c.w("tc"))))
            if not re.fullmatch(r"\d+[.]?", token) or c.xp(following, "./w:tc/w:tcPr/w:vMerge[not(@w:val='restart')]"):
                continue
            yield row, dest, dict(page=i+1, kind="group", message=f"«{label}» в конце листа без первой позиции.")


def split_points(tree, styles, pages):
    """Short list entries, including an entry typed as two paragraphs."""
    texts = [norm(t) for t, _ in pages]
    marker = re.compile(r"^(?:[-–—•№]|\d{1,3}[.)])\s+")
    for p in c.xp(tree, "./w:body/w:p"):
        text = c.flat(c.plain(p))
        if not (marker.match(text) or c.xp(p, "./w:pPr/w:numPr")):
            continue
        if c.style(p) not in ("CtrlAlt0", "CtrlAlt1", "CtrlAlt2") or not 20 <= len(text) <= 320:
            continue
        if c.xp(p, ".//w:br|.//w:sectPr|.//w:drawing|.//w:pict|.//w:fldChar"):
            continue
        key = norm(text)
        if any(key in t for t in texts):
            # Two paragraphs: require an unfinished item, its short ending,
            # and evidence that the next item starts a new entry.
            q = p.getnext()
            if q is None or q.tag != c.w("p") or c.style(q) != c.style(p) or text.endswith((".", "!", "?", ";", ":")):
                continue
            tail = c.flat(c.plain(q))
            if not 8 <= len(tail) <= 180 or not tail.endswith((";", ".")) or marker.match(tail):
                continue
            if starts_page(q, styles) or c.xp(q, "./w:pPr/w:numPr|.//w:br|.//w:sectPr|.//w:drawing|.//w:pict|.//w:fldChar"):
                continue
            nxt = q.getnext()
            if nxt is None or nxt.tag != c.w("p") or not (marker.match(c.flat(c.plain(nxt))) or c.xp(nxt,"./w:pPr/w:numPr")):
                continue
            hits = [i for i in range(len(texts)-1) if texts[i].endswith(key) and norm(tail) in texts[i+1]]
            point = [p, q]
        else:
            # Single paragraph broken across pages. Require an exact join.
            hits = [i for i in range(len(texts)-1) if key[:12] in texts[i]
                    and 12 <= (k := len(texts[i])-texts[i].rfind(key[:12])) <= len(key)-8
                    and texts[i].endswith(key[:k]) and key[k:] in texts[i+1]]
            point = [p]
        if len(hits) == 1:
            yield point, dict(page=hits[0]+1, kind="list", message=f"Пункт «{text[:75]}» разделён между листами.")


def pending(tree, styles, pages):
    return (notices(pages, tree, styles)
            + [g[2] for g in orphan_groups(tree, pages)]
            + [item for _, item in split_points(tree, styles, pages)])


def assess(source, pdf, work, render, cancel, verify):
    pages = scan(pdf, cancel)
    with ZipFile(source) as z:
        tree = c.read(z, c.MAIN)
        styles = c.styles(c.read(z, c.STYLES))
        items = notices(pages, tree, styles)
        groups = list(orphan_groups(tree, pages))
        points = list(split_points(tree, styles, pages))
        if not groups and not points:
            return source, pdf, [], items
        for point, _ in points:
            for p in point:
                c.set_property(p, "keepLines", c.property_node("keepLines", "1"))
            if len(point) == 2:
                c.set_property(point[0], "keepNext", c.property_node("keepNext", "1"))
        for row, dest, item in groups:
            if dest is not None:
                dest.addprevious(row)
            for p in c.xp(row, "./w:tc/w:p"):
                c.set_property(p,"keepNext",c.property_node("keepNext","1"))
        trial = work / "visual-pass.docx"
        c.write_package(z, trial, {c.MAIN:c.serialize(tree)})
    cancel()
    checked = render(trial)
    after = scan(checked, cancel)
    remaining = notices(after, tree, styles)
    moved = []
    for point, item in points:
        page = item["page"]
        key = "".join(norm(c.plain(p)) for p in point)
        if page >= len(after) or key not in norm(after[page][0]) or norm(c.plain(point[0])) in norm(after[page-1][0]):
            break
        moved.append({**item, "to": page+1})
    for row, _, item in groups:
        key = norm(c.plain(row))
        page = item["page"]
        if page >= len(after) or key not in norm(after[page][0]) or norm(after[page][0]).endswith(key):
            break
        moved.append({**item, "to":page+1})
    if (len(moved)==len(groups)+len(points) and len(after)==len(pages)
            and not (Counter((a["kind"],a["page"]) for a in remaining) -
                     Counter((a["kind"],a["page"]) for a in items))
            and not list(orphan_groups(tree,after)) and not list(split_points(tree,styles,after))
            and not verify(checked,trial)):
        return trial, checked, moved, remaining
    return source, pdf, [], [g[2] for g in groups]+[item for _, item in points]+items
