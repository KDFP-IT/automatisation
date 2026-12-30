#!/usr/bin/env python3
"""Compare and repair Word documents against the bundled KDFP design template."""
import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
from zipfile import ZipFile

from lxml import etree as ET

import pd_profile as profile

VERSION = "1.4.0"
ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "assets" / "КДФП_Шаблон_(ПД).docx"
TEMPLATE_HASH = "e44650ae9d0c12d440f25e3090eb23608d711f10105176e022037e1511d1e835"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
MAIN = "word/document.xml"
STYLES = "word/styles.xml"
NUMBERING = "word/numbering.xml"
REFS = ".//w:pStyle|.//w:rStyle|.//w:tblStyle|.//w:styleLink|.//w:numStyleLink|.//w:defaultTableStyle"
ORDER = ("pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers "
         "pBdr shd tabs suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct "
         "autoSpaceDE autoSpaceDN bidi adjustRightInd snapToGrid spacing ind contextualSpacing "
         "mirrorIndents suppressOverlap jc textDirection textAlignment textboxTightWrap "
         "outlineLvl divId cnfStyle rPr sectPr pPrChange").split()
SERVICE = profile.SERVICE
REGISTERS = profile.REGISTERS
BODY_HEADS = set(profile.LEVELS)
COMPANY = re.compile(r"АКЦИОНЕРНОЕ ОБЩЕСТВО(?=\s*«КУЗБАССДОРФОНДПРОЕКТ»)|КУЗБАССДОРФОНДПРОЕКТ")
REPLACEMENTS = {"АКЦИОНЕРНОЕ ОБЩЕСТВО": "Акционерное общество",
                "КУЗБАССДОРФОНДПРОЕКТ": "Кузбассдорфондпроект"}


def w(name):
    return f"{{{W}}}{name}"


def xp(el, query):
    return el.xpath(query, namespaces=NS)


def one(el, query, default=None):
    return next(iter(xp(el, query)), default)


def val(el, attr="val"):
    return el.get(w(attr)) if el is not None else None


def read(archive, part):
    limit = 48 * 1024 * 1024
    if archive.getinfo(part).file_size > limit:
        raise ValueError(f"Служебная часть DOCX слишком велика для разбора: {part}")
    parser = ET.XMLParser(resolve_entities=False, no_network=True)
    root = ET.fromstring(archive.read(part), parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError(f"Неожиданный DTD в части DOCX: {part}")
    return root


def serialize(el):
    return ET.tostring(el, encoding="UTF-8", xml_declaration=True, standalone=True)


def plain(p):
    return "".join(xp(p, ".//w:t/text()"))


def flat(text):
    return " ".join(text.split())


def title(p):
    return flat(plain(p)).upper()


def style(p):
    return one(p, "./w:pPr/w:pStyle/@w:val", "")


def name(s):
    return one(s, "./w:name/@w:val", "")


def styles(root):
    return {val(s, "styleId"): s for s in root.findall(w("style"))}


def signature(s):
    return (s.tag, tuple(sorted(s.attrib.items())), s.text or "", tuple(map(signature, s)))


def same_xml(left, right):
    return left is right or (left is not None and right is not None and signature(left) == signature(right))


def normalized_style(label):
    label = re.sub(r"^!*кдфп[_ ]*", "", label.casefold()).strip()
    label = re.sub(r"^!цп[_ ]+!*", "", label)
    label = re.sub(r"\s*\(ctrl[^)]*\)|\bномер\b", "", label).strip()
    return flat(label)


def mapping(old, new, table_style):
    by_name = {(val(e, "type"), name(e).casefold()): key for key, e in new.items()}
    by_role = {(val(e, "type"), normalized_style(name(e))): key for key, e in new.items()}
    aliases = {
        "макрированный список": "маркированный", "маркированный список": "маркированный",
        "список маркированный": "маркированный", "список нумерованный": "нумерованный",
        "нумерованный список": "нумерованный", "приложения буквы": "приложения",
        "приложения цифры": "приложения", "кпк таблица шапка": "таблица шапка",
        "кпк таблица текст": "таблица текст",
        "list number": "нумерованный", "list bullet": "маркированный",
    }
    result = {}
    for key, s in old.items():
        kind, label = val(s, "type"), name(s).casefold()
        normalized = normalized_style(label)
        role = aliases.get(normalized, normalized)
        if kind == "paragraph" and normalized == "текст" and label.startswith("!цп"):
            role = "основной"
        mapped = by_name.get((kind, label)) or by_role.get((kind, role))
        if not mapped and kind == "table":
            if label == "table normal":
                mapped = by_name.get(("table", "normal table"))
            elif label == "!кдфп_таблица" or re.fullmatch(r"(?:сетка таблицы|текст в таблице)\s*\d*", label):
                mapped = table_style or by_name.get(("table", "table grid"))
            elif all(one(s, f"./w:tblPr/w:tblBorders/w:{edge}/@w:val") == "single"
                     for edge in ("top", "bottom", "left", "right", "insideH", "insideV")):
                mapped = by_name.get(("table", "table grid"))
        if mapped:
            result[key] = mapped
    for key, definition in old.items():
        if key in result or val(definition, "type") != "character":
            continue
        linked = one(definition, "./w:link/@w:val")
        linked_style = old.get(linked)
        if (linked_style is not None
                and normalized_style(name(linked_style)) == "приложения (2 ур)"
                and normalized_style(name(definition)) == "приложения (2 ур) знак"
                and not xp(definition, "./w:rPr/*[not(self::w:rFonts or self::w:b or self::w:bCs or self::w:sz or self::w:szCs)]")):
            default_character = by_name.get(("character", "default paragraph font"))
            if default_character:
                result[key] = default_character
                continue
        replacement = new.get(result.get(linked))
        if replacement is None or val(replacement, "type") != "paragraph":
            continue
        # A linked font-only style can follow the equivalent template paragraph.
        if xp(definition, "./w:rPr/*[not(self::w:rFonts)]"):
            continue
        character = one(replacement, "./w:link/@w:val")
        if character in new and val(new[character], "type") == "character":
            result[key] = character
    return result


def inherit(style_index, sid, path):
    seen = set()
    while sid in style_index and sid not in seen:
        seen.add(sid)
        elem = one(style_index[sid], path)
        if elem is not None:
            return elem
        sid = one(style_index[sid], "./w:basedOn/@w:val")
    return None


def set_property(p, key, node):
    props = p.find(w("pPr"))
    if props is None:
        props = ET.Element(w("pPr"))
        p.insert(0, props)
    old = props.find(w(key))
    if old is not None:
        props.replace(old, deepcopy(node))
        return
    index = {w(k): i for i, k in enumerate(ORDER)}
    before = next((child for child in props if index.get(child.tag, -1) > index[w(key)]), None)
    props.insert(props.index(before) if before is not None else len(props), deepcopy(node))


def property_node(key, value):
    return ET.Element(w(key), {w("val"): str(value)})


def element_on(el):
    return el is not None and val(el) not in ("0", "false", "off")


def source_num_ids(root):
    return {val(n, "numId") for n in root.findall(w("num"))}


def merge_numbering(original, reference, trees, old_index, map_style, paragraph_roles):
    """Keep live numbering and reserve the template IDs for template styles."""
    merged = deepcopy(reference)
    existing = source_num_ids(merged)
    old_ids = source_num_ids(original)
    ceiling = max(map(int, existing | old_ids | {"0"}))
    remap = {key: str(ceiling+i) for i, key in enumerate(sorted(old_ids - {"0"}), 1)}
    old_abstract = original.findall(w("abstractNum"))
    abs_start = max((int(val(e, "abstractNumId")) for e in merged.findall(w("abstractNum"))), default=-1) + 1
    abs_map = {val(e, "abstractNumId"): str(abs_start+i) for i, e in enumerate(old_abstract)}
    for tree in trees:
        for para in xp(tree, ".//w:p"):
            if one(para, "./w:pPr/w:numPr") is None:
                inherited = inherit(old_index, style(para), "./w:pPr/w:numPr")
                if one(para, "./w:pPr/w:pStyle") is not None and inherited is not None:
                    set_property(para, "numPr", inherited)
        for node in xp(tree, ".//w:numId"):
            if val(node) in remap:
                node.set(w("val"), remap[val(node)])
        for node in xp(tree, REFS):
            node.set(w("val"), paragraph_roles[node] if node in paragraph_roles else map_style[val(node)])
    first_num = one(merged, "./w:num")
    for item in old_abstract:
        item = deepcopy(item)
        item.set(w("abstractNumId"), abs_map[val(item, "abstractNumId")])
        for node in xp(item, REFS):
            node.set(w("val"), map_style[val(node)])
        merged.insert(merged.index(first_num) if first_num is not None else len(merged), item)
    for item in original.findall(w("num")):
        old_id = val(item, "numId")
        if old_id == "0":
            continue
        item = deepcopy(item)
        item.set(w("numId"), remap[old_id])
        abstract = item.find(w("abstractNumId"))
        abstract.set(w("val"), abs_map[val(abstract)])
        merged.append(item)
    return merged


@dataclass
class Finding:
    rule: str
    where: str
    before: str
    expected: str
    status: str


class Check:
    def __init__(self, repair):
        self.repair = repair
        self.findings = []

    def issue(self, rule, where, before, expected, fix=None):
        status = "нужно решение"
        if fix is not None:
            status = "можно исправить"
            if self.repair:
                fix()
                status = "исправлено"
        self.note(rule, where, before, expected, status)

    def note(self, rule, where, before, expected, status):
        self.findings.append(Finding(rule, where, before, expected, status))


def contextual_role(p, text):
    """Only direct prose. Leave displays, field results and protected content intact."""
    if not text or p.getparent().tag != w("body") or xp(p,
            "./w:pPr/w:sectPr|.//w:vanish|.//w:object|.//w:drawing|.//w:pict|.//w:tab"
            "|.//w:color[@w:val='FFFFFF']|.//*[local-name()='oMathPara']"):
        return None
    math = xp(p, "./*[local-name()='oMath']")
    fields = xp(p, ".//w:instrText/text()|.//w:fldSimple/@w:instr")
    if fields and not all(re.match(r"^\s*(CITATION|REF|NOTEREF)\s", code, re.I) for code in fields):
        return None
    if math or fields:
        if profile.prose(text) and not text.isupper() and not profile.CAPTION.match(text):
            return "CtrlAlt0"
        return None
    if xp(p, ".//w:fldChar|./w:pPr/w:numPr|./w:pPr/w:outlineLvl"):
        return None
    if xp(p, "./w:pPr/w:keepNext[not(@w:val='0' or @w:val='false')]|./w:r/w:rPr/w:b[not(@w:val='0' or @w:val='false')]"):
        return profile.explicit_heading(text)
    return None


def inferred_paragraph_role(paragraph, old, numbering):
    sid = style(paragraph)
    row = one(paragraph, "ancestor::w:tr[1]")
    if row is not None:
        return TABLE_HEADER if xp(row, "./w:trPr/w:tblHeader[not(@w:val='0' or @w:val='false' or @w:val='off')]") else TABLE_BODY
    level = one(paragraph, "./w:pPr/w:outlineLvl")
    if level is None:
        level = inherit(old, sid, "./w:pPr/w:outlineLvl")
    if val(level) in {"0", "1", "2", "3"}:
        return profile.LEVELS[int(val(level))]
    if level is not None and val(level) != "9":
        return None

    text = flat(plain(paragraph))
    num = one(paragraph, "./w:pPr/w:numPr")
    if num is None:
        num = inherit(old, sid, "./w:pPr/w:numPr")
    num_id = one(num, "./w:numId/@w:val") if num is not None else None
    if num_id not in {None, "0"}:
        if numbering is None or not num_id.isdecimal():
            return None
        ilvl = one(num, "./w:ilvl/@w:val", "0")
        if not ilvl.isdecimal():
            return None
        definition = one(numbering, f"./w:num[@w:numId='{num_id}']")
        if definition is None:
            return None
        abstract = one(definition, "./w:abstractNumId/@w:val", "")
        if not abstract.isdecimal():
            return None
        fmt = one(definition, f"./w:lvlOverride[@w:ilvl='{ilvl}']/w:lvl/w:numFmt/@w:val")
        if fmt is None:
            fmt = one(numbering, f"./w:abstractNum[@w:abstractNumId='{abstract}']/w:lvl[@w:ilvl='{ilvl}']/w:numFmt/@w:val")
        if fmt == "bullet":
            return "CtrlAlt1"
        if fmt and fmt != "none":
            return "CtrlAlt2"
        return None

    if paragraph.getparent().tag != w("body"):
        return None
    contextual = contextual_role(paragraph, text)
    if contextual:
        return contextual
    if xp(paragraph, ".//w:object") or any(
        node.tag.endswith(("}oMath", "}oMathPara")) for node in paragraph.iter()
    ):
        return None
    # A picture is not its caption. Preserve the drawing and its position.
    if xp(paragraph, ".//w:drawing|.//w:pict"):
        return "CtrlAlt0" if not text else None
    if xp(paragraph, ".//w:fldChar|.//w:fldSimple|.//w:instrText"):
        if not inline_refs_only(paragraph):
            return None
        if re.search(r"[а-яёa-z]{2,}", text, re.I):
            return "CtrlAlt0"
    if not text:
        return "a"  # template Normal for spacers and section boundaries
    if re.match(r"^Таблица\s+\d+(?:\.\d+)*\s*[–—-]", text, re.I) and next_table(paragraph) is not None:
        return "a"  # structural_roles suppresses the extra automatic number
    if text.startswith("•"):
        return "a"  # narrative_styles handles literal markers
    label = normalized_style(name(old[sid])) if sid in old else ""
    if (re.search(r"(?:^| )(?:основной(?: текст)?|body text)$", label.replace("_", " "))
            or (not text.isupper() and text.endswith((".", ";", ":", "!", "?"))
                and re.search(r"[а-яёa-z]{2,}\s", text, re.I))):
        return "CtrlAlt0"
    return None


def inline_refs_only(paragraph):
    """Field instructions can span runs, including separate MERGEFORMAT switches."""
    codes = xp(paragraph, ".//w:fldSimple/@w:instr")
    current = None
    for node in xp(paragraph, ".//w:fldChar|.//w:instrText"):
        if node.tag == w("instrText"):
            if current is None:
                return False
            current += node.text or ""
        elif val(node, "fldCharType") == "begin":
            if current is not None:
                return False
            current = ""
        elif val(node, "fldCharType") == "end":
            if current is None:
                return False
            codes.append(current)
            current = None
    return current is None and bool(codes) and all(
        re.match(r"^\s*(?:REF|PAGEREF|NOTEREF)\s+\S+", code, re.I) for code in codes
    )


def paragraph_context(paragraph):
    text = flat(plain(paragraph))
    if text:
        return f'Абзац «{text[:110]}{"…" if len(text) > 110 else ""}»'
    cell = one(paragraph, "ancestor::w:tc[1]")
    if cell is not None:
        row = cell.getparent()
        table = row.getparent()
        return (f"Таблица {len(xp(table, 'preceding::w:tbl')) + 1}, "
                f"строка {len(xp(row, 'preceding-sibling::w:tr')) + 1}, "
                f"графа {len(xp(cell, 'preceding-sibling::w:tc')) + 1}")
    if xp(paragraph, ".//w:drawing|.//w:pict"):
        return f"Изображение в абзаце №{len(xp(paragraph, 'preceding::w:p')) + 1}"
    return f"Абзац без текста №{len(xp(paragraph, 'preceding::w:p')) + 1}"


def live_numbering(numbering, trees, old_styles):
    if numbering is None:
        return None
    ids = {val(e) for tree in trees for e in xp(tree, ".//w:numId")}
    for tree in trees:
        for paragraph in xp(tree, ".//w:p[w:pPr/w:pStyle and not(w:pPr/w:numPr)]"):
            inherited = inherit(old_styles, style(paragraph), "./w:pPr/w:numPr/w:numId")
            if inherited is not None:
                ids.add(val(inherited))
    nums = {val(e, "numId"): e for e in numbering.findall(w("num"))}
    abstracts = {val(e, "abstractNumId"): e for e in numbering.findall(w("abstractNum"))}
    kept = set()
    while ids - kept:
        pending = ids - kept
        kept.update(pending)
        for key in pending:
            num = nums.get(key)
            if num is None:
                continue
            abstract = abstracts.get(one(num, "./w:abstractNumId/@w:val"))
            linked = one(abstract, "./w:numStyleLink/@w:val") if abstract is not None else None
            if linked:
                ids.add(val(inherit(old_styles, linked, "./w:pPr/w:numPr/w:numId")))
    abstract_ids = {one(num, "./w:abstractNumId/@w:val") for key, num in nums.items() if key in kept}
    filtered = deepcopy(numbering)
    for element in list(filtered):
        if (element.tag == w("num") and val(element, "numId") not in kept
                or element.tag == w("abstractNum") and val(element, "abstractNumId") not in abstract_ids):
            filtered.remove(element)
    return filtered


def catalog(check, parts, ref_parts, template_table_style):
    old = styles(parts[STYLES])
    new = styles(ref_parts[STYLES])
    remap = mapping(old, new, template_table_style)
    old_nums = parts.get(NUMBERING)
    ref_nums = ref_parts[NUMBERING]
    trees = [tree for part, tree in parts.items() if part not in (STYLES, NUMBERING)]
    if (signature(parts[STYLES]) == signature(ref_parts[STYLES])
            and all(val(node) in new for key, tree in parts.items() if key != STYLES for node in xp(tree, REFS))):
        check.note("Каталог стилей", "Документ", f"{len(old)} определений", "Каталог совпадает", "соответствует")
        return set()
    if old_nums is not None and any(val(node) not in remap for node in xp(old_nums, REFS)):
        old_nums = live_numbering(old_nums, trees, old)
    paragraph_roles = {}
    numbering_refs = {}
    defaults = {val(item, "type"): sid for sid, item in new.items() if val(item, "default") == "1"}
    # A single custom style may serve unrelated purposes in the same file.
    # Resolve each use, retaining numbering definitions separately from paragraph styles.
    for part, tree in parts.items():
        if part == STYLES:
            continue
        if part == NUMBERING:
            tree = old_nums
        for node in xp(tree, REFS):
            sid = val(node)
            if sid in remap:
                continue
            if part == NUMBERING:
                kind = {w("rStyle"): "character", w("numStyleLink"): "numbering"}.get(node.tag, "paragraph")
                numbering_refs[sid] = defaults[kind]
                continue
            original = name(old[sid]) if sid in old else sid
            paragraph = node.getparent().getparent()
            if node.tag == w("pStyle") and paragraph is not None and paragraph.tag == w("p"):
                target = inferred_paragraph_role(paragraph, old, old_nums)
                if part.startswith("word/header"):
                    target = "ab"
                elif part.startswith("word/footer"):
                    target = "ad"
                elif part == "word/comments.xml":
                    target = "a4"
                if target not in new:
                    # Preserve embedded objects and fields without introducing numbering.
                    target = defaults["paragraph"]
                    if paragraph.getparent().tag == w("body") and flat(plain(paragraph)) and not xp(
                            paragraph, ".//w:fldChar|.//w:fldSimple|.//w:drawing|.//w:pict|.//w:object"
                            "|.//w:pPr/w:numPr|.//w:pPr/w:outlineLvl|.//*[local-name()='oMath']"):
                        target = "CtrlAlt0"
                    if target == defaults["paragraph"] and flat(plain(paragraph)):
                        check.note("Особый фрагмент", paragraph_context(paragraph), "Неоднозначное назначение",
                                   "Применён нейтральный стиль. Поля и вложенные объекты сохранены.", "не проверено")
                paragraph_roles[node] = target
                check.note("Стиль по роли абзаца", paragraph_context(paragraph), original or "Стиль без названия",
                           name(new[target]), "исправлено" if check.repair else "можно исправить")
            elif node.tag == w("rStyle"):
                # Let the containing paragraph supply its font. Keep local emphasis/highlights.
                paragraph_roles[node] = defaults["character"]
            elif node.tag in (w("tblStyle"), w("defaultTableStyle")):
                paragraph_roles[node] = defaults["table"]
            else:
                kind = "numbering" if node.tag == w("numStyleLink") else "paragraph"
                paragraph_roles[node] = defaults[kind]
    expected = f"{len(new)} определений, полный каталог шаблона"
    before = f"{len(old)} определений, назначено по структуре: {len(paragraph_roles)}"
    remap.update(numbering_refs)
    if old_nums is None or any(xp(n, "./w:numPicBullet") for n in (old_nums, ref_nums)):
        check.issue("Каталог стилей", "Документ",
                    "Не удалось перенести нумерацию: в документе отсутствуют её настройки или используются маркеры-рисунки.",
                    expected)
        return set()
    def apply():
        # Keep the effective appearance of unstyled cover and title paragraphs.
        old_normal = next((s for s in old.values() if val(s, "type") == "paragraph" and val(s, "default") == "1"), None)
        body = one(parts[MAIN], "./w:body")
        tables = body.findall(w("tbl"))[:2]
        if old_normal is not None and len(tables) > 1 and "ЗАКАЗЧИК" in title(tables[1]):
            for table in tables:
                for p in xp(table, ".//w:p[not(w:pPr/w:pStyle)]"):
                    for key in ("jc", "spacing"):
                        v = one(old_normal, f"./w:pPr/w:{key}")
                        if v is not None and one(p, f"./w:pPr/w:{key}") is None:
                            set_property(p, key, v)
                    font = one(old_normal, "./w:rPr/w:rFonts")
                    if font is not None:
                        for run in p.findall(w("r")):
                            prop = run.find(w("rPr"))
                            if prop is None:
                                prop = ET.Element(w("rPr"))
                                run.insert(0, prop)
                            if one(prop, "./w:rStyle|./w:rFonts") is None:
                                prop.insert(0, deepcopy(font))
        parts[NUMBERING] = merge_numbering(old_nums, ref_nums, trees, old, remap, paragraph_roles)
        parts[STYLES] = deepcopy(ref_parts[STYLES])
    check.issue("Каталог стилей", "Документ", before, expected, apply)
    return {STYLES} if check.repair else set()


def empty_p(p):
    return (p is not None and p.tag == w("p") and not plain(p).strip()
            and not xp(p, ".//w:br|.//w:drawing|.//w:pict|.//w:object|.//w:instrText|.//w:fldSimple|./w:pPr/w:sectPr"))


def page_break(p):
    return p is not None and bool(xp(p, ".//w:br[@w:type='page']"))


def neighbor(p, step):
    next_node = _next(p, step)
    while next_node is not None and next_node.tag not in (w("p"), w("tbl"), w("sdt"), w("sectPr")):
        next_node = _next(next_node, step)
    return next_node


def _next(p, step):
    return p.getnext() if step > 0 else p.getprevious()


def new_para(sid=None, with_break=False):
    p = ET.Element(w("p"))
    if sid:
        set_property(p, "pStyle", property_node("pStyle", sid))
    if with_break:
        run = ET.SubElement(p, w("r"))
        ET.SubElement(run, w("br"), {w("type"): "page"})
    return p


def heading_gap(check, head, neighbor_node, step, blank_style, template_gap):
    if neighbor_node is None or neighbor_node.tag == w("sectPr") or page_break(neighbor_node):
        return
    if xp(neighbor_node, "./w:pPr/w:sectPr"):
        return
    before = step == -1
    rule = "Строка перед подразделом" if before else "Строка после заголовка"
    label = flat(plain(head))[:135]
    if not empty_p(neighbor_node):
        def add_gap():
            gap = new_para(blank_style)
            set_property(gap, "keepNext", property_node("keepNext", "1"))
            (head.addprevious if before else head.addnext)(gap)
        check.issue(rule, label, "Пустой строки нет", "Одна строка в стиле «ОСНОВНОЙ»", add_gap)
        return
    if xp(neighbor_node, ".//w:bookmarkStart|.//w:bookmarkEnd|.//w:commentReference|.//w:highlight|.//w:shd"):
        return
    overrides = [child for child in xp(neighbor_node,"./w:pPr/w:spacing|./w:pPr/w:ind|./w:pPr/w:rPr/w:sz|./w:pPr/w:rPr/w:szCs")
                 if not same_xml(child, one(template_gap, "./w:pPr/w:" + ET.QName(child).localname))]
    if style(neighbor_node) != blank_style or overrides or not element_on(one(neighbor_node,"./w:pPr/w:keepNext")):
        def normalize():
            set_property(neighbor_node, "pStyle", property_node("pStyle", blank_style))
            set_property(neighbor_node, "keepNext", property_node("keepNext", "1"))
            for override in overrides:
                override.getparent().remove(override)
        check.issue(rule, label, "Пустая строка отличается от образца", "Высота строки по стилю «ОСНОВНОЙ»", normalize)


def layout(check, tree, style_index, template_index, sample):
    body = one(tree, "./w:body")
    by_role = mapping(style_index, template_index, None)
    roles = {value: key for key, value in by_role.items()}
    for key in template_index:
        if key in style_index and by_role.get(key) == key:
            roles[key] = key
    sample_body = one(sample, "./w:body")
    sample_head = {title(p): p for p in sample_body.findall(w("p")) if style(p) == "Ctrl0"}
    sample_tabs = {
        style(p): one(p, "./w:pPr/w:tabs/w:tab[@w:leader='dot' and @w:val='right']")
        for p in sample_body.findall(w("p")) if style(p) in ("13", "22")
    }
    blank = roles.get("CtrlAlt0")
    heading_styles = BODY_HEADS - {"Ctrl1"}
    sample_gap = next(p.getnext() for p in sample_body.findall(w("p"))
                      if style(p) in heading_styles and empty_p(p.getnext()))
    first_section = False
    for p in list(body):
        if p.tag != w("p") or not title(p):
            continue
        txt = title(p)
        key = by_role.get(style(p))
        if not key:
            continue
        where = flat(plain(p))[:135]
        if key in ("13", "22"):
            toc(check, p, template_index[key], sample_tabs.get(key), style_index, where)
            continue
        gap = (key == "Ctrl0" and txt.startswith(SERVICE)) or key in BODY_HEADS
        next_node = neighbor(p, 1)
        if key in heading_styles and blank:
            explicit = one(p, "./w:pPr/w:spacing")
            if explicit is not None:
                check.issue("Интервалы подраздела", where, "Ручной интервал переопределяет стиль",
                            "Интервалы и межстрочное расстояние по стилю шаблона",
                            lambda: explicit.getparent().remove(explicit))
            current = one(p, "./w:pPr/w:keepNext")
            if current is None or not element_on(current):
                check.issue("Связь подраздела с текстом", where, "Абзац может остаться отдельно",
                            "Заголовок остаётся со следующей строкой",
                            lambda: set_property(p, "keepNext", property_node("keepNext", "1")))
            if not element_on(one(p, "./w:pPr/w:pageBreakBefore")):
                heading_gap(check, p, neighbor(p,-1), -1, blank, sample_gap)
            heading_gap(check, p, next_node, 1, blank, sample_gap)
        elif gap and blank:
            if not empty_p(next_node):
                check.issue("Строка после заголовка", where, "Пустого абзаца нет",
                            "Абзац в стиле «ОСНОВНОЙ»", lambda: p.addnext(new_para(blank)))
            elif style(next_node) != blank and not xp(next_node, ".//w:bookmarkStart|.//w:bookmarkEnd"):
                check.issue("Строка после заголовка", where, "Пустой абзац с другим стилем",
                            "Абзац в стиле «ОСНОВНОЙ»", lambda: set_property(next_node, "pStyle", property_node("pStyle", blank)))
        if key == "Ctrl0" and txt in (*REGISTERS, "ПРИЛОЖЕНИЯ", "ГРАФИЧЕСКАЯ ЧАСТЬ", "СПИСОК ИСПОЛНИТЕЛЕЙ"):
            example = sample_head[txt]
            plan = one(example, "./w:pPr/w:spacing")
            direct = one(p, "./w:pPr/w:spacing")
            for attr, expected in (("after", "240"),) if txt in REGISTERS else (("before", "6000"),) if txt in ("ПРИЛОЖЕНИЯ", "ГРАФИЧЕСКАЯ ЧАСТЬ") else (("after", "0"),):
                if plan is not None:
                    expected = plan.get(w(attr), expected)
                actual = direct.get(w(attr), "0") if direct is not None else "0"
                if actual != expected:
                    def apply_spacing():
                        node = deepcopy(direct) if direct is not None else ET.Element(w("spacing"))
                        node.set(w(attr), expected)
                        set_property(p, "spacing", node)
                    unit = "после" if attr == "after" else "перед"
                    check.issue(f"Интервал {unit} заголовка", where, f"{int(actual)/20:g} пт", f"{int(expected)/20:g} пт", apply_spacing)
            if txt in (*REGISTERS, "СПИСОК ИСПОЛНИТЕЛЕЙ"):
                tables(check, p, example, roles, style_index)
        if key in ("Ctrl1", "Ctrl0", "CtrlAltP"):
            explicit = one(p, "./w:pPr/w:pageBreakBefore")
            inherited = inherit(style_index, style(p), "./w:pPr/w:pageBreakBefore")
            effective = explicit if explicit is not None else inherited
            if not element_on(effective):
                check.issue("С новой страницы", where, "Свойство отключено или отсутствует", "Свойство включено",
                            lambda: set_property(p, "pageBreakBefore", property_node("pageBreakBefore", "1")))
        required_break = key == "Ctrl0" and txt.startswith(("СОДЕРЖАНИЕ", "ИНФОРМАЦИЯ ОБ ИСПОЛНИТЕЛЕ", "СПРАВКА О СООТВЕТСТВИИ", *REGISTERS))
        if key == "Ctrl1" and not first_section:
            required_break = True
            first_section = True
        if required_break:
            prev = neighbor(p, -1)
            skipped = prev
            while empty_p(skipped):
                skipped = neighbor(skipped, -1)
            # A section boundary plus the heading's pageBreakBefore already starts a page.
            if not page_break(skipped) and not any(
                node is not None and xp(node, "./w:pPr/w:sectPr") for node in (prev, skipped)
            ):
                def insert_break():
                    # Preserve a final contact paragraph as a whole even near a page boundary.
                    p.addprevious(new_para(with_break=True))
                check.issue("Ручной разрыв страницы", where, "Нет перед заголовком", "Ручной разрыв перед заголовком", insert_break)


def toc(check, p, target, target_tab, index, where):
    props = p.find(w("pPr"))
    overrides = [child for child in props if child.tag in {w(k) for k in ("spacing", "jc", "ind")}]
    if overrides:
        details = "; ".join(ET.QName(a).localname + " " + ", ".join(ET.QName(k).localname + "=" + v for k,v in a.attrib.items()) for a in overrides)
        check.issue("Строка содержания", where, details, "Интервалы и отступы стиля " + name(target),
                    lambda: [props.remove(a) for a in overrides])
    right = one(props, "./w:tabs/w:tab[@w:leader='dot' and @w:val='right']")
    if target_tab is None:
        return
    if right is None:
        inherited = inherit(index, style(p), "./w:pPr/w:tabs/w:tab[@w:leader='dot' and @w:val='right']")
        desired = deepcopy(target_tab)
        if inherited is not None and abs(int(inherited.get(w("pos"))) - int(desired.get(w("pos")))) > 2:
            desired.set(w("pos"), inherited.get(w("pos")))
        def apply_tab():
            tabs = one(p, "./w:pPr/w:tabs")
            if tabs is None:
                tabs = ET.Element(w("tabs"))
            else:
                tabs = deepcopy(tabs)
            tabs.append(desired)
            set_property(p, "tabs", tabs)
        if inherited is None:
            check.issue("Табуляция содержания", where, "Нет прямой табуляции с точками",
                        f"Правая табуляция с точками, {desired.get(w('pos'))} твипов", apply_tab)
    elif abs(int(right.get(w("pos"))) - int(target_tab.get(w("pos")))) == 1:
        check.issue("Табуляция содержания", where, f"{right.get(w('pos'))} твипов",
                    f"{target_tab.get(w('pos'))} твипов и точки", lambda: right.set(w("pos"), target_tab.get(w("pos"))))


def next_table(head):
    node = neighbor(head, 1)
    while empty_p(node):
        node = neighbor(node, 1)
    return node if node is not None and node.tag == w("tbl") else None


def graphic_table_geometry(check, current, ref, label):
    def row_shape(row):
        return [(int(one(cell,"./w:tcPr/w:gridSpan/@w:val","1")),
                 val(one(cell,"./w:tcPr/w:vMerge")) or
                 ("continue" if one(cell,"./w:tcPr/w:vMerge") is not None else ""))
                for cell in row.findall(w("tc"))]

    grid = current.find(w("tblGrid"))
    ref_grid = ref.find(w("tblGrid"))
    widths = [int(x) for x in xp(ref_grid,"./w:gridCol/@w:w")] if ref_grid is not None else []
    rows = current.findall(w("tr"))
    ref_rows = ref.findall(w("tr"))
    if not widths or grid is None or len(rows)<2 or len(ref_rows)<2:
        check.issue("Сетка и выравнивание",label,"Не найдена шапка или сетка","Сетка утверждённого образца")
        return
    normal = [(1,"")] * len(widths)
    group = [(len(widths),"")]
    header_ok = all(row_shape(a)==row_shape(b) for a,b in zip(rows[:2],ref_rows[:2]))
    if not header_ok or any(row_shape(row) not in (normal,group) for row in rows[2:]):
        check.issue("Сетка и выравнивание",label,"Объединения не соответствуют образцу","Требуется распознать структуру граф")
        return
    changes = []
    for row in rows:
        at = 0
        for cell,(span,_) in zip(row.findall(w("tc")),row_shape(row)):
            expected = str(sum(widths[at:at+span]))
            at += span
            width = one(cell,"./w:tcPr/w:tcW")
            if width is None:
                check.issue("Сетка и выравнивание",label,"Отсутствует ширина ячейки","Требуется распознать сетку")
                return
            if val(width,"type")!="dxa" or val(width,"w")!=expected:
                changes.append((width,expected))
    actual_grid = xp(grid,"./w:gridCol/@w:w")
    target_grid = list(map(str,widths))
    if actual_grid != target_grid or changes:
        def repair():
            if actual_grid != target_grid:
                current.replace(grid,deepcopy(ref_grid))
            for cell_width,expected in changes:
                cell_width.set(w("type"),"dxa")
                cell_width.set(w("w"),expected)
        check.issue("Сетка таблицы",label,", ".join(actual_grid),", ".join(target_grid),repair)


def tables(check, head, example, roles, index):
    current, ref = next_table(head), next_table(example)
    label = title(head)
    if current is None or ref is None:
        check.issue("Таблица", label, "Таблица после заголовка не определена", "Таблица по образцу")
        return
    if label == "ПЕРЕЧЕНЬ ГРАФИЧЕСКОЙ ЧАСТИ":
        graphic_table_geometry(check,current,ref,label)
        return
    rows = current.findall(w("tr"))
    expected_grid = ref.find(w("tblGrid"))
    grid = current.find(w("tblGrid"))
    expected_cols = xp(expected_grid, "./w:gridCol/@w:w") if expected_grid is not None else []
    if not expected_cols or not rows or any(len(row.findall(w("tc"))) != len(expected_cols) for row in rows) or xp(current, ".//w:vMerge|.//w:gridSpan"):
        if label == "СПИСОК ИСПОЛНИТЕЛЕЙ":
            check.note("Сетка и выравнивание", label, "Использована другая сетка или объединения ячеек",
                       "Сохранена структура списка исполнителей.", "соответствует")
        else:
            check.issue("Сетка и выравнивание", label, "Столбцы или объединения отличаются", "Сверить таблицу по образцу вручную")
        return
    if grid is not None and xp(grid, "./w:gridCol/@w:w") != expected_cols:
        check.issue("Сетка таблицы", label, ", ".join(xp(grid, "./w:gridCol/@w:w")), ", ".join(expected_cols),
                    lambda: current.replace(grid, deepcopy(expected_grid)))
    props = current.find(w("tblPr"))
    borders = one(ref, "./w:tblPr/w:tblBorders")
    if label == "СПИСОК ИСПОЛНИТЕЛЕЙ" and props is not None and borders is not None:
        actual = props.find(w("tblBorders"))
        if actual is None or signature(actual) != signature(borders):
            def apply_borders():
                expected = deepcopy(borders)
                if actual is not None:
                    props.replace(actual, expected)
                else:
                    anchor = one(props, "./w:shd|./w:tblLayout|./w:tblCellMar|./w:tblLook|./w:tblCaption|./w:tblPrChange")
                    props.insert(props.index(anchor) if anchor is not None else len(props), expected)
            check.issue("Границы таблицы", label, "Границы отличаются от образца",
                        "Границы таблицы из шаблона", apply_borders)
    for i, row in enumerate(rows):
        for j, cell in enumerate(row.findall(w("tc"))):
            where = f"{label}, строка {i+1}, графа {j+1}"
            tcpr = cell.find(w("tcPr"))
            width = one(cell, "./w:tcPr/w:tcW")
            if width is not None and width.get(w("type")) == "dxa" and width.get(w("w")) != expected_cols[j]:
                check.issue("Ширина ячейки", where, width.get(w("w")), expected_cols[j],
                            lambda: width.set(w("w"), expected_cols[j]))
            example_cell = one(ref, f"./w:tr[{1 if i == 0 else 2}]/w:tc[{j+1}]")
            example_para = one(example_cell, "./w:p") if example_cell is not None else None
            expected_shade = one(example_cell, "./w:tcPr/w:shd") if example_cell is not None else None
            if label == "СПИСОК ИСПОЛНИТЕЛЕЙ" and i == 0 and tcpr is not None and expected_shade is not None:
                shade = tcpr.find(w("shd"))
                expected_shade = deepcopy(expected_shade)
                for key in ("themeFill", "themeFillTint", "themeFillShade"):
                    expected_shade.attrib.pop(w(key), None)
                if shade is None or signature(shade) != signature(expected_shade):
                    def shade_cell():
                        replacement = deepcopy(expected_shade)
                        if shade is not None:
                            tcpr.replace(shade, replacement)
                        else:
                            anchor = one(tcpr, "./w:noWrap|./w:tcMar|./w:textDirection|./w:tcFitText|./w:vAlign|./w:hideMark|./w:tcPrChange")
                            tcpr.insert(tcpr.index(anchor) if anchor is not None else len(tcpr), replacement)
                    actual_shade = shade.get(w("fill"), "по умолчанию") if shade is not None else "по умолчанию"
                    if shade is not None and shade.get(w("themeFill")):
                        actual_shade += " (цвет темы)"
                    check.issue("Фон шапки таблицы", where, actual_shade, expected_shade.get(w("fill")), shade_cell)
            expected_valign = one(example_cell, "./w:tcPr/w:vAlign/@w:val") if example_cell is not None else None
            if label == "СПИСОК ИСПОЛНИТЕЛЕЙ":
                expected_valign = "center"
            if tcpr is not None and expected_valign is not None:
                current_valign = one(tcpr, "./w:vAlign")
                if val(current_valign) != expected_valign:
                    def align_cell():
                        replacement = property_node("vAlign", expected_valign)
                        if current_valign is not None:
                            tcpr.replace(current_valign, replacement)
                        else:
                            anchor = one(tcpr, "./w:hideMark|./w:tcPrChange")
                            tcpr.insert(tcpr.index(anchor) if anchor is not None else len(tcpr), replacement)
                    check.issue("Вертикаль ячейки", where, val(current_valign) or "по умолчанию (верх)",
                                expected_valign, align_cell)
            sid = roles.get("CtrlShift1" if i == 0 else "CtrlShift2")
            direct_jc = one(example_para, "./w:pPr/w:jc/@w:val") if example_para is not None else None
            target_jc = "center" if label == "СПИСОК ИСПОЛНИТЕЛЕЙ" else direct_jc
            for para in cell.findall(w("p")):
                if sid and style(para) != sid:
                    old_style = index.get(style(para))
                    check.issue("Стиль ячейки", where, name(old_style) if old_style is not None else "Обычный",
                                name(index[sid]),
                                lambda: set_property(para, "pStyle", property_node("pStyle", sid)))
                direct_jc = one(para, "./w:pPr/w:jc/@w:val")
                current_jc = direct_jc or val(inherit(index, style(para), "./w:pPr/w:jc"))
                if target_jc and current_jc != target_jc:
                    check.issue("Горизонталь ячейки", where, current_jc or "по умолчанию", target_jc,
                                lambda: set_property(para, "jc", property_node("jc", target_jc)))


def replace_company(text):
    return COMPANY.sub(lambda m: REPLACEMENTS[m[0]], text)


def editable_paragraphs(tree):
    for p in xp(tree, ".//w:p"):
        yield p, [
            node for node in xp(p, ".//w:t") if next(node.iterancestors(w("p")), None) is p
        ]


UNIT_SPACE = re.compile(
    r"(?<=\d)[ \u2009]+(?=(?:км|дм|см|мм|мкм|м(?:[²³23]|\s*/\s*с(?:[²2])?)?|"
    r"га|кг|мг|мл|т(?=\s*[,.;:)\]–—]|\s*$)|л(?=\s*[,.;:)\]–—/]|\s*$)|"
    r"кВт(?:[·⋅]ч)?|МВт|Вт|кВА|кВАр|МПа|кПа|Па|кВ|Гц|Ом|дБ(?:А)?|"
    r"°[CС]|%|‰|км/ч|мг/м[³3]|мг/л)(?![\w]))"
)


def plain_run_groups(p):
    nodes = []
    for child in p:
        if child.tag != w("r") or any(node.tag not in (w("rPr"), w("t")) for node in child):
            if nodes:
                yield nodes
                nodes = []
        else:
            nodes.extend(child.findall(w("t")))
    if nodes:
        yield nodes


def substitute_nodes(nodes, changes):
    offsets = []
    end = 0
    for node in nodes:
        start, end = end, end + len(node.text or "")
        offsets.append((node,start,end))
    for left,right,replacement in reversed(changes):
        for node,start,end in offsets:
            if start >= right:
                break
            if end <= left:
                continue
            text = node.text or ""
            node.text = text[:max(left-start,0)] + (replacement if start <= left else "") + text[right-start:]
            if node.text.startswith(" ") or node.text.endswith(" "):
                node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def nonbreaking_units(check, tree):
    changes = []
    for p in xp(tree, "./w:body/w:p|./w:body/w:tbl[position()>2]//w:p"):
        if style(p) not in {"CtrlAlt0", TABLE_BODY, TABLE_HEADER, "CtrlAlt1", "CtrlAlt2"}:
            continue
        if xp(p, ".//w:fldChar|.//w:instrText|.//w:fldSimple"):
            continue
        for nodes in plain_run_groups(p):
            text = "".join(node.text or "" for node in nodes)
            edits = [(i,i+1,"\u00a0") for m in UNIT_SPACE.finditer(text) for i in range(m.start(),m.end())]
            if edits:
                changes.append((nodes,edits))
    if changes:
        def repair():
            for nodes,edits in changes:
                substitute_nodes(nodes, edits)
        check.issue("Неразрывные пробелы в величинах", "Текст и таблицы",
                    f"Разрывных пробелов после числа: {sum(len(x) for _,x in changes)}",
                    "Число и единица измерения на одной строке", repair)


def company(check, part, tree):
    for i, (p, nodes) in enumerate(editable_paragraphs(tree), 1):
        strings = [node.text or "" for node in nodes]
        old = "".join(strings)
        fixed = replace_company(old)
        if fixed == old:
            continue
        def apply():
            start = 0
            for node, val0 in zip(nodes, strings):
                if val0:
                    node.text = fixed[start:start+len(val0)]
                start += len(val0)
        changed = ", ".join(sorted(set(COMPANY.findall(old))))
        check.issue("Название организации", f"{part}, абзац {i}", changed,
                    replace_company(changed), apply)


def add_paragraph_bookmark(tree, p, name):
    occupied = set(xp(tree, ".//w:bookmarkStart/@w:id|.//w:bookmarkEnd/@w:id"))
    serial = str(max((int(value) for value in occupied if value.isdigit()),default=-1)+1)
    start = ET.Element(w("bookmarkStart"), {w("id"):serial,w("name"):name})
    p.insert(1 if p.find(w("pPr")) is not None else 0,start)
    ET.SubElement(p,w("bookmarkEnd"),{w("id"):serial})


def broken_link_names(tree):
    names = set(xp(tree, ".//w:bookmarkStart/@w:name"))
    refs = set(xp(tree, ".//w:hyperlink/@w:anchor"))
    instructions = xp(tree, ".//w:instrText/text()|.//w:fldSimple/@w:instr")
    for s in instructions:
        m = re.search(r"\b(?:PAGEREF|REF)\s+([A-Za-z_][A-Za-z0-9_]*)", s)
        if m:
            refs.add(m[1])
    return refs - names


def verify_links(check, tree, role_map):
    for key in sorted(broken_link_names(tree)):
        check.issue("Ссылка", key, "Закладка отсутствует", "Установить точную цель ссылки")
    for p in xp(tree, ".//w:p[w:pPr/w:pStyle]"):
        if role_map.get(style(p)) not in ("13", "22"):
            continue
        label = flat(plain(p))
        if any(mark in label for mark in ("Ошибка!", "Error!")):
            check.issue("Поле содержания", label[:135], "Сообщение об ошибке в кэше поля",
                        "Восстановить ссылку или указать страницу по вёрстке")
        if re.fullmatch(r"(?:СОДЕРЖАНИЕ|СПИСОК ИСПОЛНИТЕЛЕЙ)\s*\d*", label, re.IGNORECASE):
            check.issue("Состав содержания", label, "Служебная строка включена в содержание",
                        "Установить для заголовка уровень «Основной текст» и обновить содержание с сохранением выделений")


def table_bookmarks(check, doc, role_map):
    refs = set(re.findall(r"\bREF\s+([A-Za-z_][A-Za-z0-9_]*)",
                          " ".join(xp(doc, ".//w:instrText/text()|.//w:fldSimple/@w:instr"))))
    ends = {val(e, "id"): e for e in xp(doc, ".//w:bookmarkEnd")}
    for start in xp(doc, "./w:body/w:p[w:pPr/w:sectPr]/w:bookmarkStart"):
        key = val(start, "name")
        if key not in refs or flat(plain(start.getparent())):
            continue
        caption = neighbor(start.getparent(), 1)
        if caption is None or role_map.get(style(caption)) != "CtrlAltT":
            continue
        end = ends.get(val(start, "id"))
        if end is None or end.getparent() is not caption:
            check.issue("Ссылка на таблицу", flat(plain(caption))[:120],
                        f"Закладка {key} начинается на пустом абзаце разрыва раздела",
                        "Сверить точные границы закладки в Word")
            continue
        def fix():
            caption.insert(1, start)
        check.issue("Закладка ссылки на таблицу", flat(plain(caption))[:120],
                    f"{key} начинается на разрыве раздела",
                    "Начало закладки перенесено в подпись таблицы. Обновить отображаемый номер этого поля в Word.", fix)


def advisory(check, parts, ref_parts):
    doc = parts[MAIN]
    body = one(doc, "./w:body")
    style_index = styles(parts[STYLES])
    roles = mapping(style_index, styles(ref_parts[STYLES]), None)
    all_sections = xp(doc, ".//w:sectPr")
    orientations = Counter(one(s, "./w:pgSz/@w:orient", "portrait") for s in all_sections)
    check.note("Разрывы разделов", "Документ",
               f"{len(all_sections)-1} разрывов, книжных разделов {orientations['portrait']}, альбомных {orientations['landscape']}",
               "Проверены настройки разделов в DOCX. Фактическое положение страниц требует рендеринга.", "сведения")
    # Check layout values known from the design, without changing project-specific sections.
    for i, s in enumerate(all_sections, 1):
        sz = one(s, "./w:pgSz")
        if sz is None:
            continue
        sides = sorted((int(sz.get(w("w"), "0")), int(sz.get(w("h"), "0"))))
        if not any(all(abs(a-b) <= 8 for a,b in zip(sides, sheet)) for sheet in ((11906, 16838), (16838, 23811))):
            check.issue("Формат листа", f"Раздел {i}", " × ".join(map(str, sides)) + " твипов", "Проверить формат А4 или А3")
    definitions = {p for p, _ in formula_definitions(parts[MAIN])}
    for p in body.findall(w("p")):
        if p in definitions or roles.get(style(p)) != "CtrlAlt0" or not flat(plain(p)):
            continue
        line = one(p, "./w:pPr/w:spacing/@w:line")
        indent = one(p, "./w:pPr/w:ind/@w:firstLine")
        if (line and line != "360") or (indent and indent != "709"):
            check.issue("Прямое форматирование основного текста", flat(plain(p))[:95],
                        f"Межстрочный параметр {line or 'по стилю'}, первая строка {indent or 'по стилю'}",
                        "Сверить интервал 1,5 и отступ 1,25 см с ролью этого абзаца")
    for table in body.findall(w("tbl")):
        label = neighbor(table, -1)
        if label is None or roles.get(style(label)) != "CtrlAltT":
            continue
        rows = table.findall(w("tr"))
        repeat = [row for row in rows if element_on(one(row, "./w:trPr/w:tblHeader"))]
        if len(repeat) > 4 or len(rows) >= 12:
            check.issue("Продолжение таблицы", flat(plain(label))[:120],
                        f"{len(rows)} строк, строк повтора шапки {len(repeat)}",
                        "По рендеру определить продолжение. При переходе страницы проверить надпись и нумерацию граф.")
    labels = [p for p in body.findall(w("p")) if roles.get(style(p)) == "CtrlAltR"]
    for p in labels:
        n = neighbor(p, -1)
        while empty_p(n):
            n = neighbor(n, -1)
        if n is not None and not xp(n, ".//w:drawing|.//w:pict|.//w:object"):
            check.issue("Подпись рисунка", flat(plain(p))[:100], "Рисунок перед подписью не найден",
                        "Проверить положение рисунка и подписи")
    if not any(re.search(r"\bPAGE\b", s) for p,t in parts.items() if "/footer" in p
               for s in xp(t, ".//w:instrText/text()|.//w:fldSimple/@w:instr")):
        check.issue("Поле номера страницы", "Колонтитулы", "Поле PAGE не найдено",
                    "Проверить наличие поля номера в нужных разделах")
    check.note("Пагинация и внешний вид", "Документ", "Рендеринг не выполнялся",
               "В Word сверить номера содержания, вид титула, шрифты, переносы, колонтитулы и таблицы.", "не проверено")
    check.note("Условные требования", "Документ", "Требуется проверка применимости",
               "Сверить специальные обозначения и применимость необязательных блоков шаблона.", "не проверено")


def load_parts(z):
    return {n: read(z, n) for n in z.namelist()
            if re.fullmatch(r"word/(document|styles|numbering|header\d+|footer\d+|comments|endnotes|footnotes|settings)\.xml", n)}


def standard_space(text):
    return text.replace("\u00a0", " ").replace("\u2009", " ")


def protected(tree):
    layouts = tuple(map(signature, xp(tree, ".//w:sectPr")))
    fields = tuple(xp(tree, ".//w:instrText/text()|.//w:fldSimple/@w:instr"))
    bookmarks = tuple(map(signature, xp(tree, ".//w:bookmarkStart|.//w:bookmarkEnd")))
    highlights = [(tuple(map(signature, xp(run, "./w:rPr/w:highlight|./w:rPr/w:shd"))), replace_company(standard_space(plain(run))))
                  for run in xp(tree, ".//w:r[w:rPr/w:highlight or w:rPr/w:shd]")]
    media = [(name, value) for el in tree.iter() for name, value in el.attrib.items()
             if name.endswith(("}embed", "}link")) and "relationships}" in name]
    return layouts, fields, bookmarks, highlights, media



VOLUME = re.compile(r"(Том[ \u00a0]+)\.?(\d+(?:\.\d+)*)(?:\.)?([ \u00a0]*)", re.I)
BIBLIOGRAPHY = "СПИСОК ИСПОЛЬЗУЕМЫХ МАТЕРИАЛОВ"


def volume_rows(tree):
    tables = xp(tree, "./w:body/w:tbl")[:2]
    if len(tables) != 2 or "ЗАКАЗЧИК" not in title(tables[1]):
        return []
    return [p for table in tables for p in xp(table, ".//w:p") if VOLUME.fullmatch(plain(p))]


def object_title_paragraphs(table):
    rows = []
    for row in table.findall(w("tr")):
        paragraphs = [p for p in xp(row, "./w:tc/w:p") if flat(plain(p))]
        marker = next((i for i,p in enumerate(paragraphs)
                       if title(p).replace(" ", "") == "ПРОЕКТНАЯДОКУМЕНТАЦИЯ"), None)
        if marker is not None:
            return paragraphs[:marker] or (rows[-1] if rows else [])
        if paragraphs:
            rows.append(paragraphs)
    return []


def title_text(paragraphs):
    return flat(" ".join("".join(
        (node.text or "") if node.tag == w("t") else " "
        for node in xp(p, ".//w:t|.//w:br|.//w:tab")
    ) for p in paragraphs))


def covers(check, tree, sample):
    reference_tables = xp(sample, "./w:body/w:tbl")[:2]
    tables = xp(tree, "./w:body/w:tbl")[:2]
    if len(tables) != 2 or "ЗАКАЗЧИК" not in title(tables[1]):
        return
    for table, ref, label in zip(tables, reference_tables, ("Обложка", "Титульный лист")):
        font_names = set(xp(ref, ".//w:r[w:t]/w:rPr/w:rFonts/@w:ascii"))
        if "Times New Roman" in font_names:
            font_names = {"Times New Roman"}
        if len(font_names) != 1:
            continue
        font = font_names.pop()
        keys = [w(v) for v in ("ascii", "hAnsi", "cs", "eastAsia")]
        themes = [w(v) for v in ("asciiTheme", "hAnsiTheme", "cstheme", "csTheme", "eastAsiaTheme")]
        runs = []
        for run in xp(table, ".//w:r[w:t]"):
            if not plain(run).strip():
                continue
            fonts = one(run, "./w:rPr/w:rFonts")
            if fonts is None or any(fonts.get(key) != font for key in keys[:2]) or any(fonts.get(key) for key in themes):
                runs.append(run)
        if runs:
            def set_cover_fonts():
                for run in runs:
                    prop = run.find(w("rPr"))
                    if prop is None:
                        prop = ET.Element(w("rPr"))
                        run.insert(0, prop)
                    fonts = prop.find(w("rFonts"))
                    if fonts is None:
                        fonts = ET.Element(w("rFonts"))
                        prop.insert(1 if prop.find(w("rStyle")) is not None else 0, fonts)
                    for key in themes:
                        fonts.attrib.pop(key, None)
                    for key in keys:
                        fonts.set(key, font)
            check.issue("Шрифт титульных страниц", label, f"Шрифт отличается или задан через тему, фрагментов {len(runs)}",
                        font, set_cover_fonts)
        for paragraph in xp(table,"./w:tr/w:tc/w:p"):
            text = title(paragraph)
            compact = text.replace(" ", "")
            size = ("36" if compact == "ПРОЕКТНАЯДОКУМЕНТАЦИЯ" else
                    "28" if text.startswith(("РАЗДЕЛ ", "ПОДРАЗДЕЛ ", "ЧАСТЬ ", "КНИГА ", "ТОМ ")) else None)
            if size is None:
                continue
            altered = []
            for run in xp(paragraph,"./w:r[w:t]"):
                props=run.find(w("rPr"))
                if props is None or val(one(props,"./w:sz")) != size or not element_on(one(props,"./w:b")):
                    altered.append(run)
            if altered:
                def set_title_size():
                    for run in altered:
                        props=run.find(w("rPr"))
                        if props is None:
                            props=ET.Element(w("rPr"));run.insert(0,props)
                        replace_child(props,"b",property_node("b","1"),("bCs","i","sz","szCs","lang"))
                        replace_child(props,"sz",property_node("sz",size),("szCs","highlight","lang"))
                        replace_child(props,"szCs",property_node("szCs",size),("highlight","lang"))
                check.issue("Кегль блока титула",label+" — "+flat(plain(paragraph))[:90],
                            "Кегль или начертание отличается от комментария шаблона",
                            f"Times New Roman {int(size)/2:g} пт, полужирный",set_title_size)
    rows = volume_rows(tree)
    if len(rows) != 2:
        return
    nums = [VOLUME.fullmatch(plain(p))[2] for p in rows]
    if nums[0] != nums[1]:
        check.issue("Номер тома", "Обложка и титульный лист", " / ".join(nums), "Уточнить правильный номер тома")
        return
    for p,label in zip(rows,("Обложка","Титульный лист")):
        old = plain(p)
        plan = VOLUME.fullmatch(old)
        new = "".join(plan.groups())
        if old == new:
            continue
        def fix():
            # Only punctuation is removed. Preserve the run and its formatting.
            positions = set(range(plan.end(1), plan.start(2))) | set(range(plan.end(2), plan.start(3)))
            at = 0
            for node in xp(p, ".//w:t"):
                value = node.text or ""
                node.text = "".join(ch for k,ch in enumerate(value,at) if k not in positions)
                at += len(value)
        marks = xp(p, ".//w:highlight|.//w:shd|.//w:instrText|.//w:fldSimple")
        check.issue("Номер тома", label, old, new, None if marks else fix)


def title_spacers(check, tree, sample):
    """Normalize abandoned subsection slots, not the intentional cover reserve."""
    tables = xp(tree, "./w:body/w:tbl")[:2]
    if len(tables) != 2 or "ЗАКАЗЧИК" not in title(tables[1]):
        return
    rows = tables[1].findall(w("tr"))
    reference = xp(sample, "./w:body/w:tbl")[1]
    # A normal blank spacer immediately before the volume's cipher is 340 twips.
    reference_height = one(reference, "./w:tr[w:tc/w:p/w:r/w:t='ШИФР']/preceding-sibling::w:tr[1]/w:trPr/w:trHeight")
    if reference_height is None:
        return
    normal = int(val(reference_height))
    for i, row in enumerate(rows):
        height = one(row, "./w:trPr/w:trHeight")
        previous = title(rows[i-1]) if i else ""
        if (height is None or int(val(height)) <= normal * 2
                or not previous.startswith("РАЗДЕЛ ") or not empty_cover_spacer(row)
                or xp(row, ".//w:br|.//w:fldChar|.//w:fldSimple|.//w:bookmarkStart|.//w:sdt|.//w:vMerge")):
            continue
        def fix(height=height):
            height.set(w("val"), str(normal))
            height.set(w("hRule"), "atLeast")
        check.issue("Пустой блок титульного листа", "После названия раздела",
                    f"Пустая строка высотой минимум {int(val(height))/20:g} пт",
                    f"Сохранить строку, высота обычного разделителя шаблона {normal/20:g} пт", fix)
    check.note("Размещение титульных страниц", "Обложка и титульный лист",
               "Структурная проверка не определяет фактическую высоту текста",
               "Проверить рендер: каждый лист целиком на одной странице, город и год на своём листе",
               "не проверено")


def bibliography_rows(tree):
    body = one(tree, "./w:body")
    started = False
    result = []
    for p in body:
        if p.tag == w("sectPr"):
            break
        if p.tag != w("p"):
            if started and p.tag in (w("tbl"), w("sdt")):
                break
            continue
        if title(p) == BIBLIOGRAPHY:
            started = True
            continue
        if started and flat(plain(p)):
            if not (re.match(r"\s*\d+\.\s+", plain(p)) or style(p) == "CtrlAlt2"
                    or one(p, "./w:pPr/w:numPr/w:numId/@w:val", "0") != "0"):
                break
            result.append(p)
    return result


def bibliography(check, tree, parts, ref):
    rows = bibliography_rows(tree)
    examples = bibliography_rows(ref[MAIN])
    numbering = parts.get(NUMBERING)
    if not rows or not examples or numbering is None:
        return
    example = examples[0]
    indent = one(example, "./w:pPr/w:ind")
    reference_id = one(example, "./w:pPr/w:numPr/w:numId/@w:val")
    reference = one(ref[NUMBERING], f"./w:num[@w:numId='{reference_id}']")
    if reference is None or indent is None:
        return
    nums = {val(num, "numId"): num for num in numbering.findall(w("num"))}
    def definition(num):
        return tuple(signature(child) for child in num) if num is not None else ()

    items = []
    for p in rows:
        prefix = re.match(r"\s*(\d+)\.\s+", plain(p))
        if prefix:
            first = one(p, "./w:r/w:t")
            if (first is None
                    or not (first.text or "").startswith(prefix[0])
                    or xp(first.getparent(), "./w:rPr/w:highlight|./w:rPr/w:shd")):
                check.issue("Нумерация списка материалов", f"{BIBLIOGRAPHY}: {flat(plain(p))[:100]}",
                            "Ручной номер смешан с форматированием или защищённым текстом пункта",
                            "Проверить нумерацию и сохранность выделения")
                return
            items.append((first, prefix.end()))
    ids = {one(p, "./w:pPr/w:numPr/w:numId/@w:val") for p in rows}
    local_id = next(iter(ids)) if len(ids) == 1 else None
    local = nums.get(local_id)
    used_outside = any(val(node) == local_id and node.getparent().getparent().getparent() not in rows
                       for node in xp(tree, ".//w:pPr/w:numPr/w:numId"))
    same_list = not used_outside and definition(local) == definition(reference)
    if not items and same_list and all(
        style(p) == style(example) and val(one(p, "./w:pPr/w:numPr/w:ilvl"), "val") == "0"
        and same_xml(one(p, "./w:pPr/w:ind"), indent) and one(p, "./w:pPr/w:tabs") is None
        for p in rows
    ):
        return

    def fix():
        number_id = local_id
        if not same_list:
            number_id = str(max(map(int, nums)) + 1)
            clone = deepcopy(reference)
            clone.set(w("numId"), number_id)
            tail = one(numbering, "./w:numIdMacAtCleanup")
            numbering.insert(numbering.index(tail) if tail is not None else len(numbering), clone)
        for node, end in items:
            node.text = node.text[end:]
        for p in rows:
            set_property(p, "pStyle", property_node("pStyle", style(example)))
            set_property(p, "ind", indent)
            tabs = one(p, "./w:pPr/w:tabs")
            if tabs is not None:
                tabs.getparent().remove(tabs)
            props = ET.Element(w("numPr"))
            props.append(property_node("ilvl", "0"))
            props.append(property_node("numId", number_id))
            set_property(p, "numPr", props)
    check.issue("Нумерация списка материалов", BIBLIOGRAPHY,
                f"Нумерация или отступы отличаются от образца, пунктов {len(rows)}",
                "Стиль «НУМЕРОВАННЫЙ», единый список с 1 и отступ 1,25 см у всех пунктов", fix)


INFO = "ИНФОРМАЦИЯ ОБ ИСПОЛНИТЕЛЕ"
CERTIFICATE = "СПРАВКА О СООТВЕТСТВИИ"
ORGANIZATION = "Организация оказывает"
SERVICES = "В список услуг нашей проектной организации"


def performer_info(tree, include_end=False):
    section = []
    active = False
    for p in one(tree, "./w:body"):
        if p.tag != w("p"):
            if active and p.tag in (w("tbl"), w("sectPr")):
                break
            continue
        if title(p) == INFO:
            active = True
        if not active:
            continue
        if title(p).startswith(CERTIFICATE) or (section and style(p) in BODY_HEADS):
            if include_end:
                section.append(p)
            break
        section.append(p)
    return section


def organization_pair(section):
    for first, second in zip(section, section[1:]):
        if plain(first).startswith(ORGANIZATION) and plain(second).startswith(SERVICES):
            return first, second
    return None


def service_groups(section):
    for i, p in enumerate(section):
        text = title(p)
        if text.startswith("ЗАДАЧЕЙ КОМПАНИИ ЯВЛЯЕТСЯ"):
            kind = "Услуги"
        elif text.startswith(("РЕГИСТРАЦИОННЫЙ НОМЕР ЧЛЕНА СРО", "НА ВСЕ ПЕРЕЧИСЛЕННЫЕ ВИДЫ РАБОТ")):
            kind = "Регистрационные номера СРО"
        else:
            continue
        group = []
        for point in section[i+1:]:
            if not plain(point).strip() or title(point).startswith(("АО ", "КООРДИНАТЫ", CERTIFICATE)):
                break
            group.append(point)
        if group:
            yield kind, group


def same_list(current, reference, num_id):
    """The catalog merge reserves the template's IDs. Check the actual list too."""
    if current is None or reference is None or not num_id:
        return False
    query = f"./w:num[@w:numId='{num_id}']"
    left, right = one(current, query, None), one(reference, query, None)
    if left is None or right is None or signature(left)!=signature(right):
        return False
    num_abstract = one(right, "./w:abstractNumId/@w:val")
    query = f"./w:abstractNum[@w:abstractNumId='{num_abstract}']"
    left, right = one(current, query, None), one(reference, query, None)
    return left is not None and right is not None and signature(left)==signature(right)


def info_layout(check, parts, reference):
    tree = parts[MAIN]
    current = performer_info(tree, include_end=True)
    if not current:
        return
    sample = performer_info(reference[MAIN], include_end=True)
    sample_by_text = {flat(plain(p)): p for p in sample if plain(p).strip()}
    for p in current:
        example = sample_by_text.get(flat(plain(p)))
        forced = one(p, "./w:pPr/w:pageBreakBefore")
        if (example is not None and style(example) == "CtrlAlt0" and element_on(forced)
                and one(example, "./w:pPr/w:pageBreakBefore") is None):
            check.issue("Переход внутри сведений об исполнителе",flat(plain(p))[:100],
                        "Принудительное начало новой страницы отсутствует в образце",
                        "Непрерывный блок по шаблону",lambda: forced.getparent().remove(forced))
    groups = dict(service_groups(current))
    for label in ("Услуги", "Регистрационные номера СРО"):
        if label not in groups:
            check.issue("Распознавание сведений об исполнителе", INFO, f"Не распознана группа: {label}",
                        "Проверить структуру группы по шаблону; сведения не заменять шаблонными")
    reference_text = [flat(plain(p)) for p in sample if plain(p).startswith(ORGANIZATION)]
    actual_text = [flat(plain(p)) for p in current if plain(p).startswith(ORGANIZATION)]
    if reference_text and actual_text and reference_text != actual_text and organization_pair(current) is None:
        check.issue("Состав сведений об исполнителе", INFO,
                    "Формулировка описания организации отличается от образца",
                    "Сохранить сведения документа, проверить полноту; не подменять содержание оформлением")
    styles_current, styles_reference = styles(parts[STYLES]), styles(reference[STYLES])
    roles = mapping(styles_current, styles_reference, None)
    matching_main = [sid for sid, dest in roles.items() if dest == "CtrlAlt0"]
    exact = (styles_current.get("CtrlAlt0") is not None
             and signature(styles_current["CtrlAlt0"])==signature(styles_reference["CtrlAlt0"]))
    for label, group in service_groups(current):
        template_group = dict(service_groups(sample)).get(label)
        if not template_group:
            continue
        example = template_group[0]
        expected_num = one(example, "./w:pPr/w:numPr", None)
        expected_ind = one(example, "./w:pPr/w:ind", None)
        if expected_num is None or expected_ind is None:
            continue
        num_id = one(expected_num, "./w:numId/@w:val")
        different = []
        for para in group:
            actual = one(para, "./w:pPr/w:numPr", None)
            indent = one(para, "./w:pPr/w:ind", None)
            if (style(para)!="CtrlAlt0" or actual is None or indent is None
                    or signature(actual)!=signature(expected_num) or signature(indent)!=signature(expected_ind)
                    or one(para, "./w:pPr/w:tabs", None) is not None):
                different.append(para)
        if not different:
            continue
        def fix():
            for para in different:
                set_property(para, "pStyle", property_node("pStyle", "CtrlAlt0"))
                set_property(para, "numPr", expected_num)
                set_property(para, "ind", expected_ind)
                props = para.find(w("pPr"))
                if (tabs := props.find(w("tabs"))) is not None:
                    props.remove(tabs)
        safe = (exact and same_list(parts.get(NUMBERING), reference.get(NUMBERING), num_id)
                and all(style(para) in matching_main or roles.get(style(para))=="CtrlAlt1" for para in group)
                and not any(xp(para, "./w:r/w:tab|./w:r/w:ptab") for para in group))
        mark = "тире" if label == "Услуги" else "круглый маркер"
        check.issue("Список как в шаблоне", f"{INFO} — {label}",
                    f"Отличаются настройка списка или отступы, строк {len(different)}",
                    f"Стиль «ОСНОВНОЙ», {mark}, пробел после маркера", fix if safe else None)

    pair = organization_pair(current)
    if pair:
        first, second = pair
        paragraph = next((p for p in sample if plain(p).startswith(ORGANIZATION)), None)
        if (paragraph is not None and flat(plain(first)+" "+plain(second))==flat(plain(paragraph))
                and roles.get(style(first))==roles.get(style(second))=="CtrlAlt0"
                and first.getnext() is second and not xp(second, "./*[not(self::w:pPr or self::w:r)]|./w:pPr/w:sectPr")
                and not xp(second, ".//w:br|.//w:instrText|.//w:fldSimple|.//w:object|.//w:drawing")):
            def combine():
                spacer = ET.SubElement(first,w("r"))
                space = ET.SubElement(spacer,w("t"),{"{http://www.w3.org/XML/1998/namespace}space":"preserve"})
                space.text = " "
                for item in second.findall(w("r")):
                    first.append(item)
                second.getparent().remove(second)
            check.issue("Абзац сведений об исполнителе", INFO,
                        "«Организация оказывает…» и «В список услуг…» в разных абзацах",
                        "Один абзац с тем же текстом, как в шаблоне", combine)

    for p in current:
        if not title(p).startswith("E-MAIL:") or page_break(p):
            continue
        separator = neighbor(p, 1)
        after = neighbor(separator, 1) if separator is not None else None
        while empty_p(after) and not page_break(after):
            after = neighbor(after, 1)
        if (after is None or not title(after).startswith(CERTIFICATE) or separator.tag != w("p")
                or set(child.tag for child in separator) - {w("pPr"),w("r")}
                or xp(separator, "./w:pPr/w:sectPr|.//w:t|.//w:bookmarkStart|.//w:bookmarkEnd|.//w:highlight|.//w:shd")):
            continue
        runs = xp(separator, "./w:r[w:br[@w:type='page']]")
        if len(runs)!=1 or len(xp(separator, ".//w:br"))!=1 or len(separator.findall(w("r")))!=1:
            continue
        def inline():
            p.append(runs[0])
            separator.getparent().remove(separator)
        check.issue("Положение разрыва", f"{INFO} — после E-mail",
                    "Разрыв на отдельном пустом абзаце", "Разрыв в конце абзаца E-mail", inline)



def certificate_signature(check, parts, reference):
    def signatures(tree):
        body = one(tree, "./w:body")
        in_certificate = False
        for child in body:
            if child.tag == w("p") and (style(child) == "Ctrl0" or title(child).startswith(CERTIFICATE)):
                in_certificate = title(child).startswith(CERTIFICATE)
            if in_certificate and child.tag == w("tbl"):
                yield from (row for row in child.findall(w("tr"))
                            if any(title(cell) == "ГЛАВНЫЙ ИНЖЕНЕР ПРОЕКТА" for cell in row.findall(w("tc"))))

    sample = next(signatures(reference[MAIN]), None)
    if sample is None:
        return
    example = one(sample, "./w:tc/w:p/w:r[w:t]/w:rPr")
    if example is None:
        return
    expected = {key: one(example, "./w:" + key) for key in ("rFonts", "b", "sz", "szCs")}
    for row in signatures(parts[MAIN]):
        changes = []
        for run in xp(row, ".//w:r[w:t]"):
            props = run.find(w("rPr"))
            if any(not same_xml(props.find(w(key)) if props is not None else None, value) for key,value in expected.items()):
                changes.append(run)
        if changes:
            def fix():
                for run in changes:
                    props = run.find(w("rPr"))
                    if props is None:
                        props = ET.Element(w("rPr"))
                        run.insert(0, props)
                    for key,value in expected.items():
                        replace_child(props, key, value, {"rFonts": ("b","bCs","i","color","sz"),
                                       "b": ("bCs","i","color","sz"),
                                       "sz": ("szCs","highlight","u","lang"),
                                       "szCs": ("highlight","u","lang")}[key])
            check.issue("Шрифт подписи ГИП", CERTIFICATE, "Параметры шрифта отличаются от образца",
                        "Times New Roman, 12 пт, полужирный", fix)


def footer_name_paragraphs(footer):
    number = one(footer, "./w:p[.//w:instrText[contains(.,'PAGE')]]")
    if number is not None:
        table = number.getprevious()
        if table is None or table.tag != w("tbl"):
            return []
        cells = xp(table, "./w:tr/w:tc")
        return xp(cells[0], "./w:p[w:r/w:t]") if len(cells) == 1 else []
    table = one(footer, "./w:tbl[.//w:instrText[contains(.,'PAGE')]]")
    cells = xp(table, "./w:tr/w:tc") if table is not None else []
    if len(cells) == 2 and xp(cells[1], ".//w:instrText[contains(.,'PAGE')]"):
        return xp(cells[0], "./w:p[w:r/w:t]")
    return []


def footer_layout(check, parts, reference):
    style_index=styles(parts[STYLES])
    sample_index=styles(reference[STYLES])
    valid = ("ad" in style_index and "ad" in sample_index
             and signature(style_index["ad"])==signature(sample_index["ad"]))
    if not valid:
        return
    example = next((tree for key,tree in reference.items() if "/footer" in key
                    and xp(tree, "./w:tbl/w:tr/w:tc/w:p[w:pPr/w:pStyle/@w:val='ad'][w:r/w:t]")
                    and xp(tree, "./w:p[.//w:instrText[contains(.,'PAGE')]]")), None)
    if example is None:
        return
    example_number = one(example, "./w:p[.//w:instrText[contains(.,'PAGE')]]", None)
    expected_spacing = one(example_number, "./w:pPr/w:spacing", None)
    if expected_spacing is None:
        return
    tables = xp(parts[MAIN], "./w:body/w:tbl")[:2]
    object_name = title_text(object_title_paragraphs(tables[1])) if len(tables) == 2 and "ЗАКАЗЧИК" in title(tables[1]) else ""
    for part, footer in parts.items():
        if not re.fullmatch(r"word/footer\d+\.xml",part):
            continue
        number = one(footer, "./w:p[.//w:instrText[contains(.,'PAGE')]]", None)
        if number is not None:
            actual = one(number,"./w:pPr/w:spacing",None)
            if actual is None or actual.get(w("after"))!=expected_spacing.get(w("after")):
                old = actual.get(w("after"),"по умолчанию") if actual is not None else "по умолчанию"
                def spacing():
                    node=deepcopy(actual) if actual is not None else ET.Element(w("spacing"))
                    node.set(w("after"),expected_spacing.get(w("after")))
                    set_property(number, "spacing", node)
                check.issue("Интервал в колонтитуле", part, "После абзаца с номером — "+old,
                            "После абзаца с номером — 0 пт, как в шаблоне", spacing)
        title_paras = footer_name_paragraphs(footer)
        if object_name and title_paras:
            actual_name = title_text(title_paras)
            if actual_name != object_name:
                safe = all(not xp(p, ".//w:highlight|.//w:shd|.//w:fldChar|.//w:fldSimple|.//w:drawing|.//w:hyperlink|.//w:sdt")
                           for p in title_paras)
                def fix_name():
                    text_nodes = [node for p in title_paras for node in xp(p, ".//w:t")]
                    text_nodes[0].text = object_name
                    for node in text_nodes[1:]:
                        node.text = ""
                    for para in title_paras:
                        for node in xp(para, ".//w:br|.//w:tab[not(ancestor::w:pPr)]"):
                            node.getparent().remove(node)
                    for para in title_paras[1:]:
                        if not xp(para, ".//w:bookmarkStart|.//w:bookmarkEnd|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference"):
                            para.getparent().remove(para)
                check.issue("Название объекта в нижнем колонтитуле", part, actual_name,
                            "Название с титульного листа", fix_name if safe else None)
        for para in title_paras:
            if para.getparent() is None:
                continue
            font = one(sample_index["ad"], "./w:rPr/w:rFonts/@w:ascii", "Times New Roman")
            edits = table_font_edits(para, font, "22")
            if style(para) == "ad" and not edits:
                continue
            def style_footer():
                for parent, prop, _ in edits:
                    parent.remove(prop)
                set_property(para, "pStyle", property_node("pStyle", "ad"))
                props=para.find(w("pPr"))
                for key in ("spacing","ind","jc"):
                    direct=props.find(w(key))
                    if direct is not None:
                        props.remove(direct)
            check.issue("Стиль нижнего колонтитула", part, "ОСНОВНОЙ с ручным форматированием",
                        "Нижний колонтитул, параметры по стилю шаблона", style_footer)



EXPERTISE_STAGES = {"before-expertise": "До экспертизы", "after-expertise": "После экспертизы"}
COVER_GRID = ("3798", "567", "2835", "1134", "1164")
REVISION_HEADERS = {"изм", "изменение"}, {"документа", "номердокумента", "док", "номердок"}, {"подпись"}, {"дата"}


def cover_revision_block(tree):
    table = one(tree, "./w:body/w:tbl[1]", None)
    if table is None or tuple(xp(table, "./w:tblGrid/w:gridCol/@w:w")) != COVER_GRID:
        return None
    rows = table.findall(w("tr"))
    volume_rows = [i for i, row in enumerate(rows) if re.fullmatch(r"ТОМ(?:\s+[\d.]+)?", title(row))]
    if len(volume_rows) != 1:
        return None
    start = volume_rows[0] + 2
    block = rows[start:start+6]
    if len(block) != 6 or not empty_cover_spacer(rows[start-1]):
        return None
    if any(len(row.findall(w("tc"))) != 5 or xp(row, "./w:tc/w:tcPr/w:gridSpan|./w:tc/w:tcPr/w:vMerge")
           for row in block):
        return None
    return block


def empty_cover_spacer(row):
    return not flat(plain(row)) and not xp(row, ".//w:drawing|.//w:pict|.//w:object|.//w:sectPr")


def revision_header_cells(block):
    if block is None:
        return []
    cells = block[0].findall(w("tc"))[1:]
    labels = [re.sub(r"[^а-яё]", "", title(cell).lower()) for cell in cells]
    return cells if all(not key or key in aliases for key, aliases in zip(labels, REVISION_HEADERS)) else []


def replace_child(parent, name, template, before=()):
    old = parent.find(w(name))
    if old is not None:
        parent.remove(old)
    if template is None:
        return
    anchor = next((child for child in parent if child.tag in {w(key) for key in before}), None)
    parent.insert(parent.index(anchor) if anchor is not None else len(parent), deepcopy(template))


def revision_font(props):
    fonts = ET.Element(w("rFonts"), {w(key):"Times New Roman" for key in ("ascii","hAnsi","eastAsia","cs")})
    replace_child(props, "rFonts", fonts, ("b","bCs","i","sz","color","noProof","lang"))
    replace_child(props, "b", property_node("b", "1"), ("bCs","i","sz","color","noProof","lang"))
    for name in ("sz","szCs"):
        replace_child(props, name, property_node(name,"22"),
                      ("szCs","highlight","u","effect","bdr","shd","vertAlign","rtl","cs","em","lang"))


def format_revision_cells(block, reference, show):
    for i, (row, example) in enumerate(zip(block, reference)):
        if show:
            trpr = row.find(w("trPr"))
            if trpr is None:
                trpr = ET.Element(w("trPr"))
                row.insert(0,trpr)
            replace_child(trpr, "trHeight", one(example,"./w:trPr/w:trHeight",None),
                          ("tblHeader","tblCellSpacing","jc","hidden","ins","del","trPrChange"))
        for j, (cell, sample) in enumerate(zip(row.findall(w("tc")), example.findall(w("tc")))):
            props = cell.find(w("tcPr"))
            if props is None:
                props = ET.Element(w("tcPr"))
                cell.insert(0,props)
            borders = one(sample, "./w:tcPr/w:tcBorders", None) if show else None
            if (existing := props.find(w("tcBorders"))) is not None and (borders is None or signature(existing)!=signature(borders)):
                props.remove(existing)
            if borders is not None and props.find(w("tcBorders")) is None:
                replace_child(props, "tcBorders", borders,
                              ("shd","noWrap","tcMar","textDirection","tcFitText","vAlign","hideMark","tcPrChange"))
            if not show:
                # Explicit nil defeats inherited table borders; rows and sizes remain.
                hidden = ET.Element(w("tcBorders"))
                for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                    ET.SubElement(hidden, w(edge), {w("val"): "nil"})
                replace_child(props, "tcBorders", hidden,
                              ("shd","noWrap","tcMar","textDirection","tcFitText","vAlign","hideMark","tcPrChange"))
                if i == 0 and j:
                    for run_text in xp(cell, ".//w:t"):
                        run_text.text = ""
                continue
            replace_child(props, "tcW", one(sample,"./w:tcPr/w:tcW",None),
                          ("gridSpan","hMerge","vMerge","tcBorders","shd","noWrap","tcMar","vAlign","tcPrChange"))
            if not j:
                continue
            replace_child(props, "vAlign", property_node("vAlign","center"), ("hideMark","tcPrChange"))
            if i == 0:
                paragraph = cell.find(w("p"))
                for run in paragraph.findall(w("r")):
                    paragraph.remove(run)
                run = ET.SubElement(paragraph,w("r"))
                header = ET.SubElement(run,w("t"))
                header.text = plain(sample)
            for paragraph in cell.findall(w("p")):
                set_property(paragraph, "jc", property_node("jc","center"))
                spacing = one(sample,"./w:p/w:pPr/w:spacing",None)
                if spacing is not None:
                    set_property(paragraph,"spacing",spacing)
                indent = one(sample,"./w:p/w:pPr/w:ind",None)
                if indent is not None:
                    set_property(paragraph,"ind",indent)
                mark = one(paragraph,"./w:pPr/w:rPr",None)
                if mark is None:
                    set_property(paragraph,"rPr",ET.Element(w("rPr")))
                    mark = one(paragraph,"./w:pPr/w:rPr",None)
                revision_font(mark)
                for run in xp(paragraph,"./w:r[w:t]"):
                    p = run.find(w("rPr"))
                    if p is None:
                        p = ET.Element(w("rPr"))
                        run.insert(0,p)
                    revision_font(p)


def cover_expertise(check, current, sample, stage):
    rule = "Таблица изменений на обложке"
    where = "Обложка"
    if stage is None:
        check.note(rule, where, "Этап выпуска не указан", "Сохранено текущее состояние блока без определения этапа", "не проверено")
        return
    block = cover_revision_block(current)
    reference = cover_revision_block(sample)
    headers = revision_header_cells(block)
    if not headers or reference is None:
        check.issue(rule, where, "Место для таблицы с графами «Изм. / № Документа / Подпись / Дата» не распознано",
                    f"{EXPERTISE_STAGES[stage]} — сверить обложку по шаблону")
        return
    show = stage == "after-expertise"
    entries = any(flat(plain(row)) or xp(row, ".//w:drawing|.//w:pict|.//w:object|.//w:instrText") for row in block[1:])
    if not show and entries:
        check.issue(rule, where, "При этапе «До экспертизы» в блоке есть записи",
                    "Уточнить этап или проверить записи вручную")
        return
    reserved = any(xp(row, "./w:tc/w:tcPr/w:tcBorders/*[not(@w:val='none' or @w:val='nil')]") for row in block)
    titled = any(flat(plain(cell)) for cell in headers)
    explicit_hidden = all(len(xp(cell, "./w:tcPr/w:tcBorders/*[@w:val='nil']")) >= 6
                          for row in block for cell in row.findall(w("tc")))
    if not show and not reserved and not titled and explicit_hidden:
        check.note(rule, where, "Строки зарезервированы, рамка и заголовки скрыты",
                   "Таблица скрыта до экспертизы", "соответствует")
        return
    # Header rows can be reconstructed only when they contain ordinary, unannotated text.
    if any(len(cell.findall(w("p"))) != 1 or xp(cell, ".//w:highlight|.//w:shd|.//w:bookmarkStart|.//w:bookmarkEnd|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference|.//w:fldSimple|.//w:fldChar|.//w:drawing|.//w:pict|.//w:object|.//w:ins|.//w:del|.//w:hyperlink|.//w:sdt")
           for cell in headers):
        check.issue(rule, where, "В шапке есть дополнительная разметка", "Сверить шапку с шаблоном и сохранить пометки")
        return
    planned = [deepcopy(row) for row in block]
    format_revision_cells(planned, reference, show)
    before = ("Видимая таблица" if reserved or titled else "Пустые скрытые строки") + (", с записями" if entries else ", без записей")
    if show:
        expected = "Таблица по шаблону, пять строк для записей, Times New Roman 11 пт"
    else:
        expected = "Подписи граф и границы скрыты, шесть строк обложки сохранены"
    if [signature(row) for row in planned] == [signature(row) for row in block]:
        check.note(rule,where,before,expected,"соответствует")
        return
    def apply():
        for old,new in zip(block,planned):
            old.getparent().replace(old,new)
    check.issue(rule,where,before,expected,apply)


def canonical_hidden_reserve(check, tree, sample):
    block=cover_revision_block(tree)
    reference=cover_revision_block(sample)
    if block is None or reference is None or any(plain(row).strip() for row in block):
        return
    if any(xp(row,".//w:highlight|.//w:shd|.//w:bookmarkStart|.//w:bookmarkEnd|.//w:drawing|.//w:instrText") for row in block):
        return
    if any(xp(row,"./w:tc/w:tcPr/w:tcBorders/*[not(@w:val='none' or @w:val='nil')]") for row in block):
        return
    planned=[deepcopy(row) for row in reference]
    for row in planned:
        for mark in xp(row,'.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference|.//w:bookmarkStart|.//w:bookmarkEnd'):
            mark.getparent().remove(mark)
    format_revision_cells(planned,reference,False)
    if [signature(row) for row in block]==[signature(row) for row in planned]:
        return
    def apply():
        for old,new in zip(block,planned):
            old.getparent().replace(old,new)
    check.issue("Скрытый блок из шаблона","Обложка","Служебное оформление пустых ячеек отличается",
                "Скопированы шесть строк шаблона; удалены только текст шапки и комментарии, отключены границы",apply)



TABLE_HEADER = profile.PROFILE["header"].style
TABLE_BODY = profile.PROFILE["cell"].style
CONTINUATION_TITLE = re.compile(r"(Продолжение таблицы)\s*(\d+(?:\.\d+)*)", re.I)


def is_continuation_title(node):
    return node is not None and CONTINUATION_TITLE.fullmatch(flat(plain(node))) is not None


def continuation_roles(check, tree):
    query = "./w:body/w:p|./w:body/w:tbl/w:tr[1]/w:tc/w:p"
    for p in xp(tree,query):
        match = CONTINUATION_TITLE.fullmatch(flat(plain(p)))
        if not match:
            continue
        nodes = xp(p,"./w:r/w:t")
        direct = "".join(node.text or "" for node in nodes)
        adjacent = re.search(r"(?i)таблицы(?=\d)",direct)
        # Keep a highlighted run intact if the missing space is inside it.
        has_markup = xp(p,".//w:fldChar|.//w:fldSimple|.//w:highlight|.//w:shd")
        if style(p) == "CtrlAlt0" and (adjacent is None or has_markup):
            continue
        def fix():
            set_property(p,"pStyle",property_node("pStyle","CtrlAlt0"))
            if adjacent is not None and not has_markup:
                offset = adjacent.end()-1
                substitute_nodes(nodes,[(offset,offset+1,direct[offset]+" ")])
        check.issue("Подпись продолжения таблицы",flat(plain(p)),
                    "Отсутствует стиль шаблона или пробел перед номером",
                    "Стиль «ОСНОВНОЙ» и пробел перед номером таблицы",fix)


def column_number_values(row):
    values = [flat(plain(cell)) for cell in row.findall(w("tc"))]
    numbers = [value for value in values if value]
    if len(numbers) > 1 and numbers == [str(i) for i in range(1, len(numbers)+1)]:
        return numbers
    return []


def cell_ranges(row):
    """Half-open logical column intervals, including omitted leading columns."""
    start = int(one(row, "./w:trPr/w:gridBefore/@w:val", "0"))
    for cell in row.findall(w("tc")):
        end = start + max(1, int(one(cell, "./w:tcPr/w:gridSpan/@w:val", "1")))
        yield start, end, cell
        start = end


def header_children(parent, child):
    # A horizontal group branches into subheadings, or a vertical heading
    # continues at the same grid position. Never infer from cell count alone.
    above = list(cell_ranges(parent))
    below = list(cell_ranges(child))
    borders = {x for a, b, _ in below for x in (a, b)}
    for a, b, cell in above:
        if one(cell, "./w:tcPr/w:vMerge") is not None and any(
                (x, y) == (a, b) and xp(c, "./w:tcPr/w:vMerge[not(@w:val='restart')]")
                for x, y, c in below):
            return True
        if len(above) > 1 and a in borders and b in borders and any(a < x < b for x in borders):
            return True
    return False


def first_header_rows(rows):
    if not rows:
        return set()
    indices = {0}
    if column_number_values(rows[0]):
        return indices
    # Some authors select the entire table before enabling "repeat header".
    # Disregard that signal only when data rows provide independent evidence.
    all_repeat = len(rows) > 1 and all(element_on(one(r, "./w:trPr/w:tblHeader")) for r in rows)
    def numeric_data(r):
        cells = r.findall(w("tc"))
        return not column_number_values(r) and sum(
            bool(re.match(r"^[+-]?\d[\d\s,.]*", flat(plain(cell)))) for cell in cells
        ) >= 2
    unreliable_repeat = all_repeat and any(numeric_data(r) for r in rows[1:])
    for i, row in enumerate(rows[1:], 1):
        cells = row.findall(w("tc"))
        values = [flat(plain(cell)) for cell in cells]
        numbered = bool(column_number_values(row))
        featured = not unreliable_repeat and element_on(one(row, "./w:trPr/w:tblHeader", None))
        units = [flat(plain(para)) for cell in cells for para in cell.findall(w("p"))]
        units = [text for text in units if text and text not in {"-", "–", "—"}]
        unit = (r"(?:шт|ед|л|м[²³23]?|км|к[вВ]т|чел|час|ч|сут|га|кг|т|маш[.-]?час)\.?"
                r"(?:\s*/\s*(?:\d+\s*)?(?:ч|час|км|сут|пер\.ст[рp]-?ва)\.?)?")
        unit_row = len(units) >= 2 and all(re.fullmatch(rf"{unit}(?:\s*{unit})*", text, re.I) for text in units)
        merged_header = all(not text for text in values) and any(
            xp(cell, "./w:tcPr/w:vMerge[not(@w:val='restart')]") for cell in cells)
        next_cells = rows[i+1].findall(w("tc")) if i+1 < len(rows) else []
        if (featured and not numbered and values[:1] == ["1"] and next_cells
                and flat(plain(next_cells[0])) == "2"
                and any(re.search(r"[А-Яа-яЁёA-Za-z]{4,}", text) for text in values[1:])
                and any(re.search(r"[А-Яа-яЁёA-Za-z]{4,}", plain(cell)) for cell in next_cells[1:])):
            break
        if numbered:
            indices.add(i)
            break
        branches = (not numeric_data(row) and not re.fullmatch(r"[0-9]+[.)]?", values[0] if values else "")
                    and header_children(rows[i-1], row))
        # Complex merged headers may lack repeat flags but end at an existing column-number row.
        next_number_row = any(column_number_values(candidate) for candidate in rows[i+1:5])
        merged_group = i < 4 and next_number_row and any(
            xp(candidate, "./w:tc/w:tcPr/w:vMerge|./w:tc/w:tcPr/w:gridSpan") for candidate in rows[:i+1])
        if not (featured or branches or unit_row or merged_header or merged_group):
            break
        indices.add(i)
    return indices


def table_font_edits(para, family, size):
    edits = []
    properties = xp(para, "./w:pPr/w:rPr|./w:r[w:t]/w:rPr|./w:hyperlink/w:r[w:t]/w:rPr")
    for prop in properties:
        direct_font = prop.find(w("rFonts"))
        run = prop.getparent()
        if direct_font is not None:
            values = [value for key, value in direct_font.attrib.items()
                      if ET.QName(key).localname != "hint"]
            font_override = any(v != family for v in values) or any(
                ET.QName(key).localname.lower().endswith("theme") for key in direct_font.attrib)
            # Symbol-only legacy runs may use a specific glyph map.
            glyph_map = any(v.casefold() in {"symbol", "wingdings", "webdings", "cambria math"} for v in values)
            literal_symbol = run.tag == w("r") and plain(run) and not any(ch.isalnum() for ch in plain(run))
            if font_override and not (glyph_map and literal_symbol):
                edits.append((prop, direct_font, "шрифт " + ", ".join(sorted(set(values)))))
        for key in ("sz", "szCs"):
            node = prop.find(w(key))
            if node is not None and val(node) != size:
                edits.append((prop, node, f"кегль {int(val(node))/2:g} пт"))
    return edits


def compact_table_introductions(check, tree, index):
    for caption in xp(tree,"./w:body/w:p[w:pPr/w:pStyle[@w:val='CtrlAltT']]"):
        if next_table(caption) is None or element_on(one(caption,"./w:pPr/w:pageBreakBefore")):
            continue
        lead = neighbor(caption,-1)
        gaps = []
        while empty_p(lead) and not xp(lead,"./w:pPr/w:pageBreakBefore|.//w:bookmarkStart|.//w:bookmarkEnd"
                                          "|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference"
                                          "|.//w:highlight|.//w:shd|.//w:fldChar|.//w:ins|.//w:del|.//w:sdt"):
            gaps.append(lead)
            lead = neighbor(lead,-1)
        if (lead is None or lead.tag != w("p") or style(lead) in BODY_HEADS | {"Ctrl0","CtrlAltT","CtrlAltR"}
                or page_break(lead) or xp(lead,"./w:pPr/w:sectPr")
                or not re.search(r"\bтаблиц[еуыаеи]\s*(?:№\s*)?\d",plain(lead),re.I)):
            continue
        spacing = []
        for paragraph,edge in ((lead,"after"), (caption,"before")):
            direct = one(paragraph,"./w:pPr/w:spacing")
            inherited = inherit(index,style(paragraph),"./w:pPr/w:spacing")
            effective = (val(direct,edge) or val(inherited,edge) or "0")
            automatic = edge + "Autospacing"
            lines = edge + "Lines"
            if effective!="0" or any((val(direct,key) or val(inherited,key)) not in (None,"0","false","off")
                                      for key in (automatic,lines)):
                props = deepcopy(direct) if direct is not None else ET.Element(w("spacing"))
                for key in (edge,automatic,lines):
                    props.set(w(key),"0")
                spacing.append((paragraph,props))
        if gaps or spacing:
            def compact():
                for p in gaps:
                    p.getparent().remove(p)
                for p,props in spacing:
                    set_property(p,"spacing",props)
            check.issue("Интервал перед таблицей",flat(plain(caption))[:100],
                        "Пустая строка или интервал после ссылки на таблицу",
                        "Подпись сразу после поясняющего абзаца",compact)


def keep_table_row(row):
    props = row.find(w("trPr"))
    if props is None:
        props = ET.Element(w("trPr"))
        row.insert(row.index(row.find(w("tc"))) if row.find(w("tc")) is not None else len(row),props)
    replace_child(props,"cantSplit",property_node("cantSplit","1"),
                  ("trHeight","tblHeader","tblCellSpacing","jc","hidden","ins","del","trPrChange"))


def empty_data_cell(cell):
    p = one(cell, "./w:p")
    return (p is not None and len(cell.findall(w("p"))) == 1 and empty_p(p)
            and not xp(cell, "./w:tcPr/w:gridSpan|./w:tcPr/w:vMerge|./w:tcPr/w:hMerge"
                      "|.//w:tab|.//w:fldChar|.//w:bookmarkStart|.//w:bookmarkEnd|.//w:hyperlink"
                      "|.//w:sdt|.//w:commentReference|.//w:ins|.//w:del|.//w:highlight|.//w:shd"
                      "|.//*[local-name()='oMath' or local-name()='oMathPara']"))


def data_table_format(check, parts, reference):
    tree = parts[MAIN]
    current = styles(parts[STYLES])
    sample = styles(reference[STYLES])
    for key in (TABLE_HEADER, TABLE_BODY):
        if key not in current or signature(current[key]) != signature(sample[key]):
            return
    family = one(sample[TABLE_BODY], "./w:rPr/w:rFonts/@w:ascii")
    size = one(reference[STYLES], "./w:docDefaults/w:rPrDefault/w:rPr/w:sz/@w:val")
    sample_gray = one(reference[MAIN], "./w:body/w:tbl[3]/w:tr[1]/w:tc[1]/w:tcPr/w:shd", None)
    if not family or not size:
        return
    expected_shading = (ET.Element(w("shd"), {w("val"):"clear",w("color"):"auto",w("fill"):sample_gray.get(w("fill"))})
                        if sample_gray is not None else None)
    tables = xp(tree, "./w:body/w:tbl")
    has_covers = len(tables) >= 2 and "ЗАКАЗЧИК" in title(tables[1])
    for index, table in enumerate(tables, 1):
        if has_covers and index <= 2:
            continue
        rows = table.findall(w("tr"))
        preceding = neighbor(table, -1)
        while empty_p(preceding):
            preceding = neighbor(preceding, -1)
        caption = preceding is not None and style(preceding) == "CtrlAltT"
        has_roles = any(style(p) in (TABLE_HEADER, TABLE_BODY) for p in xp(table, "./w:tr/w:tc/w:p"))
        section = title(preceding) if preceding is not None else ""
        appendix_table = (preceding is not None and style(preceding) == "CtrlAltP"
                          and rows and len(rows[0].findall(w("tc"))) >= 2
                          and re.search(r"\b(?:наименование|содержание|примечание)\b",
                                        " ".join(plain(cell) for cell in rows[0].findall(w("tc"))), re.I))
        # Recognise data grids without relying on a table or paragraph style.
        grid_data = (len(rows) >= 2 and len(rows[0].findall(w("tc"))) >= 2
                     and any(element_on(one(r, "./w:trPr/w:tblHeader")) for r in rows)
                     and not xp(table, ".//w:drawing|.//w:pict|.//w:object"))
        if not (caption or has_roles or appendix_table or grid_data):
            continue
        if not rows or (len(rows) == 1 and xp(table, ".//w:oMath|.//w:pPr/w:pStyle[@w:val='CtrlAltF']")):
            continue
        fixed_headers = {"СПИСОК ИСПОЛНИТЕЛЕЙ":1,"ПЕРЕЧЕНЬ ГРАФИЧЕСКОЙ ЧАСТИ":2}.get(section)
        head_rows = set(range(min(fixed_headers,len(rows)))) if fixed_headers else first_header_rows(rows)
        for i, row in enumerate(rows):
            flag = one(row, "./w:trPr/w:tblHeader")
            if i not in head_rows and element_on(flag):
                check.issue("Повтор шапки таблицы", f"{section or f'Таблица {index}'}, строка {i+1}",
                            "Строка данных отмечена как шапка", "Повторяются только строки шапки",
                            lambda flag=flag: flag.getparent().remove(flag))
        location = f"Таблица {index} в документе"
        if preceding is not None and (caption or title(preceding) in ("СПИСОК ИСПОЛНИТЕЛЕЙ", *REGISTERS)):
            location += " — " + flat(plain(preceding))[:95]
        roles = []
        overrides = []
        shadings = []
        standard_data = caption or is_continuation_title(preceding) or is_continuation_title(rows[0])
        if standard_data:
            split_rows = [row for row in rows
                          if row.find(w("tc")) is not None and not element_on(one(row,"./w:trPr/w:cantSplit"))]
            if split_rows:
                def keep_rows():
                    for row in split_rows:
                        keep_table_row(row)
                check.issue("Разрыв строки таблицы", location, f"Разрешён у строк: {len(split_rows)}",
                            "Строки шапки и данных переносятся целиком", keep_rows)
            if head_rows and len(rows) - len(head_rows) == 1:
                linked = [p for i in sorted(head_rows) for p in xp(rows[i], "./w:tc/w:p")
                          if not element_on(one(p, "./w:pPr/w:keepNext"))]
                if linked:
                    def keep_short_table():
                        for p in linked:
                            set_property(p, "keepNext", property_node("keepNext", "1"))
                    check.issue("Связь шапки с данными", location, "Шапка может остаться отдельно",
                                "Шапка переносится вместе с единственной строкой данных", keep_short_table)
        for i, row in enumerate(rows):
            if i == 0 and len(row.findall(w("tc"))) == 1 and is_continuation_title(row):
                continue
            for cell in row.findall(w("tc")):
                if i in head_rows and expected_shading is not None:
                    props = cell.find(w("tcPr"))
                    shade = props.find(w("shd")) if props is not None else None
                    if props is not None and (shade is None or shade.get(w("fill")) != expected_shading.get(w("fill"))):
                        shadings.append((props, shade))
                for para in cell.findall(w("p")):
                    if not flat(plain(para)) and xp(para, ".//w:drawing|.//w:pict|.//w:object"):
                        continue
                    actual = style(para)
                    target = TABLE_HEADER if i in head_rows else TABLE_BODY
                    if not (caption or grid_data) and actual not in ("", "a", "CtrlAlt0", "CtrlAlt1", "CtrlAlt2", TABLE_HEADER, TABLE_BODY):
                        if flat(plain(para)):
                            check.issue("Стиль текста таблицы", location, name(current[actual]) if actual in current else actual,
                                        "Сверить назначение нестандартного абзаца")
                        continue
                    if actual != target:
                        roles.append((para,target))

                    overrides.extend(table_font_edits(para, family, size))
        if roles:
            def style_paragraphs():
                for p, target in roles:
                    set_property(p, "pStyle", property_node("pStyle", target))
            check.issue("Стили таблицы", location, f"Абзацев с другим стилем: {len(roles)}",
                        "Шапка и текст оформлены своими стилями из шаблона", style_paragraphs)
        if overrides:
            def use_style_font():
                for prop, node, _ in overrides:
                    prop.remove(node)
            kinds = ", ".join(sorted({kind for _,_,kind in overrides}))
            check.issue("Шрифт и кегль таблицы", location, f"Прямые настройки: {kinds}",
                        f"{family}, {int(size)/2:g} пт по табличным стилям", use_style_font)
        if shadings:
            def shade_header():
                for props, _ in shadings:
                    replace_child(props, "shd", expected_shading,
                                  ("noWrap","tcMar","textDirection","tcFitText","vAlign","hideMark","tcPrChange"))
            fills = sorted({shade.get(w("fill"),"по умолчанию") if shade is not None else "без заливки" for _,shade in shadings})
            check.issue("Заливка шапки таблицы", location, ", ".join(fills),
                        "#" + expected_shading.get(w("fill")) + " по шаблону", shade_header)



def template_executor_block(check, parts, ref):
    """The user explicitly authorizes replacing this standard company block."""
    current=performer_info(parts[MAIN])
    sample=performer_info(ref[MAIN])
    if not current or not sample:
        check.issue("Эталонные сведения об исполнителе",INFO,"Границы блока не распознаны",
                    "Нужны заголовки информации об исполнителе и справки")
        return
    old=current[1:]
    marked_breaks = [run for p in old for run in xp(p,
        ".//w:r[w:rPr/w:highlight and w:br[@w:type='page'] and not(w:t)]")]
    break_paragraphs = {run.getparent() for run in marked_breaks}
    if any(
        any(mark.getparent().getparent() not in marked_breaks and (
            mark.getparent().getparent().tag != w("pPr") or p not in break_paragraphs)
            for mark in xp(p, ".//w:rPr/w:highlight"))
        or xp(p, ".//w:shd|.//w:instrText|.//w:fldChar|.//w:fldSimple|.//w:drawing|.//w:pict"
                 "|.//w:sectPr|.//w:commentRangeStart|.//w:commentReference")
        for p in old
    ):
        check.issue("Эталонные сведения об исполнителе", INFO, "В блоке есть выделения, поля или дополнительные объекты",
                    "Перенести утверждённые сведения с сохранением пометок отдельно; автоматическая замена остановлена")
        return
    def clean(p):
        node=deepcopy(p)
        for item in xp(node,'.//w:bookmarkStart|.//w:bookmarkEnd|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference|.//w:lastRenderedPageBreak'):
            item.getparent().remove(item)
        for el in node.iter():
            for key in list(el.attrib):
                if key.startswith('{http://schemas.microsoft.com/') or key.startswith('{'+W+'}rsid'):
                    del el.attrib[key]
        return node
    expected=[clean(p) for p in sample[1:]]
    if marked_breaks:
        breaks = [node for p in expected for node in xp(p, ".//w:r[w:br[@w:type='page'] and not(w:t)]")]
        if len(marked_breaks) != 1 or len(breaks) != 1:
            check.issue("Эталонные сведения об исполнителе", INFO, "Выделенные разрывы расположены неоднозначно",
                        "Сохранить разрывы при переносе сведений из шаблона")
            return
        original_paragraph = marked_breaks[0].getparent()
        target_paragraph = breaks[0].getparent()
        mark = one(original_paragraph, "./w:pPr/w:rPr/w:highlight")
        if mark is not None:
            props = one(target_paragraph, "./w:pPr/w:rPr")
            props = deepcopy(props) if props is not None else ET.Element(w("rPr"))
            replace_child(props, "highlight", mark, ("u", "lang"))
            set_property(target_paragraph, "rPr", props)
        target_paragraph.replace(breaks[0], clean(marked_breaks[0]))

    if [signature(clean(p)) for p in old] == [signature(p) for p in expected]:
        check.note("Эталонные сведения об исполнителе",INFO,"Текст и оформление блока сверены",
                   "Совпадают с утверждённым шаблоном","соответствует")
        return
    def replace():
        parent=current[0].getparent()
        # Preserve existing navigation anchors, never import template bookmark IDs.
        anchors=[deepcopy(x) for p in old for x in xp(p,'.//w:bookmarkStart|.//w:bookmarkEnd')]
        position=parent.index(current[0])+1
        for p in old:
            parent.remove(p)
        for i,p in enumerate(expected):
            parent.insert(position+i,p)
        target=next((p for p in expected if plain(p).startswith('Настоящий проект')),expected[0])
        for x in anchors:
            target.append(x)
    check.issue("Эталонные сведения об исполнителе",INFO,
                "Сведения и структура исходника отличаются от утверждённого блока",
                "Заменён весь стандартный текст блока, включая сведения СРО и контакты, из шаблона; заголовок и ссылки сохранены",replace)


def text_style_fidelity(check, parts, ref):
    """Use template roles and remove conflicting direct font/paragraph overrides."""
    index = styles(ref[STYLES])
    body = one(parts[MAIN], "./w:body")
    definitions = {p for p, _ in formula_definitions(parts[MAIN])}
    service_examples = {title(p): p for p in xp(ref[MAIN], "./w:body/w:p") if style(p) == "Ctrl0"}
    normal_ids = {sid for sid, s in index.items() if name(s).lower() in ("normal", "обычный")}
    for p in body.findall(w("p")):
        text = title(p)
        sid = style(p)
        example = service_examples.get(text)
        if text == "ВВЕДЕНИЕ" and sid == "Ctrl1" and one(p, "./w:pPr/w:numPr/w:numId/@w:val") not in (None, "0"):
            example = None  # The introduction may itself be numbered chapter 1.
        if example is None and text.startswith(CERTIFICATE):
            example = next((v for k, v in service_examples.items() if k.startswith(CERTIFICATE)), None)
        if example is not None and sid not in ("13", "22") and sid != "Ctrl0":
            check.issue("Назначение служебного заголовка", flat(plain(p))[:100], sid or "Стиль не задан",
                        "Стиль ВВЕДЕНИЕ из шаблона", lambda: set_property(p,"pStyle",property_node("pStyle","Ctrl0")))
            sid = style(p)
        if sid in normal_ids | {""} and plain(p).strip():
            runs = [run for run in xp(p, "./w:r[w:t]") if flat(plain(run))]
            hidden = runs and all(
                one(run, "./w:rPr/w:color/@w:val", "").upper() == "FFFFFF"
                or element_on(one(run, "./w:rPr/w:vanish")) for run in runs
            )
            if hidden:
                check.note("Скрытый текст", flat(plain(p))[:110], "Текст скрыт белым шрифтом",
                           "Сохранён исходный текст. Проверьте его назначение при необходимости.", "не проверено")
            else:
                check.note("Особый фрагмент", paragraph_context(p), "Нет однозначных признаков назначения",
                           "Оставлен стиль «Обычный» без изменения содержимого.", "не проверено")
        role = profile.BY_STYLE.get(sid)
        if not role or not role.overrides:
            continue
        if not plain(p).strip():
            continue
        heading = sid in BODY_HEADS | {"Ctrl0"}
        changes = []
        # Header formatting is taken from its sample. Numeric chapter lists are kept.
        for key in (() if p in definitions else ("numPr", "ind", "jc", "outlineLvl") if example is not None else
                    ("ind", "jc", "outlineLvl") if heading else ("spacing", "ind", "jc") if sid == "CtrlAlt0" and one(p,"./w:pPr/w:numPr") is None else ()):
            actual = one(p, f"./w:pPr/w:{key}")
            expected = one(example, f"./w:pPr/w:{key}") if example is not None else None
            if actual is not None and (expected is None or signature(actual) != signature(expected)):
                changes.append((actual.getparent(), actual, expected))
        for props in xp(p, "./w:pPr/w:rPr|./w:r/w:rPr|./w:hyperlink/w:r/w:rPr"):
            if one(props,"./w:vertAlign") is not None or one(props,"./w:rStyle/@w:val") not in {None,"a0"}:
                continue  # preserve superscripts and semantic character styles
            font = one(props, "./w:rFonts/@w:ascii", "")
            if font.lower() in {"symbol", "wingdings", "webdings", "cambria math"} or xp(props, "./w:vanish|../w:sym|../w:instrText"):
                continue
            for key in role.overrides:
                actual = props.find(w(key))
                if actual is None:
                    continue
                expected = inherit(index, sid, f"./w:rPr/w:{key}")
                if expected is None:
                    expected = one(ref[STYLES], f"./w:docDefaults/w:rPrDefault/w:rPr/w:{key}")
                if expected is None or signature(actual) != signature(expected):
                    changes.append((props, actual, None))
        if changes:
            def fix():
                for parent, old, target in changes:
                    if target is None:
                        parent.remove(old)
                    else:
                        parent.replace(old, deepcopy(target))
            check.issue("Применение стиля текста", flat(plain(p))[:110],
                        f"Ручные переопределения: {len(changes)}", f"Свойства стиля {name(index[sid])} из шаблона", fix)


def figure_layout(check, tree, numbering, ref):
    body = one(tree,"./w:body")
    example = one(ref[MAIN], "./w:body/w:p[w:pPr/w:pStyle/@w:val='CtrlAltR']")
    spacing = one(example, "./w:pPr/w:spacing")
    marker = one(ref[NUMBERING], "./w:abstractNum/w:lvl[w:pStyle/@w:val='CtrlAltR']/w:rPr")
    nums = {val(n, "numId"): val(n.find(w("abstractNumId"))) for n in numbering.findall(w("num"))} if numbering is not None else {}
    levels = {(val(a,"abstractNumId"), val(l,"ilvl")): l
              for a in numbering.findall(w("abstractNum")) for l in a.findall(w("lvl"))} if nums else {}
    for p in list(body.findall(w("p"))):
        if style(p) != "CtrlAltR":
            continue
        props = one(p, "./w:pPr/w:numPr")
        if props is not None:
            level = levels.get((nums.get(val(props.find(w("numId")))), val(props.find(w("ilvl"))) or "0"))
            if level is not None and (val(level.find(w("lvlText"))) or "").startswith("Рисунок"):
                old = level.find(w("rPr"))
                if marker is not None and (old is None or signature(old) != signature(marker)):
                    def format_marker():
                        if old is not None:
                            level.remove(old)
                        level.append(deepcopy(marker))
                    check.issue("Номер рисунка", plain(p)[:80], "Собственный шрифт нумерации",
                                "Шрифт и начертание номера из шаблона", format_marker)
        if not plain(p).strip() and props is None:
            continue
        direct = one(p, "./w:pPr/w:spacing")
        overrides = xp(p, "./w:r/w:rPr/w:b[@w:val='0' or @w:val='false']|./w:pPr/w:rPr/w:b[@w:val='0']")
        if overrides or (spacing is not None and (direct is None or signature(direct) != signature(spacing))):
            def format_caption():
                for node in overrides:
                    node.getparent().remove(node)
                if spacing is not None:
                    set_property(p, "spacing", spacing)
            check.issue("Подпись рисунка", plain(p)[:80], "Отличается от образца",
                        "Полужирная подпись с интервалом по шаблону", format_caption)
        following = neighbor(p, 1)
        if (following is not None and following.tag == w("p") and plain(following).strip()
                and not xp(following, "./w:pPr/w:pageBreakBefore|./w:pPr/w:sectPr")
                and style(following) not in {"Ctrl0","Ctrl1","CtrlAltP"} and not page_break(p)):
            check.issue("Интервал после рисунка", plain(p)[:80], "Нет пустой строки",
                        "Пустой абзац по шаблону", lambda: p.addnext(new_para("CtrlAlt0")))
        drawings = xp(p,"./w:r[w:drawing or w:pict]")
        if drawings:
            safe = all(not xp(run,"./*[not(self::w:rPr or self::w:drawing or self::w:pict)]")
                       and not xp(run,".//w:bookmarkStart|.//w:bookmarkEnd|.//w:anchor|.//w:highlight|.//w:shd") for run in drawings)
            # Floating drawings require position/anchor review, not blind movement.
            safe = safe and not any(el.tag.endswith('}anchor') for run in drawings for el in run.iter())
            def split():
                image_p = new_para("CtrlAlt0")
                set_property(image_p,"jc",property_node("jc","center"))
                set_property(image_p,"ind",ET.Element(w("ind"),{w("left"):"0",w("right"):"0",w("firstLine"):"0"}))
                set_property(image_p,"spacing",ET.Element(w("spacing"),{w("before"):"0",w("after"):"0",w("line"):"240",w("lineRule"):"auto"}))
                set_property(image_p,"keepNext",property_node("keepNext","1"))
                for run in drawings:
                    image_p.append(run)
                p.addprevious(image_p)
                set_property(p,"keepNext",property_node("keepNext","0"))
            check.issue("Подпись под рисунком",flat(plain(p))[:110],"Изображение и подпись в одном абзаце",
                        "Отдельный центрированный рисунок, затем подпись РИСУНОК; номера и ссылки сохранены",split if safe else None)
        previous = neighbor(p,-1)
        while empty_p(previous):
            previous = neighbor(previous,-1)
        if previous is not None and xp(previous,".//w:drawing|.//w:pict") and not plain(previous).strip():
            expected = (("jc","center"),("keepNext","1"))
            if any(val(one(previous,f"./w:pPr/w:{key}")) != value for key,value in expected):
                def align():
                    for key,value in expected:
                        set_property(previous,key,property_node(key,value))
                check.issue("Размещение рисунка",flat(plain(p))[:110],"Выравнивание или связь с подписью отличается",
                            "Рисунок по центру, связан с подписью ниже",align)


def restore_cover_reserve(check, tree, sample, stage):
    if cover_revision_block(tree) is not None:
        return
    tables = xp(tree,"./w:body/w:tbl")[:2]
    if len(tables) != 2 or "ЗАКАЗЧИК" not in title(tables[1]):
        return
    table = tables[0]
    grid = one(table,"./w:tblGrid")
    rows = table.findall(w("tr"))
    volumes = [i for i,row in enumerate(rows) if re.fullmatch(r"ТОМ\s+[\d.]+",title(row))]
    reference = cover_revision_block(sample)
    eligible = (grid is not None and len(grid)==1 and len(volumes)==1 and reference is not None
                and all(len(row.findall(w("tc")))==1 for row in rows)
                and not xp(table,".//w:gridSpan|.//w:vMerge|.//w:hMerge"))
    if not eligible:
        check.issue("Макет обложки", "Блок изменений", "Структура отличается от шаблона",
                    "Перенести макет обложки с сохранением данных; автоматическая перестройка не определена")
        return
    i=volumes[0]+1
    if i>=len(rows) or not empty_cover_spacer(rows[i]) or not any("КЕМЕРОВО" in title(row) for row in rows[i+1:]):
        check.issue("Макет обложки", "После номера тома", "Не найден свободный блок перед городом и годом",
                    "Восстановить резерв таблицы изменений по шаблону")
        return
    def restore():
        template_grid=one(sample,"./w:body/w:tbl[1]/w:tblGrid")
        table.replace(grid,deepcopy(template_grid))
        total=str(sum(int(val(col,"w")) for col in template_grid))
        for row in rows:
            cell=row.find(w("tc"));props=cell.find(w("tcPr"))
            if props is None:
                props=ET.Element(w("tcPr"));cell.insert(0,props)
            replace_child(props,"tcW",ET.Element(w("tcW"),{w("w"):total,w("type"):"dxa"}),("gridSpan","tcBorders","shd","vAlign"))
            replace_child(props,"gridSpan",property_node("gridSpan","5"),("tcBorders","shd","vAlign"))
        spacer=rows[i]
        # Replace the oversized blank slot with the template spacer and reserved rows.
        sample_rows=one(sample,"./w:body/w:tbl[1]").findall(w("tr"))
        sample_spacer=sample_rows[sample_rows.index(reference[0])-1]
        new_spacer=deepcopy(sample_spacer)
        block=[deepcopy(row) for row in reference]
        old_height=one(spacer,"./w:trPr/w:trHeight")
        spacer_height=one(new_spacer,"./w:trPr/w:trHeight")
        reserved_height=sum(int(val(one(row,"./w:trPr/w:trHeight")) or 0) for row in block)
        if old_height is not None and spacer_height is not None:
            available=int(val(old_height))-reserved_height
            if available >= 340:
                spacer_height.set(w("val"),str(available))
        for node in [new_spacer]+block:
            for mark in xp(node,".//w:commentRangeStart|.//w:commentRangeEnd|.//w:commentReference|.//w:bookmarkStart|.//w:bookmarkEnd"):
                mark.getparent().remove(mark)
        format_revision_cells(block,reference,False)
        # Empty leading cells in the sample retain 14-pt editing marks. In a
        # reconstructed reserved block these would inflate every 283-twip row.
        for row in block:
            for p in xp(row,"./w:tc/w:p"):
                mark=one(p,"./w:pPr/w:rPr")
                if mark is None:
                    set_property(p,"rPr",ET.Element(w("rPr")))
                    mark=one(p,"./w:pPr/w:rPr")
                revision_font(mark)
                for run_props in xp(p,"./w:r/w:rPr"):
                    revision_font(run_props)
        pos=table.index(spacer);table.remove(spacer)
        for offset,node in enumerate([new_spacer]+block):
            table.insert(pos+offset,node)
    check.issue("Восстановление блока изменений","Обложка","Однографная таблица без резервного блока",
                "Сетка шаблона, сохранённый текст и шесть скрытых строк изменений",restore)


def normalized_content(part, tree, stage):
    volumes = set(volume_rows(tree)) if part == MAIN else set()
    bibliography = set(bibliography_rows(tree)) if part == MAIN else set()
    header = (set(revision_header_cells(cover_revision_block(tree))) if part == MAIN and stage is not None else set())
    pair = organization_pair(performer_info(tree)) if part == MAIN else None
    authorized_info = set(performer_info(tree)[1:]) if part == MAIN else set()
    footer_name = set(footer_name_paragraphs(tree)) if re.fullmatch(r"word/footer\d+\.xml", part) else set()
    for p, nodes in editable_paragraphs(tree):
        if p in authorized_info or p in footer_name:
            continue  # Standard company content is explicitly sourced from the template.
        if header and any(cell in header for cell in p.iterancestors(w("tc"))):
            continue
        txt = "".join(n.text or "" for n in nodes)
        if pair is not None:
            if p is pair[1]:
                continue
            if p is pair[0]:
                txt += " " + plain(pair[1])
        if not txt:
            continue
        if p in volumes:
            txt = "".join(VOLUME.fullmatch(txt).groups())
        if p in bibliography:
            txt = re.sub(r"^\s*\d+\.\s+", "", txt)
        if part == MAIN and flat(txt) in {"", "-"} and p.getparent().tag == w("tc"):
            continue
        if part == MAIN and (continuation := CONTINUATION_TITLE.fullmatch(flat(txt))):
            txt = continuation[1] + " " + continuation[2]
        yield replace_company(standard_space(txt))

def snapshot(parts, stage):
    items = {}
    for part, tree in parts.items():
        if part in {STYLES, NUMBERING}:
            continue
        text = list(normalized_content(part, tree, stage))
        page_breaks = len(xp(tree, ".//w:br[@w:type='page']"))
        items[part] = (text, protected(tree), page_breaks)
    return items


def verify(before, after):
    for part, (body, properties, old_breaks) in before.items():
        new_body, new_properties, breaks = after[part]
        if body != new_body or properties != new_properties or breaks < old_breaks:
            raise ValueError(f"Контроль целостности не пройден для {part}")


def package_stamp(z):
    return {i.filename: (i.CRC, i.file_size) for i in z.infolist() if i.filename not in {MAIN,STYLES,NUMBERING}
            and not re.fullmatch(r"word/(header\d+|footer\d+|comments|endnotes|footnotes|settings)\.xml", i.filename)}


def structural_roles(check, parts):
    """Use evidence in the document even if the style name is already familiar."""
    body = one(parts[MAIN], "./w:body")
    index = styles(parts[STYLES])
    for table in body.findall(w("tbl")):
        rows = table.findall(w("tr"))
        if len(rows) != 1:
            continue
        cells = rows[0].findall(w("tc"))
        if len(cells) != 2 or not xp(cells[0], ".//*[local-name()='oMath']"):
            continue
        number = cells[1].find(w("p"))
        if number is not None and style(number) != "CtrlAltF" and re.fullmatch(r"\(\d+(?:\.\d+)*\)", flat(plain(number))):
            def apply_formula(number=number):
                set_property(number, "pStyle", property_node("pStyle", "CtrlAltF"))
                num = ET.Element(w("numPr"))
                num.append(property_node("numId","0"))
                set_property(number,"numPr",num)
            check.issue("Номер формулы", plain(number), "Номер справа от уравнения",
                        "Стиль ФОРМУЛА, исходный номер сохранён", apply_formula)
    for p in body.findall(w("p")):
        sid = style(p)
        text = flat(plain(p))
        if not text or sid in {"13", "22", "31", "41", "CtrlAltP", "Ctrl0"}:
            continue
        if xp(p, ".//w:instrText[contains(.,'PAGEREF')]|.//w:fldSimple[contains(@w:instr,'PAGEREF')]"):
            continue
        target = None
        literal = False
        caption = profile.CAPTION.match(text)
        if caption and caption[1].lower() == "таблица" and next_table(p) is not None:
            target, literal = "CtrlAltT", True
        elif caption and caption[1].lower() == "рисунок":
            prev = neighbor(p, -1)
            while empty_p(prev):
                prev = neighbor(prev, -1)
            if prev is not None and xp(prev, ".//w:drawing|.//w:pict"):
                target, literal = "CtrlAltR", True
        elif sid not in {"CtrlAltT","CtrlAltR","CtrlAltF"}:
            level = one(p, "./w:pPr/w:outlineLvl/@w:val")
            if level is None and sid in {"1","2","3","4"}:
                level = str(int(sid)-1)
            if level in {"0","1","2","3"} and not xp(p, ".//w:fldChar|.//w:drawing|.//w:pict"):
                target = profile.LEVELS[int(level)]
                literal = bool(re.match(r"^\d+(?:\.\d+)*[.)]?\s+",text))
        if not target and sid in {"", "a", "CtrlAlt0", *BODY_HEADS}:
            inferred = contextual_role(p, text)
            if inferred in BODY_HEADS and sid in {"", "a", "CtrlAlt0", inferred}:
                target, literal = inferred, True
            elif inferred == "CtrlAlt0" and sid in {"", "a"}:
                target = inferred
        if not target or (target == sid and (not literal or one(p,"./w:pPr/w:numPr/w:numId/@w:val") == "0")):
            continue
        def apply(p=p, target=target, literal=literal):
            set_property(p,"pStyle",property_node("pStyle",target))
            if literal:
                num = ET.Element(w("numPr"))
                num.append(property_node("numId","0"))
                set_property(p,"numPr",num)
        check.issue("Роль по структуре", text[:100], "Оформление отличается от назначения абзаца",
                    name(index[target]), apply)


def table_caption_styles(check, parts):
    numbering = parts.get(NUMBERING)
    if numbering is None:
        return
    nums = {val(n,"numId"):one(n,"./w:abstractNumId/@w:val") for n in numbering.findall(w("num"))}
    levels = {(val(a,"abstractNumId"),val(lvl,"ilvl")):one(lvl,"./w:lvlText/@w:val","")
              for a in numbering.findall(w("abstractNum")) for lvl in a.findall(w("lvl"))}
    for paragraph in xp(parts[MAIN],"./w:body/w:p[w:pPr/w:numPr]"):
        if style(paragraph) == "CtrlAltT" or not plain(paragraph).strip() or next_table(paragraph) is None:
            continue
        num = one(paragraph,"./w:pPr/w:numPr/w:numId/@w:val")
        level = one(paragraph,"./w:pPr/w:numPr/w:ilvl/@w:val","0")
        pattern = levels.get((nums.get(num),level),"")
        if not re.match(r"^Таблица\s+%\d",pattern,re.I):
            continue
        check.issue("Стиль подписи таблицы",flat(plain(paragraph))[:110],"Обычный абзац с нумерацией таблицы",
                    "Стиль «ТАБЛИЦА», существующий номер сохранён",
                    lambda paragraph=paragraph: set_property(paragraph,"pStyle",property_node("pStyle","CtrlAltT")))


def narrative_enumerations(check, body, bullet_num_id):
    """Recognize unmarked prose lists introduced by an explicit list lead."""
    lead = re.compile(r"\b(?:одно из .{1,35} решений|проверяет|перечислены ниже|включает следующие)\s*:$", re.I)
    def leading_tabs(paragraph):
        tabs = []
        for element in xp(paragraph, "./w:r/*[not(self::w:rPr)]"):
            if element.tag == w("lastRenderedPageBreak"):
                continue
            if element.tag == w("tab"):
                tabs.append(element)
            elif element.tag != w("t") or (element.text or "").strip():
                break
        return tabs

    def enclosing_level(paragraphs, index):
        # A numbered parent can be followed by the introductory sentence,
        # or by an earlier fragment of the same introduced list.
        intro = flat(plain(paragraphs[index]))
        for prior in reversed(paragraphs[max(0,index-8):index]):
            if prior.tag != w("p") or style(prior) in BODY_HEADS | {"Ctrl0"}:
                break
            value = flat(plain(prior))
            if re.match(r"^\d+[.)]\s+\S", value):
                return 1
            if style(prior) in {"CtrlAlt1", "CtrlAlt2"} and value.endswith(":"):
                return min(8, int(one(prior, "./w:pPr/w:numPr/w:ilvl/@w:val", "0")) + 1)
            if value != intro and not leading_tabs(prior):
                break
        return 0

    paragraphs = list(body)
    for index, paragraph in enumerate(paragraphs):
        if paragraph.tag != w("p") or not lead.search(flat(plain(paragraph))):
            continue
        items = []
        for candidate in paragraphs[index+1:]:
            if candidate.tag != w("p") or style(candidate) not in {"", "a", "CtrlAlt0"}:
                break
            if xp(candidate, "./w:pPr/w:numPr|./w:pPr/w:outlineLvl|./w:pPr/w:sectPr|.//w:br|.//w:drawing|.//w:object"):
                break
            value = flat(plain(candidate))
            if not re.match(r"^[а-яё][\s\S]+[;.]$", value):
                break
            items.append(candidate)
            if value.endswith("."):
                break
        if not 2 <= len(items) <= 12 or not flat(plain(items[-1])).endswith("."):
            continue
        parent_level = enclosing_level(paragraphs, index) if all(leading_tabs(p) for p in items) else 0
        baseline = min(len(leading_tabs(p)) for p in items)
        def apply_list():
            for candidate in items:
                tabs = leading_tabs(candidate)
                level = min(8, parent_level + len(tabs) - baseline)
                set_property(candidate, "pStyle", property_node("pStyle", "CtrlAlt1"))
                if level:
                    numbering = ET.Element(w("numPr"))
                    numbering.append(property_node("ilvl", str(level)))
                    numbering.append(property_node("numId", bullet_num_id))
                    set_property(candidate, "numPr", numbering)
                for tab in tabs:
                    tab.getparent().remove(tab)
                indent = one(candidate, "./w:pPr/w:ind")
                if indent is not None:
                    indent.getparent().remove(indent)
        check.issue("Перечисление после вводной строки", flat(plain(paragraph))[:110],
                    f"Сплошной текст, пунктов: {len(items)}", "Маркированный список шаблона", apply_list)


def narrative_styles(check, parts):
    body = one(parts[MAIN], "./w:body")
    catalog = styles(parts[STYLES])
    bullet_style = catalog.get("CtrlAlt1")
    if bullet_style is not None:
        bullet_num_id = one(bullet_style, "./w:pPr/w:numPr/w:numId/@w:val")
        if bullet_num_id:
            narrative_enumerations(check, body, bullet_num_id)
    normal = {sid for sid, definition in catalog.items() if name(definition).casefold() in {"normal", "обычный"}}
    in_content = False
    for paragraph in body.findall(w("p")):
        sid = style(paragraph)
        if sid in BODY_HEADS or (sid == "Ctrl0" and title(paragraph).startswith(CERTIFICATE)):
            in_content = True
        text = flat(plain(paragraph))
        if not in_content or not text:
            continue
        if sid == "CtrlAlt0" and xp(paragraph, "./w:pPr/w:numPr/w:numId[not(@w:val='0')]"):
            # Preserve the original list, including local restarts and nested levels.
            role = inferred_paragraph_role(paragraph, catalog, parts.get(NUMBERING))
            if role in {"CtrlAlt1","CtrlAlt2"}:
                check.issue("Роль списка", text[:100], "Пункт списка оформлен основным текстом",
                            name(catalog[role]), lambda p=paragraph, role=role:
                            set_property(p, "pStyle", property_node("pStyle", role)))
            continue
        if sid not in normal | {""}:
            continue
        if xp(paragraph, "./w:pPr/w:outlineLvl|./w:pPr/w:sectPr|.//w:drawing|.//w:pict|.//w:object"):
            continue
        if text.startswith("•") and len(text) > 2 and not xp(paragraph, "./w:pPr/w:numPr"):
            def apply_literal_bullet(paragraph=paragraph):
                set_property(paragraph, "pStyle", property_node("pStyle", "CtrlAlt1"))
                numbering = ET.Element(w("numPr"))
                numbering.append(property_node("numId", "0"))
                set_property(paragraph, "numPr", numbering)
            check.issue("Маркированный список", text[:110], "Маркер введён вручную",
                        "Стиль маркированного списка, исходный маркер сохранён", apply_literal_bullet)
            continue
        if any(node.tag.endswith(("}oMath", "}oMathPara")) for node in paragraph.iter()):
            continue
        if xp(paragraph, ".//w:fldChar|.//w:fldSimple|.//w:instrText") and not inline_refs_only(paragraph):
            continue
        if xp(paragraph, "./w:pPr/w:numPr"):
            target = inferred_paragraph_role(paragraph, catalog, parts.get(NUMBERING))
            if target not in {"CtrlAlt1", "CtrlAlt2"}:
                continue
        else:
            words = re.findall(r"[А-Яа-яЁё]{2,}", text)
            sentence = (len(words) >= 5 and text[0].isupper() and text[-1] in ".;:"
                        and not text.isupper()
                        and not re.match(r"^(?:таблица|рисунок|рис\.|продолжение таблицы|где)\s", text, re.I))
            bullet = re.fullmatch(r"[-–—]\s+[А-Яа-яЁё][\s\S]{20,}[.;]", text)
            if not (sentence or bullet):
                # Short prose need not be a full sentence. Leave labels, hidden
                # text and isolated numbers alone rather than inventing a heading.
                if (len(words) < 2 or text.isupper() or xp(paragraph, ".//w:tab|.//w:b[not(@w:val='0')]")
                        or re.match(r"^(?:таблица|рисунок|рис\.|продолжение таблицы|где)\s", text, re.I)
                        or xp(paragraph, ".//w:vanish|.//w:color[@w:val='FFFFFF']|./w:pPr/w:jc[@w:val='center' or @w:val='right']")):
                    continue
            target = "CtrlAlt0"
        check.issue("Роль абзаца", text[:110], "Абзац в основной части",
                    f"Стиль «{name(catalog[target])}»; текст и выделения сохранены",
                    lambda paragraph=paragraph, target=target: set_property(paragraph, "pStyle",
                                                                             property_node("pStyle", target)))


def formula_definitions(tree):
    for table in xp(tree, "./w:body/w:tbl"):
        if not xp(table, ".//w:pPr/w:pStyle[@w:val='CtrlAltF']"):
            continue
        p = table.getnext()
        if p is None or p.tag != w("p") or not re.match(r"^где(?:\s|$)", plain(p).strip(), re.I):
            # In Word the tab is a separate node and is omitted by plain().
            if p is None or p.tag != w("p") or not xp(p, "./w:r/w:t[normalize-space(.)='где']"):
                continue
        yield p, True
        p = p.getnext()
        while p is not None and p.tag == w("p") and re.match(
            r"^\s*[A-Za-zА-Яа-яЁёα-ωΑ-Ω][^–—−]{0,20}\s+[–—−-]\s+\S", plain(p)
        ):
            yield p, False
            if plain(p).rstrip().endswith("."):
                break
            p = p.getnext()


def formula_definition_layout(check, parts, ref):
    samples = list(formula_definitions(ref[MAIN]))
    if len(samples) < 2:
        return
    for p, first in formula_definitions(parts[MAIN]):
        example = samples[0 if first else 1][0]
        indent = one(example, "./w:pPr/w:ind")
        if first:
            indent = ET.Element(w("ind"), {w("left"):"0", w("firstLine"):"0"})
        props = {"pStyle": property_node("pStyle", "CtrlAlt0"), "ind": indent,
                 "spacing": one(example,"./w:pPr/w:spacing"), "jc": one(example,"./w:pPr/w:jc")}
        if first:
            tabs = ET.Element(w("tabs"))
            ET.SubElement(tabs, w("tab"), {w("val"):"left", w("pos"):val(one(samples[1][0],"./w:pPr/w:ind"),"firstLine")})
            props["tabs"] = tabs
        updates = {key: value for key,value in props.items() if not same_xml(one(p,f"./w:pPr/w:{key}"),value)}
        anchor = one(p, "./w:r/w:t[normalize-space(.)='где']")
        needs_tab = first and not xp(p, "./w:r/w:tab")
        if needs_tab and anchor is None:
            check.issue("Пояснения к формуле", flat(plain(p))[:80], "После «где» нет табуляции",
                        "Поставить «где» у левого края и выровнять обозначения")
            continue
        if not updates and not needs_tab:
            continue
        def fix():
            for key, value in updates.items():
                set_property(p, key, value)
            if needs_tab:
                anchor.addnext(ET.Element(w("tab")))
        check.issue("Пояснения к формуле", flat(plain(p))[:80],
                    "Отступы и табуляция отличаются от образца",
                    "«где» у левого поля, обозначения по одной вертикали", fix)


def formula_layout(check, parts, ref):
    def pair(table):
        rows = table.findall(w("tr"))
        cells = rows[0].findall(w("tc")) if len(rows)==1 else []
        if len(cells)!=2 or any(len(cell.findall(w("p")))!=1 for cell in cells):
            return None
        paragraphs = [cell.find(w("p")) for cell in cells]
        return (cells, paragraphs) if style(paragraphs[1])=="CtrlAltF" else None

    example = next((found for table in xp(ref[MAIN],"./w:body/w:tbl") if (found:=pair(table))), None)
    if example is None:
        return
    _, sample_paragraphs = example

    def numbering_level(paragraph, document_parts):
        numbering = document_parts.get(NUMBERING)
        if numbering is None:
            return None
        index = styles(document_parts[STYLES])
        local = one(paragraph,"./w:pPr/w:numPr")
        if local is None:
            local = inherit(index,style(paragraph),"./w:pPr/w:numPr")
        if local is None:
            return None
        number_id = one(local,"./w:numId/@w:val")
        level_id = one(local,"./w:ilvl/@w:val")
        num = next((node for node in numbering.findall(w("num")) if val(node,"numId")==number_id),None)
        if num is None:
            return None
        override = next((one(o,"./w:lvl") for o in num.findall(w("lvlOverride"))
                         if val(o,"ilvl")==level_id and one(o,"./w:lvl") is not None),None)
        if override is not None:
            return override
        abstract_id = one(num,"./w:abstractNumId/@w:val")
        for abstract in numbering.findall(w("abstractNum")):
            if val(abstract,"abstractNumId")==abstract_id:
                return next((level for level in abstract.findall(w("lvl")) if val(level,"ilvl")==level_id),None)
        return None

    template_level = numbering_level(sample_paragraphs[1],ref)
    template_number_font = one(template_level,"./w:rPr") if template_level is not None else None
    for table in xp(parts[MAIN],"./w:body/w:tbl"):
        found = pair(table)
        if found is None:
            continue
        cells, paragraphs = found
        formula, number = paragraphs
        if not any(node.tag.endswith(("}oMath","}oMathPara")) for node in formula.iter()):
            continue
        changes = []
        for key in ("spacing","jc"):
            expected = one(sample_paragraphs[0],f"./w:pPr/w:{key}")
            actual = one(formula,f"./w:pPr/w:{key}")
            if expected is not None and (actual is None or signature(actual)!=signature(expected)):
                changes.append((key,expected))
        indent = one(formula,"./w:pPr/w:ind")
        alignments = [cell for cell in cells if val(one(cell,"./w:tcPr/w:vAlign"))!="center"]
        # The number uses the template paragraph style. Keep its explicit
        # numbering definition and anchors from the source.
        overrides = [child for p in (number,) for prop in xp(p,"./w:pPr/w:rPr|./w:r/w:rPr")
                     for child in list(prop) if child.tag in {w(k) for k in ("rFonts","sz","szCs","b","bCs","i","iCs")}]
        number_align = one(number,"./w:pPr/w:jc")
        level = numbering_level(number,parts)
        number_font = one(level,"./w:rPr") if level is not None else None
        repair_number_font = (level is not None and template_number_font is not None
                              and re.fullmatch(r"\(%\d+(?:\.%\d+)+\)",one(level,"./w:lvlText/@w:val",""))
                              and (number_font is None or signature(number_font)!=signature(template_number_font)))
        if not (changes or indent is not None or alignments or overrides or number_align is not None or repair_number_font):
            continue

        def repair():
            for key,expected in changes:
                set_property(formula,key,expected)
            if repair_number_font:
                replace_child(level,"rPr",template_number_font)
            for node in [indent, number_align, *overrides]:
                if node is not None:
                    node.getparent().remove(node)
            for cell in alignments:
                props = cell.find(w("tcPr"))
                if props is None:
                    props = ET.Element(w("tcPr"))
                    cell.insert(0,props)
                replace_child(props,"vAlign",property_node("vAlign","center"),("hideMark","tcPrChange"))
        check.issue("Вёрстка формулы","Уравнение в таблице с номером","Оформление отличается от образца",
                    "Уравнение по центру, номер справа стилем «ФОРМУЛА»; математическое содержимое и нумерация сохранены",repair)


def cover_title_space(check, tree):
    """Reserve one extra line for Word wrapping in an expanding title row."""
    tables = xp(tree, "./w:body/w:tbl")[:2]
    if len(tables) != 2 or "ЗАКАЗЧИК" not in title(tables[1]) or not cover_revision_block(tree):
        return
    rows = tables[0].findall(w("tr"))
    leading = []
    for row in rows:
        height = one(row, "./w:trPr/w:trHeight")
        if height is None or not (val(height) or "").isdigit():
            return
        if not empty_cover_spacer(row):
            if not plain(row).strip() or val(height, "hRule") == "exact" or int(val(height)) <= 2268:
                return
            # Estimate long lines at the template width and 16 pt. A tall
            # enough title cell already absorbs wrapping without moving the date.
            estimated_lines = (len(flat(plain(row))) + 49) // 50
            if estimated_lines * 420 <= int(val(height)):
                return
            break
        if val(height, "hRule") != "exact" or xp(row, ".//w:fldChar|.//w:fldSimple"):
            return
        leading.append(height)
    if len(leading) < 4:
        return
    # Absolute budget, not an incremental reduction on every pass.
    limit = 9 * 397 - 500
    excess = sum(int(val(h)) for h in leading) - limit
    if not 0 < excess <= 500:
        return
    step, rest = divmod(excess, len(leading))
    if min(int(val(h)) for h in leading) <= step + 200:
        return

    def reserve():
        for i, h in enumerate(leading):
            h.set(w("val"), str(int(val(h)) - step - int(i < rest)))

    check.issue("Резерв обложки", "Перед длинным названием объекта", "Возможен перенос города и года",
                "Освободить место за счёт пустых строк, не изменяя текст", reserve)


def run_checks(parts, ref, table_style, repair, stage, describe=True):
    check = Check(repair)
    exact = catalog(check, parts, ref, table_style)
    template_executor_block(check, parts, ref)
    structural_roles(check, parts)
    table_caption_styles(check, parts)
    continuation_roles(check, parts[MAIN])
    narrative_styles(check, parts)
    formula_layout(check, parts, ref)
    formula_definition_layout(check, parts, ref)
    text_style_fidelity(check, parts, ref)
    figure_layout(check, parts[MAIN], parts.get(NUMBERING), ref)
    layout(check, parts[MAIN], styles(parts[STYLES]), styles(ref[STYLES]), ref[MAIN])
    info_layout(check, parts, ref)
    footer_layout(check, parts, ref)
    certificate_signature(check, parts, ref)
    covers(check, parts[MAIN], ref[MAIN])
    title_spacers(check, parts[MAIN], ref[MAIN])
    restore_cover_reserve(check, parts[MAIN], ref[MAIN], stage)
    cover_expertise(check, parts[MAIN], ref[MAIN], stage)
    canonical_hidden_reserve(check, parts[MAIN], ref[MAIN])
    cover_title_space(check, parts[MAIN])
    data_table_format(check, parts, ref)
    compact_table_introductions(check, parts[MAIN], styles(parts[STYLES]))
    bibliography(check, parts[MAIN], parts, ref)
    nonbreaking_units(check, parts[MAIN])
    for label, tree in parts.items():
        if label not in {STYLES, NUMBERING, "word/settings.xml", "word/comments.xml"}:
            company(check, label, tree)
    role_map = mapping(styles(parts[STYLES]), styles(ref[STYLES]), None)
    table_bookmarks(check, parts[MAIN], role_map)
    if describe:
        verify_links(check, parts[MAIN], role_map)
        advisory(check, parts, ref)
    return check.findings, exact


def write_package(source_zip, output, modified):
    with ZipFile(output, "w", allowZip64=True) as result:
        for entry in source_zip.infolist():
            if entry.filename in modified:
                result.writestr(deepcopy(entry), modified[entry.filename])
            else:
                with source_zip.open(entry) as src, result.open(deepcopy(entry), "w", force_zip64=entry.file_size > 2**31) as dst:
                    shutil.copyfileobj(src, dst, 1024*1024)
        for name in modified.keys() - set(source_zip.namelist()):
            result.writestr(name, modified[name])


def expose_cover_pages(document):
    body = one(document, "./w:body")
    cover = one(body, "./*[1][self::w:sdt]")
    if cover is None or xp(cover, "./w:sdtPr/w:lock|./w:sdtPr/w:dataBinding"):
        return
    if one(cover, "./w:sdtPr/w:docPartObj/w:docPartGallery/@w:val") != "Cover Pages":
        return
    content = one(cover, "./w:sdtContent")
    if content is None or len(content) < 2:
        return
    tables = [block for block in content if block.tag == w("tbl")]
    if len(tables) < 2 or "ЗАКАЗЧИК" not in title(tables[1]):
        return
    position = body.index(cover)
    for offset, block in enumerate(list(content)):
        body.insert(position + offset, block)
    body.remove(cover)


def fit_page_number_frames(archive, parts, findings):
    relations = "word/_rels/document.xml.rels"
    if relations not in archive.namelist():
        return
    targets = {item.get("Id"): item.get("Target") for item in read(archive, relations)
               if item.get("Type", "").endswith("/footer")}
    relationship_id = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    active = {}
    margins = {}
    for section in xp(parts[MAIN], ".//w:sectPr"):
        for ref in section.findall(w("footerReference")):
            target = targets.get(ref.get(relationship_id), "")
            active[val(ref, "type")] = target.lstrip("/") if target.startswith("/") else "word/" + target
        right = one(section, "./w:pgMar/@w:right")
        if right is None or not right.isdecimal():
            continue
        for part in set(active.values()):
            margins[part] = min(margins.get(part, int(right)), int(right))

    for part, margin in margins.items():
        footer = parts.get(part)
        if footer is None:
            continue
        for anchor in footer.xpath(".//*[local-name()='anchor']"):
            fields = xp(anchor, ".//w:instrText/text()|.//w:fldSimple/@w:instr")
            if not any(re.match(r"^\s*PAGE(?:\s|$)", field) for field in fields):
                continue
            offset = next(iter(anchor.xpath("./*[local-name()='positionH' and @relativeFrom='rightMargin']"
                                            "/*[local-name()='posOffset']")), None)
            extent = next(iter(anchor.xpath("./*[local-name()='extent']/@cx")), "")
            if offset is None or not extent.isdecimal() or not (offset.text or "").lstrip("-").isdecimal():
                continue
            # Reserve 12 pt beyond the center for the width of the page number.
            rightmost = (margin - 240) * 635 - int(extent) // 2
            if int(offset.text) > rightmost:
                offset.text = str(rightmost)
                findings.append(Finding("Номер страницы в колонтитуле", part, "Поле номера выходит за правый край",
                                        "Поле сдвинуто внутрь страницы с учётом полей секций", "исправлено"))


def checks(source, out, mode, stage):
    if sha256(TEMPLATE.read_bytes()).hexdigest() != TEMPLATE_HASH:
        raise ValueError("Шаблон не совпадает с версией профиля КДФП")
    result = out / (source.stem + " — оформление КДФП.docx")
    with ZipFile(source) as src, ZipFile(TEMPLATE) as tmpl:
        entries = [e.filename for e in src.infolist()]
        if len(entries) != len(set(entries)) or any("vbaProject" in n for n in entries):
            raise ValueError("Файл содержит макросы или неоднозначную структуру Word")
        parts, ref = load_parts(src), load_parts(tmpl)
        for key in (MAIN, STYLES):
            if key not in parts:
                raise ValueError(f"В DOCX отсутствует обязательная часть {key}")
        ref_bytes = tmpl.read(STYLES)
        performer = next(p for p in xp(ref[MAIN], "./w:body/w:p") if title(p) == "СПИСОК ИСПОЛНИТЕЛЕЙ")
        table_style = one(next_table(performer), "./w:tblPr/w:tblStyle/@w:val")
        initial_xml = {n: signature(t) for n,t in parts.items()}
        from legacy_layout import migrate
        assets, migration = migrate(parts, ref, src, tmpl, table_style)
        expose_cover_pages(parts[MAIN])
        before = snapshot(parts, stage)
        findings, _ = run_checks(parts, ref, table_style, True, stage)
        findings[:0] = migration
        fit_page_number_frames(src, parts, findings)
        if mode == "check":
            for item in findings:
                if item.status == "исправлено":
                    item.status = "можно исправить"
            return findings, None
        if signature(parts[STYLES]) != signature(ref[STYLES]):
            catalog_finding = next(f for f in findings if f.rule == "Каталог стилей")
            raise ValueError(f"Оформление остановлено на проверке стилей. {catalog_finding.before}")
        modified = {n: serialize(t) for n,t in parts.items() if initial_xml.get(n) != signature(t)}
        modified.update(assets)
        if src.read(STYLES) != ref_bytes:
            modified[STYLES] = ref_bytes
        with tempfile.TemporaryDirectory(dir=out) as folder:
            temp = Path(folder) / "checked.docx"
            if modified:
                write_package(src, temp, modified)
            else:
                shutil.copyfile(source, temp)
            with ZipFile(temp) as saved:
                after = load_parts(saved)
                if saved.read(STYLES) != ref_bytes:
                    raise ValueError("Каталог стилей сохранённого DOCX не совпадает с шаблоном")
                alternate = "word/stylesWithEffects.xml"
                if alternate in saved.namelist():
                    expected_alternate = tmpl.read(alternate) if alternate in tmpl.namelist() else ref_bytes
                    if saved.read(alternate) != expected_alternate:
                        raise ValueError("Дополнительный каталог стилей Word не совпадает с шаблоном")
                known_styles = set(styles(ref[STYLES]))
                active_refs = {val(el) for name,part in after.items() if name != STYLES for el in xp(part, REFS)}
                unexpected = sorted(map(str, active_refs - known_styles))
                if unexpected:
                    raise ValueError("В документе остались ссылки на стили вне шаблона: " + ", ".join(unexpected))
                verify(before, snapshot(after, stage))
                original, actual = package_stamp(src), package_stamp(saved)
                if (any(saved.read(n) != data for n, data in assets.items())
                        or {n: v for n, v in original.items() if n not in assets}
                        != {n: v for n, v in actual.items() if n not in assets}):
                    raise ValueError("Контроль целостности вложений не пройден")
                remaining, _ = run_checks(after, ref, table_style, False, stage, describe=False)
                repeat = [(f.rule, f.where) for f in remaining if f.status == "можно исправить"]
                if repeat:
                    raise ValueError(f"Повторная проверка нашла неисправленные параметры: {repeat[:4]}")
            temp.replace(result)
        findings.append(Finding("Каталог стилей после сохранения", "Сохранённая копия", "Побайтовая сверка с шаблоном",
                                f"Совпали все {len(known_styles)} определений. В тексте нет ссылок на стили вне шаблона.",
                                "соответствует"))
        findings.append(Finding("Целостность", "Сохранённая копия", "Сверка с исходным DOCX",
                                "Выделения, закладки, поля, изображения и существующие разрывы сохранены.", "соответствует"))
        return findings, result


def escape(s):
    return str(s).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")


def report(out, source, mode, stage, findings, result):
    counts = dict(Counter(f.status for f in findings))
    data = {"файл": source.name, "версия обработчика": VERSION, "режим": mode, "этап": EXPERTISE_STAGES.get(stage, "Не указан"), "шаблон": TEMPLATE.name, "шаблон_sha256": TEMPLATE_HASH,
            "итог": counts, "результат": result.name if result else None,
            "полное_соответствие_подтверждено": False,
            "статус_приёмки": "Нужна проверка оставшихся замечаний и рендера" if result else "Результат не создан",
            "строки": [asdict(f) for f in findings]}
    (out / "Отчёт.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Проверка оформления ПД КДФП", "", f"Файл — {escape(source.name)}.",
             f"Этап — {data['этап']}.", f"Режим — {'исправление' if mode=='fix' else 'проверка'}.",
             f"Шаблон — {TEMPLATE.name}. SHA-256 — {TEMPLATE_HASH}.", "",
             "Итог — " + ", ".join(f"{key} {count}" for key,count in counts.items()) + ".", "",
             "Полное соответствие не подтверждено автоматическим прогоном. Требуется приёмка по рендеру и оставшимся замечаниям.", "",
             "| Статус | Правило | Место | Было | Стало или ожидается |",
             "|---|---|---|---|---|"]
    for f in findings:
        lines.append("| " + " | ".join(map(escape, (f.status, f.rule, f.where, f.before, f.expected))) + " |")
    (out / "Отчёт.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in data.items() if key != "строки"}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"kdfp-pd {VERSION}")
    parser.add_argument("mode", choices=("check", "fix"))
    parser.add_argument("input", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="Новая папка для результатов")
    parser.add_argument("--stage", choices=tuple(EXPERTISE_STAGES), help="Этап выпуска относительно экспертизы")
    args = parser.parse_args()
    source = args.input.resolve(strict=True)
    if source.suffix.lower() != ".docx" or not source.is_file():
        parser.error("Нужен файл .docx")
    args.out.mkdir(parents=True, exist_ok=False)
    if args.mode == "fix":
        report(args.out, source, args.mode, args.stage,
               [Finding("Выдача документа", "Документ", "Прямой выпуск без LibreOffice отключён",
                        "Запустить release_pd.py prepare, проверить все страницы, затем release", "ошибка")], None)
        return 2
    try:
        findings, result = checks(source, args.out, args.mode, args.stage)
    except Exception as e:
        report(args.out, source, args.mode, args.stage, [Finding("Выполнение", "Документ", str(e),
                                                    "Проверка не окончена", "ошибка")], None)
        return 2
    report(args.out, source, args.mode, args.stage, findings, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
