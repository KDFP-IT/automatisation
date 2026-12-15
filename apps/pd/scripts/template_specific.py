"""Template rules for appendices and the graphic part of project documentation."""
import re
from copy import deepcopy
from zipfile import ZipFile

import check_pd as core

APPENDIX = re.compile(r"^\s*Приложение\s+([А-ЯЁA-Z]|\d+)(?!\w)", re.I)
APPENDIX_PREFIX = re.compile(r"\bПриложени[еяию]\s+(?P<id>[А-ЯЁA-Z]|\d+)(?!\w)", re.I)
LETTERS = "АБВГДЕЖИКЛМНПРСТУФХЦШЩЭЮЯ"
HOMOGLYPHS = str.maketrans("ABCEHKMOPTXY", "АВСЕНКМОРТХУ")
GRAPHICS = "ГРАФИЧЕСКАЯ ЧАСТЬ"
REGISTER = "ПЕРЕЧЕНЬ ПРИЛОЖЕНИЙ"
GRAPH_REGISTER = "ПЕРЕЧЕНЬ ГРАФИЧЕСКОЙ ЧАСТИ"
RELATIONSHIPS = "word/_rels/document.xml.rels"
CONTENT_TYPES = "[Content_Types].xml"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_R = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
DRAWINGS = ".//w:drawing|.//w:pict|.//w:object"


def body_heading(body, text):
    return next((p for p in body.findall(core.w("p"))
                 if core.title(p) == text and core.style(p) == "Ctrl0"), None)


def appendix_key(text):
    return text.upper().translate(HOMOGLYPHS)


def appendix_heading(paragraph):
    return APPENDIX.match(core.title_text([paragraph]))


def appendix_sequence(ids):
    # The reference also illustrates numbering when only the relevant letters
    # are used. Preserve a clear alphabetical prefix before numeric appendices.
    letter_ids = [x for x in ids if not x.isdigit()]
    return list(LETTERS[:len(letter_ids)]) + [
        str(i) for i in range(1, len(ids)-len(letter_ids)+1)
    ]


def order_appendix_sheets(check, headings, intended):
    physical = [key for _,key in headings]
    if physical == intended:
        return
    body = headings[0][0].getparent()
    suffix = list(body)[body.index(headings[-1][0])+1:]
    end = next((node for node in suffix if node.tag == core.w("sectPr") or (
        node.tag == core.w("p") and core.style(node) == "Ctrl0"
    )), None)
    if end is None:
        return
    last = body.index(end)
    positions = [body.index(head) for head,_ in headings]+[last]
    blocks = {key:list(body)[a:b] for key,a,b in zip(physical, positions, positions[1:])}
    safe = len(set(physical)) == len(physical) and set(physical) == set(intended)
    for nodes in blocks.values():
        starts, ends = set(), set()
        for node in nodes:
            if core.xp(node,"./w:pPr/w:sectPr") or (node.tag == core.w("p") and core.style(node) == "Ctrl0"):
                safe = False
            starts.update(core.xp(node,".//w:bookmarkStart/@w:id"))
            ends.update(core.xp(node,".//w:bookmarkEnd/@w:id"))
        safe &= starts == ends
    def move_sheets():
        for key in intended:
            for node in blocks[key]:
                end.addprevious(node)
    check.issue("Порядок самих приложений", "Приложения", ", ".join(physical),
                ", ".join(intended), move_sheets if safe else None)


def appendix_renumbering(tree, headings, registry_entries, expected):
    """Plan a single pass so a changed letter cannot become the next match."""
    renames = {old: new for (old, _), new in zip(registry_entries, expected) if old != new}
    by_title = {}
    for paragraph in headings:
        text = core.title_text([paragraph])
        marker = appendix_heading(paragraph)
        title = text[marker.end():].lstrip(" –—-") if marker else text
        by_title.setdefault(title.casefold(), []).append((paragraph, marker))

    cover_edits = {}
    anchors = set()
    for old, title in registry_entries:
        if old not in renames:
            continue
        candidates = by_title.get(title.casefold(), [])
        if len(candidates) != 1:
            return None
        paragraph, marker = candidates[0]
        if marker and appendix_key(marker[1]) != old:
            return None
        if not marker and core.one(paragraph, "./w:pPr/w:numPr/w:numId[@w:val!='0']") is None:
            return None
        cover_edits[paragraph] = (old, marker, renames[old])
        anchors.update(core.xp(paragraph, ".//w:bookmarkStart/@w:name"))

    # Numeric REF fields depend on the numbering definition of their target.
    for instruction in core.xp(tree, ".//w:instrText/text()|.//w:fldSimple/@w:instr"):
        match = re.match(r"\s*REF\s+([^\s]+)", instruction, re.I)
        if match and match[1] in anchors and re.search(r"\\[nrw]\b", instruction, re.I):
            return None

    text_edits = []
    prefixes = []
    for paragraph in core.xp(tree, ".//w:p"):
        for container in [paragraph, *core.xp(paragraph, "./w:hyperlink|./w:fldSimple")]:
            for nodes in core.plain_run_groups(container):
                text = "".join(node.text or "" for node in nodes)
                edits = [(m.start("id"), m.end("id"), renames[appendix_key(m["id"])])
                         for m in APPENDIX_PREFIX.finditer(text)
                         if appendix_key(m["id"]) in renames]
                if edits:
                    text_edits.append((nodes, edits))
        if paragraph not in cover_edits:
            continue
        _, marker, new = cover_edits[paragraph]
        if marker:
            first = core.one(paragraph, "./w:r/w:t[normalize-space(.)][1]")
            if first is None:
                return None
            match = APPENDIX_PREFIX.search(first.text or "")
            if match is None:
                return None
            if not any(first in nodes and any(replacement == new for _, _, replacement in edits)
                       for nodes, edits in text_edits):
                text_edits.append(([first], [(match.start("id"), match.end("id"), new)]))
        else:
            title_text = core.one(paragraph, "./w:r[w:t][1]/w:t[1]")
            if title_text is None:
                return None
            prefixes.append((paragraph, title_text, new))

    def repair():
        for nodes, edits in text_edits:
            core.substitute_nodes(nodes, edits)
        for paragraph, title_text, letter in prefixes:
            num = core.ET.Element(core.w("numPr"))
            num.append(core.property_node("numId", "0"))
            core.set_property(paragraph, "numPr", num)
            title_text.text = f"Приложение {letter} " + (title_text.text or "")

    return repair


def appendices(check, tree, template):
    body = core.one(tree, "./w:body")
    registry_heading = body_heading(body, REGISTER)
    registry = core.next_table(registry_heading) if registry_heading is not None else None
    cover_headings = [p for p in body.findall(core.w("p"))
                      if core.style(p) == "CtrlAltP" or (
                          appendix_heading(p) and core.element_on(core.one(p, "./w:pPr/w:pageBreakBefore"))
                      )]
    if registry is None and not cover_headings:
        return
    rows = registry.findall(core.w("tr"))[1:] if registry is not None else []
    registry_entries = []
    for row in rows:
        cells = row.findall(core.w("tc"))
        if len(cells) == 2 and (match := APPENDIX.match(core.plain(cells[0]))):
            registry_entries.append((appendix_key(match[1]), core.flat(core.plain(cells[1]))))
    if not registry_entries:
        registry_entries = [(appendix_key(m[1]), "")
                            for p in cover_headings if (m := appendix_heading(p))]
    ids = [key for key, _ in registry_entries]
    if not ids:
        return
    expected = appendix_sequence(ids)
    if len(set(ids)) != len(ids) or set(expected) != set(ids):
        repair = None
        if (registry is not None and len(rows) == len(ids) == len(expected)
                and len(set(ids)) == len(ids) and len(set(expected)) == len(expected)):
            repair = appendix_renumbering(tree, cover_headings, registry_entries, expected)
        if repair is None:
            check.issue("Обозначения приложений", REGISTER, ", ".join(ids),
                        "Однозначно сопоставить документы и обозначения перед перенумерацией")
            return
        check.issue("Обозначения приложений", REGISTER, ", ".join(ids), ", ".join(expected), repair)
        if check.repair:
            registry_entries = [(new, title) for new, (_, title) in zip(expected, registry_entries)]
            ids = expected
        else:
            return
    if ids != expected and registry is not None and len(rows) == len(ids):
        # Keep identifiers and their document titles attached to the same rows.
        def order_registry():
            for key in expected:
                registry.append(rows[ids.index(key)])
        check.issue("Порядок приложений в перечне", REGISTER, ", ".join(ids),
                    ", ".join(expected), order_registry)
    headings = [(p, appendix_heading(p)) for p in cover_headings]
    headings = [(p, appendix_key(m[1])) for p,m in headings if m]
    physical = [key for _,key in headings]
    intended = [key for key in expected if key in physical]
    order_appendix_sheets(check, headings, intended)
    # Preserve title association when the same letter occurs in a project-specific title.
    sample_head = body_heading(core.one(template,"./w:body"), REGISTER)
    sample_table = core.next_table(sample_head)
    standard_names = {letter: core.flat(core.plain(row.findall(core.w("tc"))[1])).casefold()
                      for letter,row in zip("АБВ", sample_table.findall(core.w("tr"))[1:4])}
    names = dict(registry_entries)
    stripped = 0
    for p,key in headings:
        if core.style(p) != "CtrlAltP":
            check.issue("Стиль приложения", core.flat(core.plain(p))[:110], "Стиль отличается",
                        "Стиль «ПРИЛОЖЕНИЯ»", lambda: core.set_property(p,"pStyle",core.property_node("pStyle","CtrlAltP")))
        text = core.title_text([p])
        marker = appendix_heading(p)
        description = text[marker.end():].lstrip("–—- ").casefold()
        registered = names.get(key, "").casefold()
        if (key in standard_names and registered and description == registered
                and registered.startswith(standard_names[key].split(" №")[0])
                and not core.xp(p, ".//w:fldChar|.//w:fldSimple|.//w:highlight|.//w:shd|.//w:hyperlink|.//w:drawing")):
            nodes = core.xp(p, "./w:r/w:t")
            joined = "".join(node.text or "" for node in nodes)
            label = re.match(r"^\s*Приложение\s+(?:[А-ЯЁA-Z]|\d+)", joined, re.I)
            if label and not core.xp(p,".//w:br[@w:type='page' or @w:type='column']"):
                if check.repair:
                    core.substitute_nodes(nodes, [(label.end(),len(joined),"")])
                    for br in core.xp(p,"./w:r/w:br"):
                        br.getparent().remove(br)
                stripped += 1
    if stripped:
        check.note("Заголовки приложений А, Б, В", "Приложения", f"Дубликатов на листах: {stripped}",
                   "Названия сохранены в перечне", "исправлено" if check.repair else "можно исправить")
    for p in core.xp(tree, "./w:body/w:p|./w:body/w:tbl//w:p"):
        for nodes in core.plain_run_groups(p):
            text = "".join(n.text or "" for n in nodes)
            changes = [(m.start("id"),m.end("id"),appendix_key(m["id"]))
                       for m in APPENDIX_PREFIX.finditer(text)
                       if appendix_key(m["id"]) in ids and m["id"] != appendix_key(m["id"])]
            if changes and not core.xp(p, ".//w:fldChar|.//w:fldSimple|.//w:instrText"):
                check.issue("Кириллица в обозначении приложения", core.flat(text)[:110],
                            "Буква отличается от обозначения в перечне",
                            "Русская буква", lambda: core.substitute_nodes(nodes,changes))


def graphic_register(check, tree):
    head = body_heading(core.one(tree,"./w:body"), GRAPH_REGISTER)
    table = core.next_table(head) if head is not None else None
    if table is None:
        return
    scale = re.compile(r"(?<!\w)(?:[МM]\.?|масш\.)(?=\s*1\s*:\s*\d)", re.I)
    sheet = re.compile(r"(?<!\w)л\.(?=\s*\d)", re.I)
    edits = []
    for row in table.findall(core.w("tr"))[2:]:
        cells = row.findall(core.w("tc"))
        if len(cells) != 6:
            continue
        for indices, pattern, word in (((1,),scale,"Масштаб"), ((3,4),sheet,"Лист")):
            for i in indices:
                for p in cells[i].findall(core.w("p")):
                    for nodes in core.plain_run_groups(p):
                        text = "".join(n.text or "" for n in nodes)
                        matches = [(m.start(),m.end(),word+(" " if m.end()<len(text) and text[m.end()].isdigit() else ""))
                                   for m in pattern.finditer(text)]
                        if matches:
                            edits.append((nodes,matches))
    if edits:
        def repair():
            for nodes,matches in edits:
                core.substitute_nodes(nodes,matches)
        check.issue("Обозначения на чертежах", GRAPH_REGISTER, "Сокращения в графах",
                    "«Лист» и «Масштаб» полностью", repair)


def graphic_sections(tree):
    body = core.one(tree,"./w:body")
    divider = body_heading(body, GRAPHICS)
    if divider is None:
        return []
    following = []
    for child in list(body)[body.index(divider)+1:]:
        if child.tag == core.w("p") and core.title(child).startswith("ТАБЛИЦА РЕГИСТРАЦИ"):
            break
        following.append(child)
    if not any(core.xp(child,DRAWINGS) for child in following):
        return []
    return divider, following


def page_parts(archive, modified, header_name, footer_name):
    rels = core.read(archive, RELATIONSHIPS)
    types = core.read(archive, CONTENT_TYPES)
    identifiers = {el.get("Id") for el in rels}
    ids = {}
    for kind, filename, tag in (("header",header_name,"hdr"), ("footer",footer_name,"ftr")):
        i = 1
        while f"rId{i}" in identifiers:
            i += 1
        rel_id = f"rId{i}"
        identifiers.add(rel_id)
        ids[kind] = rel_id
        core.ET.SubElement(rels, PKG_R+"Relationship", {
            "Id":rel_id, "Type":R[1:-1]+"/"+kind, "Target":filename.removeprefix("word/"),
        })
        core.ET.SubElement(types, CT+"Override", {
            "PartName":"/"+filename,
            "ContentType":f"application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml",
        })
        root = core.ET.Element(core.w(tag),nsmap={"w":core.W})
        p = core.new_para("ad" if kind == "footer" else None)
        root.append(p)
        if kind == "header":
            core.set_property(p, "jc", core.property_node("jc","right"))
            field = core.ET.SubElement(p,core.w("fldSimple"),{core.w("instr"):" PAGE "})
            run = core.ET.SubElement(field,core.w("r"))
            props = core.ET.SubElement(run,core.w("rPr"))
            core.ET.SubElement(props,core.w("rFonts"),{core.w(key):"Times New Roman" for key in ("ascii","hAnsi","cs")})
            props.append(core.property_node("sz","22"))
            core.ET.SubElement(run,core.w("t")).text = "1"
        modified[filename] = core.serialize(root)
    modified[RELATIONSHIPS] = core.serialize(rels)
    modified[CONTENT_TYPES] = core.serialize(types)
    return ids


def paginate_graphics(archive, tree, modified):
    plan = graphic_sections(tree)
    if not plan:
        return 0
    divider, after = plan
    sections = core.xp(divider.getparent(), "./w:p/w:pPr/w:sectPr|./w:sectPr")
    for section in sections:
        if core.xp(section,"./w:headerReference[@w:type='default']"):
            target = core.one(section,"./w:headerReference[@w:type='default']")
            rels = core.read(archive, RELATIONSHIPS)
            linked = next((el.get("Target") for el in rels if el.get("Id")==target.get(R+"id")),None)
            if linked and linked.startswith("header-kdfp-graphics"):
                return 0
    last = after[-1]
    end = last.getnext()
    if core.one(divider, "./w:pPr/w:sectPr") is None:
        source = next(section for section in sections
                      if divider.getparent().index(section if section.tag==core.w("sectPr") and section.getparent() is divider.getparent()
                                                  else section.getparent().getparent()) >= divider.getparent().index(divider))
        # Close the divider section, retaining its original layout and numbering.
        core.set_property(divider,"sectPr",source)
    active = []
    for child in after:
        section = child if child.tag == core.w("sectPr") else core.one(child,"./w:pPr/w:sectPr")
        if section is not None:
            active.append(section)
    if last.tag != core.w("sectPr") and core.one(last,"./w:pPr/w:sectPr") is None:
        separator = core.new_para()
        last.addnext(separator)
        source = next((s for s in sections if s.getparent() is divider.getparent()),
                      sections[-1])
        core.set_property(separator,"sectPr",source)
        active.append(core.one(separator,"./w:pPr/w:sectPr"))
        if end is not None:
            final = sections[-1]
            # Material after the graphic part keeps its own original references.
            for kind in ("header","footer"):
                if not core.xp(final,f"./w:{kind}Reference"):
                    inherited = next((core.xp(s,f"./w:{kind}Reference") for s in reversed(sections[:-1])
                                      if core.xp(s,f"./w:{kind}Reference")),[])
                    for ref in inherited:
                        final.insert(0,deepcopy(ref))
    existing = set(archive.namelist())
    tag = 1
    while f"word/header-kdfp-graphics{tag}.xml" in existing or f"word/footer-kdfp-graphics{tag}.xml" in existing:
        tag += 1
    ids = page_parts(archive,modified,f"word/header-kdfp-graphics{tag}.xml",f"word/footer-kdfp-graphics{tag}.xml")
    for section in active:
        for record in core.xp(section,"./w:headerReference|./w:footerReference"):
            section.remove(record)
        for kind in ("footer","header"):
            for variant in ("first","even","default"):
                node = core.ET.Element(core.w(kind+"Reference"),{core.w("type"):variant,R+"id":ids[kind]})
                section.insert(0,node)
        number = core.one(section,"./w:pgNumType")
        if number is not None:
            number.attrib.pop(core.w("start"),None)
        core.replace_child(section,"type",core.property_node("type","nextPage"),
                           ("pgSz","pgMar","paperSrc","pgBorders","lnNumType","pgNumType","cols","docGrid"))
    return len(active)


def apply(source, output, template):
    with ZipFile(source) as archive, ZipFile(template) as reference:
        tree = core.read(archive, core.MAIN)
        sample = core.read(reference, core.MAIN)
        check = core.Check(True)
        modified = {}
        appendices(check,tree,sample)
        graphic_register(check,tree)
        if count := paginate_graphics(archive,tree,modified):
            check.note("Сквозная нумерация чертежей", GRAPHICS, f"Разделов с листами: {count}",
                       "Поле PAGE вверху справа, нумерация продолжается", "исправлено")
        if any(f.status == "исправлено" for f in check.findings):
            modified[core.MAIN] = core.serialize(tree)
            core.write_package(archive,output,modified)
            return check.findings, output
        return check.findings, source
