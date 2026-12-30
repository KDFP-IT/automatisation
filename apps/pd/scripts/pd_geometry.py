"""Non-blocking checks of final PDF geometry in points, origin at top left."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import re


def letterhead(page):
    # The long coloured rules on the KDFP form delimit the content area.
    lines = []
    for line in page.horizontal_edges:
        rgb = line.get("stroking_color")
        if (line["width"] > page.width * .55 and isinstance(rgb, (list, tuple))
                and len(rgb) == 3 and rgb[0] > rgb[1] > rgb[2]):
            lines.append(line)
    top = next((e for e in lines if e["top"] < .14 * page.height), None)
    bottom = next((e for e in lines if e["top"] > .8 * page.height), None)
    return (bottom["x0"] if bottom else 0, top["top"] if top else 0,
            bottom["x1"] if bottom else page.width, bottom["top"] if bottom else page.height)


def overlap(chars):
    """Require several colliding glyphs of similar size, ignoring accents and kerning."""
    buckets = defaultdict(list)
    collisions = 0
    for ch in chars:
        if not ch["text"].isalnum() or not ch.get("upright", True):
            continue
        x, y = ch["x0"], ch["top"]
        w, h = ch["x1"] - x, ch["bottom"] - y
        if w < 1 or h < 4:
            continue
        key = int(x // 16), int(y // 16)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for a, b, cw, chh in buckets.get((key[0]+dx, key[1]+dy), ()):
                    if min(h, chh) < .75 * max(h, chh):
                        continue
                    if min(x+w, a+cw)-max(x, a) < .48 * min(w, cw):
                        continue
                    if min(y+h, b+chh)-max(y, b) < .48 * min(h, chh):
                        continue
                    collisions += 1
                    if collisions >= 3:
                        return True
        buckets[key].append((x, y, w, h))
    return False


def intersects(chars, edges, horizontal):
    # Only use the central part of the glyph box. PDF fonts reserve extra
    # height for descenders, even on lines containing no descenders.
    rules = defaultdict(list)
    for e in edges:
        if horizontal:
            rules[e["top"]].append((e["x0"], e["x1"]))
        else:
            rules[e["x0"]].append((e["top"], e["bottom"]))
    keys = sorted(rules)
    hits = 0
    for ch in chars:
        if not ch["text"].isalnum():
            continue
        if horizontal:
            a, b, center = ch["top"], ch["bottom"], (ch["x0"] + ch["x1"]) / 2
        else:
            a, b, center = ch["x0"], ch["x1"], (ch["top"] + ch["bottom"]) / 2
        pad = max(.6, (b-a)*.22)
        for pos in keys[bisect_right(keys, a+pad):bisect_left(keys, b-pad)]:
            if any(start+1 < center < end-1 for start, end in rules[pos]):
                hits += 1
                if hits >= (2 if horizontal else 1):
                    return True
    return False


def catalogue(pages, cancel):
    findings = []
    previous_grid = set()
    for number, page in enumerate(pages, 1):
        cancel()
        if number <= 2:
            continue
        left, top, right, bottom = letterhead(page)
        chars = [ch for ch in page.chars if ch["text"].strip() and
                 top < (ch["top"] + ch["bottom"]) / 2 < bottom]

        def flag(kind, message):
            findings.append(dict(page=number, kind=kind, message=message))

        if overlap(chars):
            flag("overlap", "Несколько символов наложены друг на друга. Сверьте строки на листе.")
        if any(ch["top"] < top-1 or ch["bottom"] > bottom+1 for ch in chars):
            flag("clipped", "Строка пересекает границу колонтитула и может быть обрезана.")

        # Use actual segments rather than extending borders across merged cells.
        vertical = [e for e in page.vertical_edges if e["height"] >= 7 and top < e["top"] < bottom]
        horizontal = [e for e in page.horizontal_edges if e["width"] >= 18 and top+1 < e["top"] < bottom-1]
        xs = {round(e["x0"]) for e in vertical}
        if len(xs) < 2 or len(horizontal) < 2:
            previous_grid = set()
            continue
        # Word and the preview renderer can differ by up to 2 mm in column widths.
        side = max(left - min(e["x0"] for e in vertical),
                   max(e["x0"] for e in vertical) - right)
        lower = max(e["bottom"] for e in vertical) - bottom
        if side > 2 * 72 / 25.4 or lower > 1:
            excess = max(side, lower)
            mm = round(excess * 25.4 / 72, 1)
            flag("overflow", f"Сетка таблицы выходит за границу рабочей области примерно на {mm:g} мм. Проверьте поля и колонтитул.")
        if intersects(chars, horizontal, True):
            flag("row", "Линия таблицы проходит через текст. Проверьте высоту строки и возможную обрезку.")
        if intersects(chars, vertical, False):
            flag("cell", "Текст пересекает вертикальную границу ячейки. Проверьте ширину граф.")
        # Look for the same column boundaries just below the next header.
        start = {round(e["x0"]) for e in vertical if e["top"] < top+70}
        if len(previous_grid & start) >= 3 and len(previous_grid & start) >= .8 * len(previous_grid | start):
            lead = "".join(ch["text"] for ch in chars if ch["top"] < top+85)
            if not re.search(r"(таблица|продолжениетаблицы|окончаниетаблицы)", re.sub(r"\s+", "", lead), re.I):
                flag("break", "На соседних листах совпадают границы граф, но не видно подписи продолжения. Проверьте перенос таблицы.")
        previous_grid = {round(e["x0"]) for e in vertical if e["bottom"] > bottom-65}
    # One repeated width defect on adjacent pages should not exhaust the AI budget.
    combined = []
    previous = None
    for item in findings:
        if item["kind"] == "overflow":
            if (previous and previous.get("last", previous["page"]) == item["page"]-1
                    and previous["message"] == item["message"]):
                previous["last"] = item["page"]
                continue
            previous = item
        combined.append(item)
    return combined
