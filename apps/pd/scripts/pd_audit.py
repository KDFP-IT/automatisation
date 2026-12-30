"""Choose complex sheets and constrain optional model-based repairs to Word structure."""
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

import pdfplumber

import check_pd as c
from layout_repairs import norm
from pd_geometry import letterhead
import pd_section_ends
import visual_pd as visual


def rank_sheets(pages, cancel):
    """Sample by layout complexity alone. No model or issue labels used here."""
    ranked = []
    for n, p in enumerate(pages, 1):
        cancel()
        if n < 3:
            continue
        # Ignore logos and letterhead. A merged header has vertical lines
        # that start partway down the table, unlike a simple full-height grid.
        lines = [e for e in p.vertical_edges
                 if e["height"] > 8 and p.height*.08 < e["top"] < p.height*.9]
        cols = len({round(e["x0"]) for e in lines})
        pictures = [im for im in p.images if im["width"] > p.width*.22
                    and im["height"] > p.height*.1]
        if cols < 4 and not pictures:
            continue
        starts = len({round(e["top"]/4) for e in lines})
        score = min(cols, 18)*3 + min(starts, 12)*2 + min(len(lines)//10, 12)
        if pictures:
            score += 32
        if cols >= 4:
            kind = "сетка таблицы"
            if starts >= 3:
                kind = "сложная таблица"
        else:
            kind = "иллюстрация и текст"
        signature = (kind, tuple(sorted({round(e["x0"]/5) for e in lines})))
        ranked.append((score, n, kind, signature))
    # Prefer different tables to three continuations of the same long grid.
    first, rest, seen = [], [], set()
    for score, n, kind, signature in sorted(ranked, key=lambda it: (-it[0], it[1])):
        (rest if signature in seen else first).append((score, n, kind))
        seen.add(signature)
    return first + rest


def select(issues, ranked, accepted):
    excluded = set()
    for item in issues + accepted:
        excluded.update(range(item["page"], item.get("last", item["page"])+1))
    # One independent slot even if three or more heuristic warnings exist.
    slots = max(1, 3-len({item["page"] for item in issues}))
    selected = []
    for _, n, label in ranked:
        if n in excluded or any(abs(n-x["page"]) < 3 for x in selected):
            continue
        selected.append(dict(kind="audit", page=n, message=f"Независимая проверка · {label}."))
        if len(selected) == slots:
            break
    return selected


def separate_ends(source, pages, issues):
    pending, accepted = [], []
    with ZipFile(source) as z:
        tree, styles = c.read(z, c.MAIN), c.styles(c.read(z, c.STYLES))
        for item in issues:
            reason = (pd_section_ends.explain(tree, styles, pages, item["page"])
                      if item["kind"] == "sparse" else None)
            if reason:
                accepted.append({**item, "message":reason, "source":"structure"})
            else:
                pending.append(item)
    return pending, accepted


def classify(items):
    pending, accepted, unchecked = [], [], []
    for item in items:
        # A visual vote may clear a tentative warning, never a measured
        # overflow, missing content, a numbering defect or an entire range.
        if (item.get("verdict") == "ok" and not item.get("last")
                and item["kind"] in {"audit","sparse","caption","break"}):
            accepted.append({**item, "source":"model"})
        elif item["kind"] == "audit" and not item.get("verdict"):
            unchecked.append(item)
        else:
            pending.append(item)
    return pending, accepted, unchecked


def _caption(tree, left, right):
    """Allow a real table title left alone at the bottom of the sheet."""
    for p in c.xp(tree, "./w:body/w:p[w:pPr/w:pStyle[@w:val='CtrlAltT']]"):
        table = p.getnext()
        title = norm(c.plain(p)).lstrip("–—‒-")
        if (len(title) < 10 or not left.endswith(title) or table is None
                or table.tag != c.w("tbl") or c.xp(p, ".//w:sectPr|.//w:br")):
            continue
        labels = [norm(c.plain(tc)) for tc in c.xp(table, "./w:tr[1]/w:tc")]
        keys = [key for key in labels if len(key) >= 5 and key in right]
        if keys and title not in right:
            yield p, title, keys[0]


def _split_row(tree, left, right):
    """Require unique anchors on opposite sides in a short, plain data row."""
    for row in c.xp(tree, "./w:body/w:tbl/w:tr"):
        if any(c.element_on(c.one(row, "./w:trPr/w:"+tag)) for tag in ("tblHeader", "cantSplit")):
            continue
        if c.xp(row, ".//w:vMerge|.//w:tbl|"
                      ".//w:fldChar|.//w:br|.//w:drawing|.//w:pict|.//w:object"):
            continue
        parts = [norm(c.plain(p)) for p in c.xp(row, "./w:tc/w:p")]
        if sum(map(len, parts)) > 400:
            continue
        for key in parts:
            if len(key) < 32 or key in left or key in right:
                continue
            if (left.count(key[:15]) == 1 and right.count(key[-15:]) == 1
                    and key[:15] not in right and key[-15:] not in left):
                # Full proof of the split must survive removal of whitespace.
                if any(left.endswith(key[:i]) and key[i:] in right for i in range(15, len(key)-14)):
                    yield row, key, key[-15:]
                    break


def propose(tree, pages, item):
    """No commands, indices or replacement text are ever taken from the model."""
    if item.get("verdict") != "issue":
        return None
    kind = item.get("category") or item["kind"]
    if item["kind"] not in ("audit", kind):
        return None
    n = item["page"]
    if kind not in ("caption", "split_row") or not 1 <= n < len(pages):
        return None
    left, right = [norm(t) for t, _ in pages[n-1:n+1]]
    matches = list((_caption if kind == "caption" else _split_row)(tree, left, right))
    if len(matches) != 1:
        return None
    node, key, anchor = matches[0]
    if kind == "caption":
        if c.element_on(c.one(node, "./w:pPr/w:keepNext")):
            return None
        c.set_property(node, "keepNext", c.property_node("keepNext", "1"))
    else:
        c.keep_table_row(node)
    return kind, key, anchor


def proven(before, after, targets):
    if len(before) != len(after):
        return False
    changed = set()
    for item, (_, key, anchor) in targets:
        n = item["page"]
        old = [norm(t) for t, _ in before[n-1:n+1]]
        new = [norm(t) for t, _ in after[n-1:n+1]]
        if (key in new[0] or key not in new[1] or anchor not in new[1]
                or Counter("".join(old)) != Counter("".join(new))):
            return False
        changed.update((n-1,n))
    return all(norm(a[0]) == norm(b[0]) for i,(a,b) in enumerate(zip(before,after)) if i not in changed)


def _ordered_pages(path, pages, numbers, cancel):
    """PDFium can emit a table number after the title. Read the affected
    pair in coordinate order, excluding running headers and footers."""
    if not numbers or not Path(path).is_file():
        return pages
    result = list(pages)
    with pdfplumber.open(path) as doc:
        for n in sorted(numbers):
            cancel()
            page = doc.pages[n-1]
            _, top, _, bottom = letterhead(page)
            body = page.crop((page.bbox[0], top, page.bbox[2], bottom))
            result[n-1] = (body.extract_text() or "", pages[n-1][1])
    return result


def repair(source, pdf, pages, items, work, render, cancel, verify):
    """One bounded trial. Keep the pre-review file unless every move is verified."""
    actionable = [i for i in items if i.get("verdict") == "issue" and not i.get("last")
                  and (i.get("category") or i["kind"]) in ("caption", "split_row")
                  and 1 <= i["page"] < len(pages)]
    if not actionable:
        return source, pdf, []
    numbers = {n for i in actionable for n in (i["page"], i["page"]+1)}
    before = _ordered_pages(pdf, pages, numbers, cancel)
    with ZipFile(source) as z:
        tree = c.read(z, c.MAIN)
        styles = c.styles(c.read(z, c.STYLES))
        targets = []
        for item in actionable:
            if any(abs(item["page"] - other["page"]) < 2 for other, _ in targets):
                continue
            target = propose(tree, before, item)
            if target:
                targets.append((item, target))
        if not targets:
            return source, pdf, []
        trial = work / "confirmed-layout.docx"
        c.write_package(z, trial, {c.MAIN:c.serialize(tree)})
    cancel()
    checked = render(trial)
    after = visual.scan(checked, cancel)
    if len(after) != len(pages) or not proven(before, _ordered_pages(checked, after, numbers, cancel), targets):
        return source, pdf, []
    original = {(x["page"],x["kind"]) for x in items if x["kind"] != "audit"}
    if any((x["page"],x["kind"]) not in original for x in visual.pending(tree,styles,after)):
        return source, pdf, []
    if verify(checked, trial):
        return source, pdf, []
    fixed = []
    for item, (kind, _, _) in targets:
        text = ("Название перенесено к таблице." if kind == "caption"
                else "Строка таблицы перенесена целиком.")
        item["repaired"] = True
        fixed.append({**item, "kind":kind, "to":item["page"]+1, "message":text, "source":"verified"})
    return trial, checked, fixed
