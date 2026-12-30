import re
from copy import deepcopy
from zipfile import ZipFile

import pdfplumber
import check_pd as core


def norm(text):
    return "".join(text.casefold().split())


def titles_and_refs(source, output, sizes=(16, 16)):
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        # Empty paragraphs between a full table and the section boundary can
        # push the boundary onto a separate page. Keep all section metadata.
        for end in core.xp(tree, "./w:body/w:p[w:pPr/w:sectPr]"):
            group = []
            node = end
            while node is not None and node.tag == core.w("p") and not core.xp(
                    node, "./*[not(self::w:pPr)]|./w:pPr/w:pageBreakBefore|./w:pPr/w:numPr"):
                if node is not end and core.xp(node,"./w:pPr/w:sectPr"):
                    break
                group.append(node)
                node = node.getprevious()
            if node is not None and node.tag == core.w("tbl"):
                for p in group:
                    spacing = core.ET.Element(core.w("spacing"), {
                        core.w("before"):"0",core.w("after"):"0",
                        core.w("line"):"20",core.w("lineRule"):"exact"})
                    core.set_property(p,"spacing",spacing)
        names = []
        for index, table in enumerate(core.xp(tree, "./w:body/w:tbl")[:2]):
            lines = core.object_title_paragraphs(table)
            names.append(core.title_text(lines))
            for p in lines:
                for run in core.xp(p, "./w:r[w:t]"):
                    props = run.find(core.w("rPr"))
                    if props is None:
                        props = core.ET.Element(core.w("rPr"))
                        run.insert(0, props)
                    for tag in ("sz", "szCs"):
                        core.replace_child(props, tag, core.property_node(tag,str(2 * sizes[index])),
                                           ("szCs","highlight","u","lang"))
        for p in core.xp(tree, "./w:body/w:p|./w:body/w:tbl/w:tr[1]/w:tc/w:p"):
            if core.style(p) == "CtrlAltT":
                table = core.next_table(p)
                if table is not None:
                    rows = table.findall(core.w("tr"))
                    headers = core.first_header_rows(rows)
                    levels = [i for i in headers if not core.column_number_values(rows[i])]
                    if len(levels) > 4 and len(rows) > len(headers) and len(levels) == len(headers):
                        if add_number_row(table, sorted(headers), template_number_row()):
                            rows = table.findall(core.w("tr"))
                            headers = core.first_header_rows(rows)
                    if len(levels) > 4 and len(rows) - len(headers) <= 2:
                        # A tall rotated header with one result row belongs together.
                        for row in rows[:-1]:
                            for cell_p in core.xp(row, "./w:tc/w:p"):
                                core.set_property(cell_p, "keepNext", core.property_node("keepNext","1"))
                        spacers = []
                        following = core.neighbor(table, 1)
                        while core.empty_p(following):
                            spacers.append(following)
                            following = core.neighbor(following, 1)
                        if following is not None and core.style(following) == "CtrlAltT":
                            # Blank separators can occupy a whole page before a forced break.
                            for spacer in spacers:
                                if not core.xp(spacer, "./*[not(self::w:pPr)]|./w:pPr/w:sectPr"):
                                    core.set_property(spacer, "spacing", core.ET.Element(core.w("spacing"), {
                                        core.w("before"): "0", core.w("after"): "0",
                                        core.w("line"): "20", core.w("lineRule"): "exact"}))
                            core.set_property(following, "pageBreakBefore", core.property_node("pageBreakBefore","1"))
            if core.is_continuation_title(p):
                format_continuation(p)
                if p.getparent().tag == core.w("body") and core.next_table(p) is not None:
                    core.set_property(p,"keepNext",core.property_node("keepNext","1"))
                    previous = core.neighbor(p,-1)
                    if not core.page_break(previous):
                        core.set_property(p,"pageBreakBefore",core.property_node("pageBreakBefore","1"))
        reused = trim_existing_continuations(tree)
        core.write_package(archive, output, {core.MAIN: core.serialize(tree)})
    return names, reused


CROSS_REFERENCE = re.compile(
    r"\b(?P<kind>таблиц(?:ах|ам|ей|[аеуы])|рисун(?:ок|ке|ку|ка|ком))\s+(?P<number>\d+(?:[.-]\d+)*)(?!\d|[.-]\d)",
    re.I,
)


def caption_targets(tree, rendered):
    captions = {}
    for paragraph in core.xp(tree, "./w:body/w:p[w:pPr/w:pStyle[@w:val='CtrlAltT' or @w:val='CtrlAltR']]"):
        kind = "таблица" if core.style(paragraph) == "CtrlAltT" else "рисунок"
        text = norm(core.plain(paragraph)).lstrip("–-—‒−")
        literal = re.match(kind + r"(\d+(?:\.\d+)*)(?=[–—‒−-])", text)
        number = literal[1] if literal else None
        if not number and text:
            pattern = kind + r"(\d+(?:[.-]\d+)*?)[–—‒−-]?" + re.escape(text[:40])
            hits = set(re.findall(pattern, rendered))
            if len(hits) == 1:
                number = hits.pop()
        if number:
            captions.setdefault((kind, number), []).append((paragraph, literal is not None))
    return captions


def fix_restarted_table_numbers(source, pdf_path, output):
    """Keep automatic chapter table numbering independent of subsection lists."""
    with pdfplumber.open(pdf_path) as pdf:
        rendered = "\n".join(norm(page.extract_text() or "") for page in pdf.pages)
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        targets = caption_targets(tree, rendered)
        chapters = {}
        for (kind, number), captions in targets.items():
            chapter, separator, ordinal = number.rpartition(".")
            if kind == "таблица" and separator and chapter.isdecimal():
                chapters.setdefault(chapter, []).extend(
                    (paragraph, literal, int(ordinal)) for paragraph, literal in captions
                )
        affected = {
            chapter: entries for chapter, entries in chapters.items()
            if len({ordinal for _, _, ordinal in entries}) < len(entries)
            and not any(literal for _, literal, _ in entries)
        }
        if not affected:
            return 0
        numbering = core.read(archive, core.NUMBERING)
        abstracts = {core.val(elem, "abstractNumId"): elem for elem in numbering.findall(core.w("abstractNum"))}
        nums = {core.val(elem, "numId"): elem for elem in numbering.findall(core.w("num"))}
        next_abstract = max(map(int, abstracts), default=-1) + 1
        next_num = max(map(int, nums), default=0) + 1
        first_num = next(iter(nums.values()), None)
        if first_num is None:
            return 0

        positions = {paragraph: i for i, paragraph in enumerate(core.xp(tree, "./w:body/w:p"))}
        changed = 0
        for chapter, entries in affected.items():
            entries.sort(key=lambda entry: positions[entry[0]])
            if entries[0][2] != 1:
                continue
            levels = []
            for paragraph, _, _ in entries:
                props = core.one(paragraph, "./w:pPr/w:numPr")
                num_id = core.one(props, "./w:numId/@w:val") if props is not None else None
                if num_id not in nums or core.one(props, "./w:ilvl/@w:val") != "7":
                    break
                num = nums[num_id]
                abstract = abstracts.get(core.one(num, "./w:abstractNumId/@w:val"))
                if abstract is None or core.one(num, "./w:lvlOverride[@w:ilvl='7']/w:lvl") is not None:
                    break
                level = core.one(abstract, "./w:lvl[@w:ilvl='7']")
                if level is None or core.one(level, "./w:lvlText/@w:val") != "Таблица %1.%8":
                    break
                levels.append((props, level))
            if len(levels) != len(entries):
                continue
            level = deepcopy(levels[0][1])
            level.set(core.w("ilvl"), "0")
            for tag in ("lvlRestart", "pStyle"):
                child = level.find(core.w(tag))
                if child is not None:
                    level.remove(child)
            level.find(core.w("lvlText")).set(core.w("val"), f"Таблица {chapter}.%1")
            abstract = core.ET.Element(core.w("abstractNum"), {core.w("abstractNumId"): str(next_abstract)})
            abstract.append(level)
            first_num.addprevious(abstract)
            num = core.ET.Element(core.w("num"), {core.w("numId"): str(next_num)})
            num.append(core.property_node("abstractNumId", str(next_abstract)))
            numbering.findall(core.w("num"))[-1].addnext(num)
            for props, _ in levels:
                props.find(core.w("ilvl")).set(core.w("val"), "0")
                props.find(core.w("numId")).set(core.w("val"), str(next_num))
            next_abstract += 1
            next_num += 1
            changed += len(levels)
        if changed:
            core.write_package(archive, output, {
                core.MAIN: core.serialize(tree), core.NUMBERING: core.serialize(numbering),
            })
        return changed


def create_plain_references(tree, captions):
    bookmarks = core.xp(tree, ".//w:bookmarkStart")
    used_ids = {core.val(b, "id") for b in bookmarks}
    used_names = {core.val(b, "name") for b in bookmarks}
    anchors = {}
    count = 0
    for p in core.xp(tree, "./w:body/w:p[w:pPr/w:pStyle[@w:val='CtrlAlt0']]"):
        if core.xp(p, ".//w:fldChar|.//w:instrText"):
            continue
        for nodes in core.plain_run_groups(p):
            text = "".join(node.text or "" for node in nodes)
            edits = []
            for match in CROSS_REFERENCE.finditer(text):
                kind = "таблица" if match["kind"].casefold().startswith("таблиц") else "рисунок"
                targets = captions.get((kind, match["number"]), [])
                if len(targets) != 1:
                    continue
                paragraph, literal = targets[0]
                edits.append((match.start("number"),match.end("number"),paragraph,literal))
            if not edits:
                continue
            # Keep each number's original character formatting in the new field.
            boundaries = []
            offset = 0
            for node in nodes:
                end = offset + len(node.text or "")
                boundaries.append((offset,end,node))
                offset = end
            for left,right,caption,literal in reversed(edits):
                involved = [(start,end,node) for start,end,node in boundaries if start < right and end > left]
                if not involved or any(len(node.getparent().findall(core.w("t"))) != 1 for _,_,node in involved):
                    continue
                if caption not in anchors:
                    serial = 1
                    while str(serial) in used_ids or f"_KdfpRef{serial}" in used_names:
                        serial += 1
                    anchor = f"_KdfpRef{serial}"
                    used_ids.add(str(serial))
                    used_names.add(anchor)
                    start = core.ET.Element(core.w("bookmarkStart"), {
                        core.w("id"):str(serial), core.w("name"):anchor,
                    })
                    caption.insert(1 if caption.find(core.w("pPr")) is not None else 0,start)
                    core.ET.SubElement(caption,core.w("bookmarkEnd"),{core.w("id"):str(serial)})
                    anchors[caption] = anchor
                anchor = anchors[caption]
                # Word and LibreOffice expand numbered REF fields differently.
                # The verified numeric label remains clickable through the bookmark.
                field = core.ET.Element(core.w("hyperlink"), {core.w("anchor"): anchor})
                first_run = involved[0][2].getparent()
                first_run.addnext(field)
                for start,end,node in involved:
                    text = node.text or ""
                    selected = deepcopy(node.getparent())
                    core.one(selected, "./w:t").text = text[max(left-start,0):right-start]
                    field.append(selected)
                    if end > right and text[right-start:]:
                        tail = deepcopy(node.getparent())
                        core.one(tail, "./w:t").text = text[right-start:]
                        field.addnext(tail)
                    node.text = text[:max(left-start,0)]
                    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    if end > right and text[right-start:]:
                        core.one(tail, "./w:t").set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                count += 1
    return count


def repair_references(source, pdf_path, output):
    with pdfplumber.open(pdf_path) as pdf:
        body = "\n".join(norm(p.extract_text() or "") for p in pdf.pages)
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        captions = caption_targets(tree, body)
        numbers = {}
        for (_,number), targets in captions.items():
            for paragraph,_ in targets:
                for bookmark in core.xp(paragraph, "./w:bookmarkStart"):
                    numbers[core.val(bookmark,"name")] = number

        missing = core.broken_link_names(tree)
        instructions = " ".join(core.xp(tree,".//w:instrText/text()|.//w:fldSimple/@w:instr"))
        uses = re.findall(r"\bREF\s+([A-Za-z_][A-Za-z0-9_]*)",instructions)
        recovered, static = [], []

        def link(paragraph, instruction, runs):
            ref = re.search(r"\bREF\s+(\w+)", instruction)
            if not ref or "\\t" not in instruction:
                return None
            if len(runs) != 1 or len(core.xp(runs[0],"./w:t")) != 1:
                return None
            name = ref[1]
            if name in missing and name not in numbers:
                cached = core.flat(core.plain(runs[0]))
                if not re.fullmatch(r"\d+(?:\.\d+)*",cached):
                    return None
                kinds = {"таблица" if m["kind"].casefold().startswith("таблиц") else "рисунок"
                         for m in CROSS_REFERENCE.finditer(core.plain(paragraph)) if m["number"]==cached}
                choices = [p for kind in kinds for p,_ in captions.get((kind,cached),[])]
                if len(kinds)==1 and len(choices)==1 and uses.count(name)==1:
                    core.add_paragraph_bookmark(tree,choices[0],name)
                    numbers[name] = cached
                    recovered.append((name,cached))
                else:
                    static.append((name,cached))
                    return deepcopy(runs[0])
            if name not in numbers:
                return None
            hyperlink = core.ET.Element(core.w("hyperlink"), {core.w("anchor"):name})
            run = deepcopy(runs[0])
            core.one(run,"./w:t").text = numbers[ref[1]]
            hyperlink.append(run)
            return hyperlink

        count = 0
        for p in core.xp(tree,"./w:body/w:p"):
            for field in core.xp(p,"./w:fldSimple"):
                replacement = link(p,core.val(field,"instr") or "",core.xp(field,"./w:r"))
                if replacement is not None:
                    p.replace(field,replacement)
                    count += 1
            start = None
            for run in core.xp(p,"./w:r"):
                action = core.val(core.one(run,"./w:fldChar"),"fldCharType")
                if action == "begin":
                    start, instruction, values, separated = run, "", [], False
                elif start is not None and action == "separate":
                    separated = True
                elif start is not None and action == "end":
                    chunk = list(p)[p.index(start):p.index(run)+1]
                    if all(x.tag == core.w("r") and not core.xp(x,"./*[not(self::w:rPr or self::w:t or self::w:fldChar or self::w:instrText)]") for x in chunk):
                        replacement = link(p,instruction,values)
                        previous = start.getprevious()
                        if replacement is None and not values and previous is not None and previous.tag == core.w("r"):
                            # A literal number can precede a REF with an empty cache.
                            # Keep its formatting and target, but print the number only once.
                            ref = re.search(r"\bREF\s+(\w+)",instruction)
                            text = core.plain(previous)
                            simple = not core.xp(previous,"./*[not(self::w:rPr or self::w:t)]")
                            if (ref and "\\t" in instruction and simple and len(core.xp(previous,"./w:t"))==1
                                    and text and numbers.get(ref[1]) == text):
                                replacement = core.ET.Element(core.w("hyperlink"),{core.w("anchor"):ref[1]})
                                replacement.append(deepcopy(previous))
                                chunk.insert(0,previous)
                        if replacement is not None:
                            start.addprevious(replacement)
                            for item in chunk:
                                p.remove(item)
                            count += 1
                    start = None
                elif start is not None and separated and core.plain(run):
                    values.append(run)
                elif start is not None and not separated:
                    instruction += "".join(core.xp(run,"./w:instrText/text()"))
        created = create_plain_references(tree, captions)
        if count or created:
            core.write_package(archive,output,{core.MAIN:core.serialize(tree)})
    return count, created, recovered, static


def format_continuation(paragraph):
    core.set_property(paragraph, "pStyle", core.property_node("pStyle", "CtrlAlt0"))
    core.set_property(paragraph, "jc", core.property_node("jc","left"))
    core.set_property(paragraph, "ind", core.ET.Element(core.w("ind"), {
        core.w("firstLine"):"0", core.w("left"):"0", core.w("right"):"0",
    }))
    for run in core.xp(paragraph, "./w:r[w:t]"):
        props = run.find(core.w("rPr"))
        if props is None:
            props = core.ET.Element(core.w("rPr"))
            run.insert(0,props)
        for override in core.xp(props, "./w:b|./w:bCs|./w:rFonts|./w:sz|./w:szCs"):
            props.remove(override)
        for tag in ("i","iCs"):
            core.replace_child(props,tag,core.property_node(tag,"1"),
                               ("iCs","color","sz","szCs","lang"))


def visible_title(pdf_path, page, index, name, size):
    import pypdfium2

    title = norm(name)
    if not title:
        return False
    stream = []
    chars = []
    for char in page.chars:
        if abs(char["size"]-size) < .1:
            for letter in norm(char["text"]):
                stream.append(letter)
                chars.append(char)
    start = "".join(stream).find(title)
    if start < 0:
        return False
    # A Word PDF can retain text from a cropped title cell in its text layer.
    # Check that each line also contains visible ink in the rendered page.
    lines = {}
    for char in chars[start:start+len(title)]:
        if char["text"].isalnum():
            lines.setdefault(round(char["top"]), []).append(char)
    with pypdfium2.PdfDocument(pdf_path) as images:
        pdf_page = images[index]
        scale = 1.5
        bitmap = pdf_page.render(scale=scale)
        raster = bitmap.to_pil().convert("L")
        try:
            for line in lines.values():
                visible = 0
                for c in line:
                    rect = (int(c["x0"]*scale),int(c["top"]*scale),
                            round(c["x1"]*scale),round(c["bottom"]*scale))
                    ink = raster.crop(rect).histogram()
                    visible += sum(ink[:185]) >= 4
                if visible < len(line) * .8:
                    return False
        finally:
            bitmap.close()
            pdf_page.close()
    return bool(lines)


def title_overflows(pdf_path, source, index, name, size):
    """Check analogous opening leaf before trying the 14 pt fallback."""
    if not name:
        return False
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        table = core.xp(tree,"./w:body/w:tbl")[index]
        dates = [core.plain(p) for p in core.xp(table,"./w:tr/w:tc/w:p")
                 if "КЕМЕРОВО" in core.title(p)]
    if len(dates) != 1:
        return False
    with pdfplumber.open(pdf_path) as pdf:
        if index+1 >= len(pdf.pages):
            return False
        page = pdf.pages[index]
        current = norm(page.extract_text() or "")
        following = norm(pdf.pages[index+1].extract_text() or "")
        date = norm(dates[0])
        prefix = norm(name)[:45]
        return prefix in current and (
            (date not in current and date in following) or not visible_title(pdf_path,page,index,name,size)
        )


def verify(pdf_path, names, sizes=(16,16)):
    errors = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, name in enumerate(names):
            if i>=len(pdf.pages) or not visible_title(pdf_path,pdf.pages[i],i,name,sizes[i]):
                errors.append(f"Название объекта на листе {i+1} видно не полностью в {sizes[i]} пт.")
        for i, page in enumerate(pdf.pages, 1):
            for line in page.extract_text_lines(return_chars=True):
                if re.match(r"^Продолжение таблицы\s+\d", line["text"].strip(), re.I):
                    if line["x0"] > page.width * .25 or not any(
                        "italic" in char["fontname"].lower() or "oblique" in char["fontname"].lower()
                        for char in line["chars"]
                    ):
                        errors.append(f"Лист {i}: подпись продолжения должна быть слева, курсивом.")
            if re.search(r"\b(?:таблиц[еуы]|рисунк[еуам])[^\S\n]+(?:Таблица|Рисунок)\s+\d", page.extract_text() or "", re.I):
                errors.append(f"Дублированная подпись в перекрёстной ссылке, лист {i}.")
    return errors


def is_number_row(row, count):
    cells = row.findall(core.w("tc"))
    span = sum(int(core.one(cell, "./w:tcPr/w:gridSpan/@w:val", "1")) for cell in cells)
    return span == count and bool(core.column_number_values(row))


def trim_existing_continuations(tree):
    changed = 0
    previous = None
    for table in core.xp(tree, "./w:body/w:tbl"):
        rows = table.findall(core.w("tr"))
        if not rows:
            previous = None
            continue
        preceding = table.getprevious()
        caption_row = core.title(rows[0]).startswith("ПРОДОЛЖЕНИЕ ТАБЛИЦЫ ")
        caption = caption_row or (preceding is not None and preceding.tag == core.w("p")
                                  and core.title(preceding).startswith("ПРОДОЛЖЕНИЕ ТАБЛИЦЫ "))
        grid = core.xp(table, "./w:tblGrid/w:gridCol")
        if not caption:
            previous = None
            if preceding is not None and core.style(preceding) == "CtrlAltT":
                for i, row in enumerate(rows[:5]):
                    if is_number_row(row, len(grid)) and i > 0:
                        previous = rows[:i]
                        break
            continue
        if not previous:
            continue
        start = int(caption_row)
        headers = rows[start:start+len(previous)]
        number_at = start + len(previous)
        if number_at >= len(rows) or not is_number_row(rows[number_at], len(grid)):
            continue
        def content(row):
            return [(core.flat(core.plain(cell)), core.protected(cell)[3])
                    for cell in row.findall(core.w("tc"))]
        if [content(row) for row in headers] != [content(row) for row in previous]:
            continue
        if any(core.xp(row, ".//w:bookmarkStart|.//w:bookmarkEnd|.//w:fldChar|.//w:fldSimple|.//w:drawing|.//w:commentReference|.//w:commentRangeStart|.//w:commentRangeEnd")
               for row in headers):
            continue
        for row in headers:
            table.remove(row)
        changed += 1
    return changed


def add_number_row(table, headers, sample):
    grid = core.xp(table,"./w:tblGrid/w:gridCol")
    if len(grid) < 2:
        return False
    rows = table.findall(core.w("tr"))
    if any(is_number_row(rows[i], len(grid)) for i in headers):
        return True
    row = deepcopy(sample)
    for cell in row.findall(core.w("tc")):
        row.remove(cell)
    sample_cell = sample.find(core.w("tc"))
    # Word may keep extra grid lines inside merged cells. Only number
    # boundaries that actually occur in the header or data.
    widths = [int(core.val(col, "w") or 0) for col in grid]
    boundaries = {0, len(grid)}
    for source_row in rows:
        for start, end, _ in core.cell_ranges(source_row):
            if end > len(grid):
                return False
            boundaries.update((start, end))
    edges = sorted(boundaries)
    for number, (start, end) in enumerate(zip(edges, edges[1:]), 1):
        cell = deepcopy(sample_cell)
        width = core.one(cell, "./w:tcPr/w:tcW")
        width.set(core.w("w"), str(sum(widths[start:end])))
        if end - start > 1:
            width.addnext(core.property_node("gridSpan", str(end-start)))
        width.set(core.w("type"),"dxa")
        for marker in core.xp(cell,".//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference"):
            marker.getparent().remove(marker)
        core.one(cell, ".//w:t").text = str(number)
        row.append(cell)
    for element in row.iter():
        for attr in list(element.attrib):
            if attr.endswith(("}paraId","}textId")):
                del element.attrib[attr]
    rows[headers[-1]].addnext(row)
    return True


def template_number_row():
    with ZipFile(core.TEMPLATE) as archive:
        tree = core.read(archive, core.MAIN)
    for p in core.xp(tree, "./w:body/w:p"):
        if core.title(p).startswith("ПРОДОЛЖЕНИЕ ТАБЛИЦЫ"):
            table = core.next_table(p)
            if table is not None:
                for row in table.findall(core.w("tr")):
                    if is_number_row(row, len(core.xp(table,"./w:tblGrid/w:gridCol"))):
                        return row
    raise ValueError("В шаблоне не найдена строка нумерации граф.")


def repeat_header(row):
    props = row.find(core.w("trPr"))
    if props is None:
        props = core.ET.Element(core.w("trPr"))
        row.insert(0, props)
    core.replace_child(props, "tblHeader", core.property_node("tblHeader","1"),
                       ("tblCellSpacing","jc","hidden","ins","del","trPrChange"))


def repeated_caption(caption, table):
    row = core.ET.Element(core.w("tr"))
    repeat_header(row)
    cell = core.ET.SubElement(row,core.w("tc"))
    props = core.ET.SubElement(cell,core.w("tcPr"))
    columns = core.xp(table,"./w:tblGrid/w:gridCol")
    core.ET.SubElement(props,core.w("tcW"), {
        core.w("w"): str(sum(int(core.val(col,"w")) for col in columns)), core.w("type"): "dxa",
    })
    core.ET.SubElement(props,core.w("gridSpan"),{core.w("val"):str(len(columns))})
    borders = core.ET.SubElement(props,core.w("tcBorders"))
    for name in ("top","left","bottom","right"):
        core.ET.SubElement(borders,core.w(name),{core.w("val"):"nil"})
    for key in ("pageBreakBefore","keepNext"):
        marker = core.one(caption,f"./w:pPr/w:{key}")
        if marker is not None:
            marker.getparent().remove(marker)
    cell.append(caption)
    return row


def has_authored_continuation(table, number):
    following = core.neighbor(table, 1)
    while following is not None and following.tag == core.w("p") and not core.flat(core.plain(following)):
        if core.xp(following, "./w:pPr/w:sectPr|.//w:drawing|.//w:pict|.//w:object"):
            return False
        following = core.neighbor(following, 1)
    if following is None:
        return False
    if following.tag == core.w("tbl"):
        following = core.one(following, "./w:tr[1]/w:tc[1]/w:p[1]")
    return following is not None and bool(re.fullmatch(
        r"продолжение\s+таблицы\s+" + re.escape(number),
        core.flat(core.plain(following)), re.I))


TABLE_NUMBER = r"(?:[а-яёa-z]\.\d+|\d+(?:[.-]\d+)*)"


def table_pattern(label, number=None):
    text = norm(label).strip("–-‒—")
    literal = re.match(r"таблица(\d+(?:\.\d+)*)[–—‒−-]", text)
    if literal:
        number = number or literal[1]
        text = text[literal.end():]
    token = re.escape(number.casefold()) if number else TABLE_NUMBER
    return rf"таблица({token})[–—‒−-]?" + re.escape(text[:55])


def page_grids(page):
    # Full-width horizontal rules delimit indivisible groups, including vertical merges.
    lines = [e for e in page.horizontal_edges if 60 < e["top"] < page.height - 52]
    minimum = max(page.width * .78, max((e["width"] for e in lines), default=0) - 3)
    edges = sorted({round(e["top"], 1) for e in lines if e["width"] >= minimum})
    return [v for i,v in enumerate(edges) if not i or v - edges[i-1] > 1]


def grid_cut(rows, headers, start, grids, pages):
    if start+1 >= len(grids) or not grids[start+1] or grids[start+1][0] > 90:
        return None
    bounds = grids[start]
    if len(bounds) < 2 or not grids[start+1]:
        return None
    words = pages[start+1][1]
    top = "".join(norm(x["text"]) for x in words if 60 < x["top"] < 175)
    keys = [norm(core.plain(p))[:7] for p in core.xp(rows[0], ".//w:p") if len(norm(core.plain(p))) >= 5]
    if not any(k in top for k in keys):
        return None
    # Work backwards from the last grid on the page. A caption separates adjacent tables.
    first = len(bounds)-1
    while first and not any(bounds[first-1] < x["top"] < bounds[first] and x["x0"] < 90 and
                            norm(x["text"]) == "таблица" for x in pages[start][1]):
        first -= 1
    safe = [i for i,r in enumerate(rows) if not core.xp(r,"./w:tc/w:tcPr/w:vMerge[not(@w:val='restart')]")]
    groups = len(bounds)-first-1
    if groups < 1 or groups >= len(safe):
        return None
    if groups > 1 and safe[groups] > len(headers)+1 and safe[groups-1] > len(headers):
        # Reserve one row at a tight boundary for Word's different wrapping.
        if bounds[-1] > 720 or safe[groups] - safe[groups-1] > 1:
            groups -= 1
    return safe[groups]


def group_rows(rows):
    for i in range(len(rows)-1):
        if core.xp(rows[i+1], "./w:tc/w:tcPr/w:vMerge[not(@w:val='restart')]"):
            for p in core.xp(rows[i], "./w:tc/w:p"):
                core.set_property(p,"keepNext",core.property_node("keepNext","1"))


def merged_overflow_cut(rows, first, cut, next_page, current_page):
    """The first visible item number can follow a partial vertical merge.
    Match its trailing cells before moving the entire group to the next page.
    """
    if cut <= first + 1:
        return cut
    start = cut - 1
    while start > first and core.xp(rows[start], "./w:tc/w:tcPr/w:vMerge[not(@w:val='restart')]"):
        start -= 1
    if start == first or start == cut - 1:
        return cut
    for row in rows[start+1:cut]:
        for cell in row.findall(core.w("tc")):
            key = norm(core.plain(cell))
            if len(key) >= 5 and key in next_page and key not in current_page:
                return start
    return cut


def split_continuations(source, pdf_path, output, prepare=False):
    with pdfplumber.open(pdf_path) as pdf:
        grids = [page_grids(page) for page in pdf.pages]
        pages = [(norm(page.extract_text() or ""), page.extract_words(),
                  norm(page.crop((max(0, page.width * 0.045),65,135,page.height-75)).extract_text() or ""))
                 for page in pdf.pages]
    labels = []
    sample_number_row = template_number_row()
    with ZipFile(source) as archive:
        tree = core.read(archive, core.MAIN)
        for title in core.xp(tree, "./w:body/w:p"):
            if core.style(title) != "CtrlAltT":
                continue
            table = core.next_table(title)
            if table is None:
                continue
            rows = table.findall(core.w("tr"))
            if not rows:
                continue
            headers = sorted(core.first_header_rows(rows))
            if not headers or headers != list(range(len(headers))):
                continue
            grid_count = len(core.xp(table, "./w:tblGrid/w:gridCol"))
            numbered_headers = [i for i in headers if is_number_row(rows[i], grid_count)]
            repeat_full_header = len(headers) - len(numbered_headers) > 4

            pattern = table_pattern(core.plain(title))
            starts = [i for i,(text,_,_) in enumerate(pages) if re.search(pattern,text) and "....." not in text]
            if len(starts) != 1:
                continue
            start = starts[0]
            phrases = [norm(core.plain(p)) for p in core.xp(rows[0], ".//w:p")]
            phrases += [norm(" ".join(core.flat(core.plain(p)).split()[:2]))
                        for p in core.xp(rows[0], ".//w:p")]
            phrases += [norm(word) for p in core.xp(rows[0], ".//w:p")
                        for word in re.findall(r"[А-Яа-яЁё]{9,}",core.plain(p))]
            anchor = next((p for p in phrases if len(p)>=9 and p in pages[start][0]
                           and start+1<len(pages) and p in pages[start+1][0]), "")
            number = re.search(pattern, pages[start][0])
            if not number:
                continue
            after_title = pages[start][0][number.end():]
            table_id = number[1].upper()
            if has_authored_continuation(table, table_id):
                continue
            ids = {core.flat(core.plain(row.find(core.w("tc")))):i
                   for i,row in enumerate(rows) if i not in headers and row.find(core.w("tc")) is not None}
            data_starts = {i for i,row in enumerate(rows) if i not in headers
                           and row.find(core.w("tc")) is not None
                           and core.flat(core.plain(row.find(core.w("tc")))).isdigit()}
            restarted = len(data_starts) > sum(token.isdigit() for token in ids)
            # Local item numbers restart in each group. Identify the first
            # visible row by its unique description, including subtotal rows.
            descriptions = {}
            if restarted:
                for i,row in enumerate(rows):
                    if i in headers:
                        continue
                    cells = row.findall(core.w("tc"))
                    if len(cells)>1:
                        label = norm(core.plain(cells[1]))[:18]
                        if len(label)>=10:
                            descriptions.setdefault(label,[]).append(i)
            row_labels = {}
            for index, row in enumerate(rows):
                cell = row.find(core.w("tc"))
                if index in headers or cell is None:
                    continue
                label = norm(core.plain(cell))[:20]
                if len(label) >= 14:
                    row_labels.setdefault(label, []).append(index)
            special = "-" in table_id or table_id[0].isalpha()
            later = core.one(title, "following-sibling::w:p[w:pPr/w:pStyle/@w:val='CtrlAltT'][1]") if special else None
            if later is not None and core.flat(core.plain(later)) and re.search(table_pattern(core.plain(later)), after_title):
                continue
            measured = grid_cut(rows, headers, start, grids, pages) if special else None
            cuts = [measured] if measured is not None and measured > len(headers) else []
            first_row_on_next_page = False
            if measured is not None and measured <= len(headers):
                first_row_on_next_page = True
            for text, words, left_text in ([] if measured is not None else pages[start+1:]):
                repeated = bool(anchor and anchor in text)
                visible = [indices[0] for label, indices in row_labels.items()
                           if len(indices) == 1 and label in text and label not in pages[start][0]
                           and indices[0] > (cuts[-1] if cuts else len(headers)-1)]
                if not repeated and (data_starts or len(visible) < 2):
                    break
                tokens = [w["text"] for w in words if 60 < w["x0"] < 77 and 65 < w["top"] < 740
                          and w["text"].isdigit() and w["text"] in ids]
                if restarted:
                    hits = [indices[0] for label,indices in descriptions.items()
                            if len(indices)==1 and label in text and indices[0] > (cuts[-1] if cuts else len(headers)-1)]
                    if not hits:
                        break
                    cut = min(hits)
                elif len(visible) >= 2 and not data_starts:
                    cut = min(visible)
                    anchor = ""
                elif tokens and data_starts:
                    cut = ids[tokens[0]]
                elif not data_starts:
                    hits = [index for value, index in ids.items()
                            if len(norm(value)) >= 12 and norm(value)[:16] in left_text]
                    if not hits:
                        break
                    cut = min(hits)
                else:
                    # A continuation can start with totals or a merged summary
                    # that has no numeric identifier in the first column.
                    hits = []
                    for index, row in enumerate(rows):
                        if index <= (cuts[-1] if cuts else len(headers)):
                            continue
                        for cell in row.findall(core.w("tc")):
                            value = norm(core.plain(cell))
                            if len(value)>=18 and value[:18] in text:
                                hits.append(index)
                                break
                    if not hits:
                        break
                    cut = min(hits)
                # An empty separator can overflow alone with the repeated
                # header. Move its preceding item with it on a restarted list.
                if restarted and cut > len(headers)+2 and core.empty_cover_spacer(rows[cut-1]) and cut-2 in data_starts:
                    cut -= 2
                while cut>len(headers) and core.xp(rows[cut],".//w:vMerge[not(@w:val='restart')]"):
                    cut -= 1
                if not cuts and repeated:
                    cut = merged_overflow_cut(rows, len(headers), cut, text, pages[start][0])
                if not prepare and first_row_on_next_page and not cuts and cut - 1 in data_starts:
                    previous = cut - 1
                    if previous > (cuts[-1] if cuts else len(headers)) and not core.xp(
                        rows[previous], ".//w:vMerge[not(@w:val='restart')]"
                    ):
                        cut = previous
                if cut <= (cuts[-1] if cuts else len(headers)):
                    if not cuts and cut == len(headers) and not core.xp(table,".//w:vMerge"):
                        first_row_on_next_page = True
                    continue
                cuts.append(cut)
            if (not cuts and not first_row_on_next_page) or core.xp(table,"./w:tblPr/w:tblpPr"):
                continue
            copied_headers = headers if repeat_full_header else numbered_headers
            if any(core.xp(rows[i],".//w:bookmarkStart|.//w:bookmarkEnd|.//w:fldChar|.//w:fldSimple|.//w:drawing|.//w:commentReference") for i in copied_headers):
                continue
            if prepare:
                if first_row_on_next_page and not cuts:
                    core.set_property(title, "pageBreakBefore", core.property_node("pageBreakBefore","1"))
                    core.set_property(title, "keepNext", core.property_node("keepNext","1"))
                    labels.append((core.flat(core.plain(title)),table_id,0,anchor))
                    continue
                if not add_number_row(table, headers, sample_number_row):
                    continue
                if not anchor:
                    for index in headers:
                        repeat_header(rows[index])
                data_merges = any(core.xp(row, ".//w:vMerge") for row in rows[len(headers):])
                if first_row_on_next_page or (cuts[0] == len(headers)+1 and not data_merges):
                    core.set_property(title, "pageBreakBefore", core.property_node("pageBreakBefore", "1"))
                    core.set_property(title, "keepNext", core.property_node("keepNext", "1"))
                    for row in rows[len(headers):]:
                        core.keep_table_row(row)
                labels.append((core.flat(core.plain(title)),table_id,0,anchor))
                continue
            # Long merged tables can gain pages after the caption is added.
            # Put the caption and numbered header into the repeated block so
            # Word itself repeats them on every actual overflow page.
            if not numbered_headers:
                continue
            if first_row_on_next_page:
                # The numbering row may change where Word puts the caption.
                # Place the caption and table at the start of the first data page.
                core.set_property(title, "pageBreakBefore", core.property_node("pageBreakBefore","1"))
                core.set_property(title, "keepNext", core.property_node("keepNext","1"))
            continuation_headers = headers if repeat_full_header else numbered_headers
            repeating = (special and len(rows) > 25) or (bool(core.xp(table, ".//w:vMerge")) and (len(rows) > 30 or len(cuts) >= 5))
            if repeating:
                cuts = cuts[:1]
            current = table
            for a,b in zip(cuts,cuts[1:]+[len(rows)]):
                caption = core.new_para("CtrlAlt0")
                for prop,value in (("pageBreakBefore","1"),("keepNext","1"),("jc","left")):
                    core.set_property(caption,prop,core.property_node(prop,value))
                run = core.ET.SubElement(caption,core.w("r"))
                core.ET.SubElement(run,core.w("t")).text = f"Продолжение таблицы {table_id}"
                format_continuation(caption)
                part = core.ET.Element(core.w("tbl"))
                for prop in ("tblPr","tblGrid"):
                    node = table.find(core.w(prop))
                    if node is not None:
                        part.append(deepcopy(node))
                if repeating:
                    part.append(repeated_caption(caption, part))
                    group_rows(rows[a:b])
                for i in continuation_headers:
                    header = deepcopy(rows[i])
                    if repeating:
                        repeat_header(header)
                    for p in core.xp(header,".//w:p"):
                        for attr in list(p.attrib):
                            if attr.endswith(("}paraId","}textId")):
                                del p.attrib[attr]
                    part.append(header)
                for row in rows[a:b]:
                    part.append(row)
                if repeating:
                    page_break = core.new_para("CtrlAlt0", with_break=True)
                    spacing = core.ET.Element(core.w("spacing"), {
                        core.w("before"):"0", core.w("after"):"0",
                        core.w("line"):"20", core.w("lineRule"):"exact",
                    })
                    core.set_property(page_break,"spacing",spacing)
                    current.addnext(page_break)
                    page_break.addnext(part)
                else:
                    current.addnext(caption)
                    caption.addnext(part)
                current = part
            labels.append((core.flat(core.plain(title)),table_id,-1 if repeating else len(cuts),anchor))
        if labels:
            core.write_package(archive, output, {core.MAIN: core.serialize(tree)})
    return labels


def verify_continuations(pdf_path, records, source=None):
    existing = {}
    if source is not None:
        with ZipFile(source) as archive:
            document = core.read(archive, core.MAIN)
        for paragraph in core.xp(document, "./w:body/w:p|./w:body/w:tbl/w:tr[1]/w:tc/w:p"):
            match = re.fullmatch(r"продолжение\s+таблицы\s+(" + TABLE_NUMBER + ")",
                                 core.flat(core.plain(paragraph)), re.I)
            if match:
                total, repeating = existing.get(match[1], (0, False))
                inside_table = paragraph.getparent().tag == core.w("tc")
                existing[match[1]] = (total + 1, repeating or inside_table)
    with pdfplumber.open(pdf_path) as pdf:
        raw_pages = [p.extract_text() or "" for p in pdf.pages]
    pages = [norm(text) for text in raw_pages]
    errors = []
    for label, number, count, anchor in records:
        pattern = table_pattern(label, number)
        start = next((i for i, page in enumerate(pages) if "....." not in page and re.search(pattern,page)), None)
        if start is None:
            errors.append(f"Таблица {number}: заголовок после верстки не найден.")
            continue
        caption_pattern = r"^[ \t]*продолжение[ \t]+таблицы[ \t]+" + re.escape(number) + r"(?![.\d])"
        printed = 0
        for i in range(start+1,len(pages)):
            caption = re.search(caption_pattern, raw_pages[i], re.IGNORECASE | re.MULTILINE)
            if caption:
                printed += 1
                following = raw_pages[i][caption.end():].splitlines()[1:20]
                if not any(len(tokens) > 1 and tokens == [str(k) for k in range(1,len(tokens)+1)]
                           for tokens in map(str.split, following)):
                    errors.append(f"Таблица {number}: на листе {i+1} отсутствует строка номеров граф.")
            elif anchor and anchor in pages[i] and not re.search(r"^\s*таблица\s+" + TABLE_NUMBER,
                                                                  raw_pages[i], re.I | re.M):
                errors.append(f"Таблица {number}: на листе {i+1} отсутствует подпись продолжения.")
            else:
                break
        documented, repeats = existing.get(number, (0, False))
        expected = max(1 if count < 0 else count, documented)
        if printed < expected or (count >= 0 and not repeats and printed > expected):
            qualifier = "не менее " if count < 0 or repeats else ""
            errors.append(f"Таблица {number}: подписи продолжения после листа {start+1}. "
                          f"Ожидалось {qualifier}{expected}, найдено {printed}.")
    return errors
