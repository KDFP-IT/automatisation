"""Import paired, nested PVG title sheets into the pinned KDFP template."""
from copy import deepcopy
import re
import check_pd as c
from check_pd import w, xp, one, plain, flat, title

RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def remove(node, query):
    for child in xp(node, query):
        child.getparent().remove(child)


def fields(cover):
    sheets = xp(cover, "./w:sdtContent/w:tbl")
    if len(sheets) != 2 or not all(xp(t, ".//w:tbl") for t in sheets):
        return
    if xp(cover, ".//w:drawing|.//w:pict|.//w:object|.//w:del|.//w:ins|.//w:commentReference|.//w:highlight"):
        return
    a, b = [[plain(p).strip() for p in xp(t, ".//w:p") if flat(plain(p))] for t in sheets]
    if len(a) != 12 or len(b) != 16 or a != b[:7] + b[11:]:
        return
    if "".join(plain(cover).split()) != "".join("".join(a+b).split()):
        return
    if not (flat(a[0]).lower().startswith("заказчик") and flat(a[3]).lower() == "проектная документация"
            and flat(a[6]).lower().startswith("том") and re.fullmatch(r"\d{4}", a[-1])
            and re.sub(r"[\s.]", "", "".join(a[7:11])).lower() == "изм№докподписьдата"
            and "директор" in b[7].lower() and "инженер проекта" in b[9].lower()):
        return
    return b


def clean(node):
    node = deepcopy(node)
    remove(node, ".//w:bookmarkStart|.//w:bookmarkEnd|.//w:proofErr|.//w:commentRangeStart|"
                 ".//w:commentRangeEnd|.//w:commentReference|.//w:highlight|.//w:lastRenderedPageBreak")
    return node


def replace_text(node, value):
    texts = xp(node, ".//w:t")
    texts[0].text = value
    for t in texts[1:]:
        t.getparent().remove(t)
    remove(node, ".//w:br")


def covers(sample, data):
    # Row positions are specific to the SHA-verified template, not the incoming document.
    blocks = [clean(x) for x in sample[:5]]
    for sheet, offset in ((blocks[0], 0), (blocks[3], 1)):
        rows = sheet.findall(w("tr"))
        for index, value in [(9, data[2]), (13, data[4]), (14, ""), (16, data[5]),
                             (18, data[6]), (28, "Кемерово, " + data[-1])]:
            replace_text(rows[index + offset], value)
    replace_text(rows[7], data[1])
    for index, pair in [(23, data[7:9]), (25, data[9:11])]:
        for cell, value in zip(rows[index].findall(w("tc")), pair, strict=True):
            replace_text(cell, value)
    return blocks


def stationery(parts, ref, src, tmpl, data, ids, blocks):
    assets = {}
    for part in ids:
        path = "word/" + part
        root = parts[path] = clean(ref[path])
        if part in ("header3.xml", "footer2.xml"):
            replace_text(one(root, "./w:tbl/w:tr/w:tc/w:p"), data[5 if part.startswith("header") else 2])
        rel = "word/_rels/" + part + ".rels"
        if rel in tmpl.namelist():
            links = c.read(tmpl, rel)
            for link in links:
                image = link.get("Target")
                target = "media/kdfp-" + image.split("/")[-1]
                if "word/" + target in src.namelist():
                    raise ValueError("В документе уже есть ресурс макета " + target)
                assets["word/" + target] = tmpl.read("word/" + image)
                link.set("Target", target)
            assets[rel] = c.serialize(links)
    for p, header in [(blocks[2], "header1.xml"), (blocks[4], "header2.xml")]:
        one(p, ".//w:headerReference").set(RID, ids[header])
    one(blocks[4], ".//w:footerReference").set(RID, ids["footer1.xml"])
    for index, section in enumerate(xp(parts[c.MAIN], "./w:body/w:p/w:pPr/w:sectPr|./w:body/w:sectPr")):
        remove(section, "./w:headerReference|./w:footerReference|./w:titlePg")
        for pos, part in enumerate(["header3.xml", "footer2.xml"]):
            node = c.ET.Element(w("headerReference" if pos == 0 else "footerReference"))
            node.set(w("type"), "default")
            node.set(RID, ids[part])
            section.insert(pos, node)
        margins = section.find(w("pgMar"))
        if margins is not None:
            margins.set(w("header"), "709")
            margins.set(w("footer"), "567")
        if not index:
            num = section.find(w("pgNumType"))
            if num is None:
                num = c.ET.Element(w("pgNumType"))
                section.insert(section.index(section.find(w("cols"))) if section.find(w("cols")) is not None else len(section), num)
            num.set(w("start"), "2")
    return assets


def caption_lists(body, numbering):
    """Keep chapter counters independent of intervening subheadings in both renderers."""
    labels = {}
    for row in xp(body, "./w:sdt//w:p[.//w:tab]"):
        ref = re.search(r"\bPAGEREF\s+(\w+)", "".join(xp(row, ".//w:instrText/text()")))
        label = re.match(r"(Таблица|Рисунок)\s+(\d+)-(\d+)(?:\s|$)",
                         flat("".join(xp(row, ".//w:t/text()")[:-1])))
        if ref and label:
            labels[ref[1]] = label.groups()
    nums = {c.val(n, "numId"): n for n in numbering.findall(w("num"))}
    definitions = {c.val(n, "abstractNumId"): n for n in numbering.findall(w("abstractNum"))}
    groups = {}
    for p in body.findall(w("p")):
        kind = {"CtrlAltT": "Таблица", "CtrlAltR": "Рисунок"}.get(c.style(p))
        if not kind:
            continue
        props = one(p, "./w:pPr/w:numPr")
        if props is None:
            continue
        uid, depth = c.val(props.find(w("numId"))), c.val(props.find(w("ilvl")))
        if uid not in nums or depth not in ("5","7") or xp(
                nums[uid], "./w:lvlOverride[w:lvl or w:startOverride/@w:val!='1']"):
            continue
        definition = definitions.get(c.val(nums[uid].find(w("abstractNumId"))))
        level = one(definition, f"./w:lvl[@w:ilvl='{depth}']") if definition is not None else None
        if level is None or flat(c.val(level.find(w("lvlText"))) or "") != f"{kind} %1-%{int(depth)+1}":
            continue
        hits = [labels[n] for n in xp(p, "./w:bookmarkStart/@w:name") if n in labels]
        if len(hits) != 1 or hits[0][0] != kind:
            return
        _, chapter, serial = hits[0]
        groups.setdefault((kind, chapter), []).append((props, int(serial), level))
    for i, ((kind, chapter), group) in enumerate(groups.items(), 1):
        if [x[1] for x in group] != list(range(1, len(group)+1)):
            continue
        aid, nid = str(max(map(int, definitions))+i), str(max(map(int, nums))+i)
        level = deepcopy(group[0][2])
        remove(level, "./w:lvlRestart|./w:pStyle")
        level.set(w("ilvl"), "0")
        level.find(w("lvlText")).set(w("val"), f"{kind}\u00a0{chapter}-%1")
        abstract = c.ET.Element(w("abstractNum"), {w("abstractNumId"): aid})
        abstract.append(level)
        next(iter(nums.values())).addprevious(abstract)
        num = c.ET.Element(w("num"), {w("numId"): nid})
        num.append(c.property_node("abstractNumId", aid))
        numbering.findall(w("num"))[-1].addnext(num)
        for props, _, _ in group:
            props.find(w("ilvl")).set(w("val"), "0")
            props.find(w("numId")).set(w("val"), nid)


def migrate(parts, ref, src, tmpl, table_style):
    body = one(parts[c.MAIN], "./w:body")
    if not len(body) or body[0].tag != w("sdt") or not xp(body[0], ".//w:docPartGallery[@w:val='Cover Pages']"):
        return {}, []
    data = fields(body[0])
    if not data:
        return {}, []
    slots = {"header1.xml", "header2.xml", "header3.xml", "footer1.xml", "footer2.xml"}
    ids = {x.get("Target"): x.get("Id") for x in c.read(src, "word/_rels/document.xml.rels")
           if x.get("Target") in slots}
    old = c.styles(parts[c.STYLES])
    roles = {p: c.name(old[c.style(p)]) for p in body.findall(w("p")) if c.style(p) in old}
    if ids.keys() != slots or "!PVG-Заг1" not in roles.values():
        return {}, []
    # Do not disconnect unrelated headers, project-specific notes, or revision marks.
    headers = {flat(plain(t)) for k, t in parts.items() if k.startswith("word/header")}
    footers = {flat(plain(t)) for k, t in parts.items() if k.startswith("word/footer")}
    if (headers - {"", flat(data[2])} or flat(data[2]) not in headers
            or not any(data[5] in f for f in footers)
            or any(not re.fullmatch(r"\d*\s*" + re.escape(flat(data[5])), f) for f in footers if f)
            or any("word/" + part not in parts for part in slots)
            or not {"jpeg", "png"} <= {x.get("Extension") for x in c.read(src, "[Content_Types].xml")}):
        return {}, [c.Finding("Титульные листы", "Колонтитулы", "Реквизиты не совпадают с титулом",
                              "Сохранён исходный макет. Сверьте шифр и название объекта.", "не проверено")]
    refs = {c.val(n, "name") for n in xp(body[0], ".//w:bookmarkStart")}
    if any(key and key in (i.text or "") for i in xp(body,"./*[position()>1]//w:instrText") for key in refs):
        return {}, [c.Finding("Титульные листы", "Реквизиты", "Есть внешние ссылки на титул",
                              "Сохранён исходный блок с закладками.", "не проверено")]
    check = c.Check(True)
    if not c.catalog(check, parts, ref, table_style):
        return {}, []
    new = c.styles(ref[c.STYLES])
    for p, role in roles.items():
        target = {"!PVG-Заг": "Ctrl0", "!PVG-Заг (нет в содержании)": "Ctrl0", "!PVG-Прил АБВ": "CtrlAltP",
                  "!PVG-Заг1": "Ctrl1", "!PVG-Заг2": "2Ctrl2", "!PVG-Заг3": "3Ctrl3",
                  "!PVG-Заг4": "4Ctrl4", "!!PVG-текст": "CtrlAlt0"}.get(role)
        if role.startswith("!PVG-") and "заг" in role and ("таб" in role.lower() or "рис" in role.lower()):
            target = "CtrlAltT" if "таб" in role.lower() else "CtrlAltR"
        if target:
            c.set_property(p, "pStyle", c.property_node("pStyle", target))
    caption_lists(body, parts[c.NUMBERING])
    for field in xp(body, ".//w:fldSimple"):
        code = c.val(field, "instr") or ""
        numbered = re.fullmatch(r"\s*STYLEREF\s+\\s\s+!PVG-Заг([1-4])\s*", code, re.I)
        if numbered:
            sid = ("Ctrl1","2Ctrl2","3Ctrl3","4Ctrl4")[int(numbered[1])-1]
            field.set(w("instr"), f' STYLEREF "{c.name(new[sid])}" \\n ')
        elif re.search(r"\bSTYLEREF\b", code, re.I):
            field.set(w("instr"), re.sub(r'!PVG-Заг([1-4])\b', lambda m:
                '"' + c.name(new[("Ctrl1","2Ctrl2","3Ctrl3","4Ctrl4")[int(m[1])-1]]) + '"', code))
    for field in xp(body, "./w:sdt//w:instrText"):
        code = field.text or ""
        if code.strip().startswith("TOC ") and "!PVG-" in code:
            levels = [("Ctrl1",1),("2Ctrl2",2),("3Ctrl3",3),("4Ctrl4",4),("Ctrl0",1),("CtrlAltP",2)]
            if "!PVG-Таб" in code or "!PVG-Рис" in code:
                levels = [("CtrlAltT" if "!PVG-Таб" in code else "CtrlAltR", 1)]
            selector = ";".join(f"{c.name(new[s])};{level}" for s,level in levels)
            field.text = re.sub(r'\\t\s+"[^"]+"', lambda _: '\\t "' + selector + '"', code)
    sample = one(ref[c.MAIN], "./w:body")
    tabs = one(sample, "./w:p[w:pPr/w:pStyle/@w:val='13']/w:pPr/w:tabs")
    if tabs is not None:
        for p in xp(body, "./w:sdt//w:p[w:pPr/w:pStyle[@w:val='13' or @w:val='22']][.//w:tab]"):
            c.set_property(p, "tabs", tabs)
    blocks = covers(sample, data)
    assets = stationery(parts, ref, src, tmpl, data, ids, blocks)
    body.remove(body[0])
    body[:0] = blocks
    intro = next((p for p in roles if title(p) == "ВВЕДЕНИЕ" and c.style(p) == "Ctrl1"), None)
    if intro is not None and not c.performer_info(parts[c.MAIN]):
        for p in c.performer_info(ref[c.MAIN]):
            intro.addprevious(clean(p))
        check.note("Информация об исполнителе", c.INFO, "Лист отсутствовал", "Добавлен стандартный лист КДФП.", "исправлено")
    check.note("Титульные листы и колонтитулы", data[5], "Прежний макет с вложенными таблицами",
               "Реквизиты перенесены в шаблон КДФП. Проверьте заказчика и подписантов.", "исправлено")
    return assets, check.findings
