"""Assemble commercial offers in a copy of a KAC Word document."""

import offer_cache
import argparse
import csv
import io
import json
import math
import os
from concurrent.futures import ProcessPoolExecutor
import re
import shutil
import subprocess
import sys
from collections import Counter
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

import pypdfium2 as pdfium
from lxml import etree as xml
from PIL import Image, ImageChops, ImageFilter, ImageOps
from kac_names import INFO_LETTER, OFFER_NAME, PRICE_LIST, SECTION_NAME


NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "wp14": "http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}
DOCUMENT = "word/document.xml"
RELATIONSHIPS = "word/_rels/document.xml.rels"
CONTENT_TYPES = "[Content_Types].xml"
STYLES = "word/styles.xml"
DIVIDER = re.compile(rf"^{PRICE_LIST}(\d+)\b", re.I)
SUMMARY_SECTION_TITLE = "Конъюнктурный анализ цен на материалы и оборудования."


def qname(prefix, name):
    return f"{{{NS[prefix]}}}{name}"


def section_offers(folder):
    offers = {}
    for path in folder.iterdir():
        if not path.is_file() or path.suffix.lower() != ".pdf" or INFO_LETTER.match(path.name):
            continue
        offer = OFFER_NAME.match(path.stem)
        if not offer:
            raise ValueError(f"Не найден номер КП в имени «{path.name}».")
        number = tuple(map(int, offer[1].split(".")))
        if number in offers:
            raise ValueError(f"Одинаковые номера КП: «{offers[number].name}» и «{path.name}».")
        offers[number] = path
    return [offers[number] for number in sorted(offers)]


def find_sections(folder):
    single = SECTION_NAME.fullmatch(folder.name) is not None
    candidates = [folder] if single else sorted(folder.iterdir())
    sections = {}
    empty = []
    for path in candidates:
        if not path.is_dir() or not (match := SECTION_NAME.fullmatch(path.name)):
            continue
        number, title = int(match[1]), match[2]
        if number in sections or number in empty:
            raise ValueError(f"Две папки с номером раздела {number}.")
        offers = section_offers(path)
        if offers:
            sections[number] = (title, offers)
        else:
            empty.append(number)
    if not sections:
        raise ValueError(f"В «{folder}» нет разделов с PDF.")
    return single, dict(sorted(sections.items())), sorted(empty)


def paragraph_text(paragraph):
    return "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()


def find_dividers(document):
    body = document.find("w:body", NS)
    dividers = {}
    for paragraph in body.findall("w:p", NS):
        divider = DIVIDER.match(paragraph_text(paragraph))
        if divider and paragraph.find("w:pPr/w:sectPr", NS) is not None:
            section = int(divider[1])
            if section in dividers:
                raise ValueError(f"В Word два заголовка прайс-листов №{section}. Проверьте номера заголовков и оставьте один для каждой папки.")
            dividers[section] = paragraph
    return dividers


def block_runs(block):
    if block is None or block.tag != qname("w", "p") or paragraph_text(block):
        raise ValueError("После разделителя ожидается абзац с изображениями КП.")
    runs = block.findall("w:r", NS)
    if not runs or any(
        run.find("w:drawing/wp:inline", NS) is None
        or any(child.tag not in {qname("w", tag) for tag in ("rPr", "lastRenderedPageBreak", "drawing")}
               for child in run)
        for run in runs
    ) or any(child.tag not in {qname("w", "r"), qname("w", "pPr")} for child in block):
        raise ValueError("Блок КП должен содержать только встроенные изображения.")
    return runs


def empty_offer_block(block):
    """Only accept empty paragraphs, never text, drawings or other content."""
    if block is None or block.tag != qname("w", "p"):
        return False
    for child in block:
        if child.tag == qname("w", "pPr"):
            continue
        if child.tag != qname("w", "r"):
            return False
        for item in child:
            if item.tag == qname("w", "rPr"):
                continue
            if item.tag != qname("w", "t") or (item.text or "").strip():
                return False
    return True


def populate_empty_block(block):
    for child in list(block):
        if child.tag == qname("w", "r"):
            block.remove(child)
    run = xml.fromstring(
        '<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<w:drawing><wp:inline><wp:extent cx="6120000" cy="7920000"/>'
        '<wp:docPr id="1" name="KAC template"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="KAC"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="6120000" cy="7920000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>'
    )
    block.append(run)
    return [run]


def offer_runs(block, number):
    if empty_offer_block(block):
        return populate_empty_block(block)
    try:
        return block_runs(block)
    except ValueError as error:
        raise ValueError(f"Раздел №{number} в Word. {error} Оставьте после заголовка пустой абзац "
                         "или рисунки с обтеканием «В тексте». Перенесите пояснения перед приложениями.") from error


def new_divider(template, section, title):
    divider = deepcopy(template)
    run = deepcopy(divider.find("w:r", NS))
    for child in list(divider)[1:]:
        divider.remove(child)
    for marker in run.findall("w:lastRenderedPageBreak", NS):
        run.remove(marker)
    run.find("w:t", NS).text = f"ПРАЙС-ЛИСТЫ К РАЗДЕЛУ КАЦ №{section}–{title.upper()}"
    divider.append(run)
    return divider


def continue_duplicate_numbering(divider):
    numbering = divider.find("w:pPr/w:sectPr/w:pgNumType", NS)
    start = qname("w", "start")
    if numbering is None or start not in numbering.attrib:
        return
    previous = divider.xpath(
        "preceding-sibling::w:p[w:pPr/w:sectPr][1]/w:pPr/w:sectPr/w:pgNumType",
        namespaces=NS,
    )
    if previous and previous[0].get(start) == numbering.get(start):
        del numbering.attrib[start]


def normalize_price_list_appendix(first, titles, *, stop=None):
    """Convert manually paginated offer sheets in the working copy to one block per heading."""
    body = first.getparent()
    boundary = stop if stop is not None else body[-1]
    appendix = list(body)[body.index(first):body.index(boundary)]
    headings = {}
    number = int(DIVIDER.match(paragraph_text(first))[1])
    for paragraph in appendix:
        if paragraph.tag != qname("w", "p"):
            raise ValueError(f"В разделе №{number} после заголовка КП есть таблица или другой объект. Перенесите его перед приложениями, чтобы он сохранился.")
        text = paragraph_text(paragraph)
        heading = DIVIDER.match(text)
        punctuation_with_picture = text == "." and paragraph.find(".//w:drawing", NS) is not None
        if text and not heading and not punctuation_with_picture:
            raise ValueError(f"В разделе №{number} есть текст вне разделителя — «{text[:70]}». Перенесите его перед приложениями. Сборка остановлена, чтобы сохранить текст.")
        # Only replace ordinary picture runs, page breaks and empty paragraphs.
        for child in paragraph:
            if child.tag in {qname("w", tag) for tag in ("pPr", "bookmarkStart", "bookmarkEnd")}:
                continue
            if child.tag != qname("w", "r"):
                raise ValueError(f"В разделе №{number} не удалось отделить КП от другого содержимого. Оставьте под заголовком только изображения КП в режиме «В тексте» или пустой абзац.")
            for item in child:
                if item.tag in {qname("w", tag) for tag in ("rPr", "t", "br", "lastRenderedPageBreak")}:
                    continue
                if item.tag == qname("w", "drawing") and item.find(
                    "wp:inline/a:graphic/a:graphicData/{http://schemas.openxmlformats.org/drawingml/2006/picture}pic",
                    NS,
                ) is not None:
                    continue
                raise ValueError(f"В разделе №{number} найден объект, который нельзя безопасно заменить. Проверьте обтекание рисунков в Word и выберите «В тексте».")
        if heading:
            number = int(heading[1])
            if number in headings or number not in titles:
                raise ValueError(f"Проверьте разделитель №{number} и соответствующую папку КП.")
            headings[number] = paragraph

    for paragraph in appendix:
        body.remove(paragraph)
    for heading in headings.values():
        for drawing in heading.findall("w:r/w:drawing", NS):
            drawing.getparent().remove(drawing)
        props = heading.find("w:pPr", NS)
        if props is None:
            props = xml.Element(qname("w", "pPr"))
            heading.insert(0, props)
        if props.find("w:sectPr", NS) is None:
            props.append(deepcopy(first.find("w:pPr/w:sectPr", NS)))
        style = first.find("w:pPr/w:pStyle", NS)
        if style is not None and props.find("w:pStyle", NS) is None:
            props.insert(0, deepcopy(style))
        boundary.addprevious(heading)
        block = xml.Element(qname("w", "p"))
        if stop is not None and stop.tag != qname("w", "sectPr"):
            # Preserve the section boundary before the next, untouched divider.
            end = next((p.find("w:pPr/w:sectPr", NS) for p in reversed(appendix)
                        if p.find("w:pPr/w:sectPr", NS) is not None), None)
            attach_section(block, deepcopy(end))
        boundary.addprevious(block)
    return headings


def estimate_heading(document):
    return next((p for p in document.findall("w:body/w:p", NS)
                 if paragraph_text(p).casefold().rstrip(".") in {
                     "конъюнктурный анализ цен на материалы и оборудования",
                     "конъюнктурный анализ цен на материалы и оборудование",
                 } and p.find("w:pPr/w:sectPr", NS) is not None), None)


def seed_empty_estimate(document, titles):
    heading = estimate_heading(document)
    if heading is None:
        return
    placeholder = heading.getnext()
    tail = placeholder.getnext() if placeholder is not None else None
    if (not empty_offer_block(placeholder) or tail is None
            or tail.tag != qname("w", "sectPr") or tail.getnext() is not None):
        return
    if placeholder.find("w:pPr/w:sectPr", NS) is None:
        attach_section(placeholder, deepcopy(tail))
    for number, title in titles.items():
        divider = xml.Element(qname("w", "p"))
        divider.append(deepcopy(heading.find("w:pPr", NS)))
        run = xml.SubElement(divider, qname("w", "r"))
        xml.SubElement(run, qname("w", "t")).text = f"ПРАЙС-ЛИСТЫ К РАЗДЕЛУ КАЦ №{number} — {title}"
        tail.addprevious(divider)
        tail.addprevious(xml.Element(qname("w", "p")))


def append_offer_sections(document, titles):
    body = document.find("w:body", NS)
    tail = body.find("w:sectPr", NS)
    if tail is None:
        raise ValueError("В Word отсутствуют завершающие параметры страницы.")
    boundary = tail.getprevious()
    if not empty_offer_block(boundary):
        boundary = xml.Element(qname("w", "p"))
        tail.addprevious(boundary)
    previous = boundary.getprevious()
    if previous is not None and previous.find("w:pPr/w:sectPr", NS) is not None:
        body.remove(boundary)
    elif boundary.find("w:pPr/w:sectPr", NS) is None:
        attach_section(boundary, deepcopy(tail))
    for number, title in titles.items():
        tail.addprevious(appendix_heading(f"ПРАЙС-ЛИСТЫ К РАЗДЕЛУ КАЦ №{number} — {title}", tail))
        tail.addprevious(xml.Element(qname("w", "p")))
    numbering = tail.find("w:pgNumType", NS)
    if numbering is not None:
        numbering.attrib.pop(qname("w", "start"), None)


def appendix_heading(title, template):
    heading = xml.Element(qname("w", "p"))
    section = deepcopy(template)
    numbering = section.find("w:pgNumType", NS)
    if numbering is not None:
        numbering.attrib.pop(qname("w", "start"), None)
    section_type = section.find("w:type", NS)
    if section_type is not None:
        section_type.set(qname("w", "val"), "nextPage")
    attach_section(heading, section)
    props = heading.find("w:pPr", NS)
    xml.SubElement(props, qname("w", "spacing"), {qname("w", "before"): "6000"})
    xml.SubElement(props, qname("w", "jc"), {qname("w", "val"): "center"})
    xml.SubElement(props, qname("w", "outlineLvl"), {qname("w", "val"): "0"})
    props.remove(section)
    props.append(section)
    run = xml.SubElement(heading, qname("w", "r"))
    run_props = xml.SubElement(run, qname("w", "rPr"))
    xml.SubElement(run_props, qname("w", "rFonts"), {
        qname("w", key): "Times New Roman" for key in ("ascii", "hAnsi", "cs")
    })
    for tag in ("b", "bCs"):
        xml.SubElement(run_props, qname("w", tag))
    for tag in ("sz", "szCs"):
        xml.SubElement(run_props, qname("w", tag), {qname("w", "val"): "28"})
    xml.SubElement(run, qname("w", "t")).text = title
    return heading


def prepare_layout(document, titles, single):
    dividers = find_dividers(document)
    if not dividers:
        seed_empty_estimate(document, titles)
        dividers = find_dividers(document)
    if not dividers:
        append_offer_sections(document, titles)
        dividers = find_dividers(document)
    if single:
        number = next(iter(titles))
        if number not in dividers:
            raise ValueError(f"В Word нет разделителя прайс-листов №{number}. Сверьте номер папки с заголовком раздела и проверьте разрыв раздела в Word.")
        divider = dividers[number]
        if divider is next(iter(dividers.values())):
            continue_duplicate_numbering(divider)
        boundary = next((node for node in divider.itersiblings()
                         if node in dividers.values() or node.tag == qname("w", "sectPr")), None)
        block = divider.getnext()
        if boundary is None:
            raise ValueError(f"В Word не найден конец раздела №{number}. Проверьте разрывы разделов.")
        if block is boundary or block.getnext() is not boundary:
            normalize_price_list_appendix(divider, titles, stop=boundary)
            block = divider.getnext()
        if boundary.tag != qname("w", "sectPr") and block.find("w:pPr/w:sectPr", NS) is None:
            attach_section(block, deepcopy(divider.find("w:pPr/w:sectPr", NS)))
        runs = offer_runs(block, number)
        return {number: (block, runs)}
    if not dividers:
        raise ValueError("В Word нужен хотя бы один оформленный разделитель прайс-листов.")
    missing = sorted(dividers.keys() - titles.keys())
    if missing:
        raise ValueError(f"В Word есть разделы {missing}, для которых не загружены КП. Добавьте их папки или выберите только один раздел для замены.")
    body = document.find("w:body", NS)
    tail = body[-1]
    first = next(iter(dividers.values()))
    pairs = {number: (divider, divider.getnext()) for number, divider in dividers.items()}
    expected = [node for pair in pairs.values() for node in pair] + [tail]
    if tail.tag != qname("w", "sectPr"):
        raise ValueError("В Word отсутствуют завершающие параметры страницы.")
    if list(body)[body.index(first):] != expected:
        dividers = normalize_price_list_appendix(first, titles)
        pairs = {number: (divider, divider.getnext()) for number, divider in dividers.items()}
    continue_duplicate_numbering(first)
    first_section = first.find("w:pPr/w:sectPr", NS)
    initial_numbering = deepcopy(first_section.find("w:pgNumType", NS))
    template_block = first.getnext()
    existing_runs = {}
    empty = [number for number, (_, block) in pairs.items() if empty_offer_block(block)]
    if empty and len(empty) != len(pairs):
        raise ValueError(f"В Word нет КП в разделах {empty}, а в остальных они уже вставлены. Используйте Word без приложений или документ со всеми КП.")
    for number, (divider, block) in pairs.items():
        existing_runs[number] = offer_runs(block, number)
        body.remove(divider)
        body.remove(block)

    layout = {}
    final_section = None
    for position, (number, title) in enumerate(titles.items()):
        if number in pairs:
            divider, block = pairs[number]
            runs = existing_runs[number]
        else:
            divider = new_divider(first, number, title)
            block = deepcopy(template_block)
            runs = block_runs(block)
        props = divider.find("w:pPr/w:sectPr", NS)
        numbering = props.find("w:pgNumType", NS)
        if numbering is not None:
            numbering.attrib.pop(qname("w", "start"), None)
        elif position == 0 and initial_numbering is not None:
            numbering = deepcopy(initial_numbering)
            cols = props.find("w:cols", NS)
            props.insert(props.index(cols) if cols is not None else len(props), numbering)
        if position == 0 and initial_numbering is not None:
            start = initial_numbering.get(qname("w", "start"))
            if start is not None:
                numbering.set(qname("w", "start"), start)

        block_props = block.find("w:pPr", NS)
        if block_props is None:
            block_props = xml.Element(qname("w", "pPr"))
            block.insert(0, block_props)
        section_props = block_props.find("w:sectPr", NS)
        if section_props is None:
            section_props = deepcopy(tail)
            block_props.append(section_props)
        final_section = section_props
        body.insert(len(body) - 1, divider)
        body.insert(len(body) - 1, block)
        layout[number] = (block, runs)

    final_section.getparent().remove(final_section)
    body.replace(tail, final_section)
    return layout


def render_cached(offer, folder, digest):
    if not os.getenv("KAC_CACHE"):
        return render_offers([offer], folder), False
    # Change namespace whenever rendering, DPI or rotation policy changes.
    name = "render-v1-" + digest
    folder.mkdir(exist_ok=True)
    data = offer_cache.read(name)
    if data:
        with ZipFile(io.BytesIO(data)) as archive:
            rows = []
            for index, info in enumerate(archive.infolist(), 1):
                target = folder / f"{offer.stem}_стр_{index:03d}.jpg"
                target.write_bytes(archive.read(info))
                rows.append((offer.name, index, target))
            return rows, True
    rows = render_offers([offer], folder)
    if sum(row[2].stat().st_size for row in rows) <= 64 * 1024**2:
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            for _, index, path in rows:
                archive.write(path, str(index))
        offer_cache.save(name, buffer.getvalue())
    return rows, False


def render_offers(offers, png_folder):
    png_folder.mkdir(exist_ok=True)
    orientation_reader = shutil.which("tesseract") if sys.platform == "linux" else None
    rows = []
    for offer in offers:
        try:
            with pdfium.PdfDocument(offer) as pdf:
                if not len(pdf):
                    raise ValueError("нет страниц")
                for index in range(len(pdf)):
                    with closing(pdf[index]) as page, closing(page.render(scale=350 / 72)) as bitmap:
                        target = png_folder / f"{offer.stem}_стр_{index + 1:03d}.jpg"
                        image = bitmap.to_pil()
                        if orientation_reader and image.height > image.width:
                            rotation = text_rotation(page)
                            if rotation is None:
                                rotation = scan_rotation(image, orientation_reader)
                            if rotation in (90, 270):
                                image = image.rotate(-rotation, expand=True)
                        image.convert("RGB").save(target, quality=95, subsampling=0, dpi=(350, 350))
                    rows.append((offer.name, index + 1, target))
        except Exception as error:
            raise ValueError(f"Не удалось прочитать «{offer.name}». Проверьте, что PDF открывается без пароля и все страницы видны. Попробуйте сохранить его заново.") from error
    return rows


def text_rotation(page):
    angles = Counter()
    page_rotation = page.get_rotation()
    with closing(page.get_textpage()) as text:
        for index in range(text.count_chars()):
            codepoint = pdfium.raw.FPDFText_GetUnicode(text, index)
            if 0 < codepoint <= 0x10FFFF and chr(codepoint).isalnum():
                angle = pdfium.raw.FPDFText_GetCharAngle(text, index)
                if angle >= 0:
                    quarter_turn = round(math.degrees(angle) / 90) * 90
                    angles[(quarter_turn - page_rotation) % 360] += 1
    if angles:
        rotation, count = angles.most_common(1)[0]
        if count >= 40 and count >= 0.9 * angles.total():
            return rotation
    return None


def tesseract_result(image, executable, language, mode, *options):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    try:
        result = subprocess.run(
            [executable, "stdin", "stdout", "-l", language, "--psm", mode, "--dpi", "150", *options],
            input=buffer.getvalue(), capture_output=True, timeout=12,
        )
    except (OSError, subprocess.TimeoutExpired):
        return b""
    return result.stdout if result.returncode == 0 else b""


def recognition_score(image, executable):
    result = tesseract_result(image, executable, "rus+eng", "11", "tsv")
    score = 0
    for line in result.decode("utf-8", errors="replace").splitlines():
        fields = line.split("\t", 11)
        if len(fields) == 12 and fields[0] == "5" and float(fields[10]) >= 60:
            score += sum(char.isalnum() for char in fields[11])
    return score


def scan_rotation(image, executable):
    sample = ImageOps.grayscale(image)
    sample.thumbnail((1500, 1500))
    osd = tesseract_result(sample, executable, "osd", "0")
    rotation = re.search(rb"(?m)^Rotate: (0|90|180|270)$", osd)
    confidence = re.search(rb"(?m)^Orientation confidence: ([0-9.]+)$", osd)
    if rotation and confidence and float(confidence[1]) >= 12:
        return int(rotation[1])
    # Weak orientation scores on scanned tables are common. Confirm a turn
    # only when the text is substantially clearer in one of the two directions.
    if rotation and confidence and int(rotation[1]) not in (90, 270) and float(confidence[1]) >= 5:
        return 0
    upright = recognition_score(sample, executable)
    clockwise = recognition_score(sample.rotate(-90, expand=True), executable)
    counterclockwise = recognition_score(sample.rotate(90, expand=True), executable)
    best = max(clockwise, counterclockwise)
    if best >= max(45, upright * 2.5, min(clockwise, counterclockwise) * 1.25):
        return 90 if clockwise > counterclockwise else 270
    return 0


def trim_offer_margins(image, width, height):
    # Keep faint colored stamps and marks by checking every color channel.
    red, green, blue = image.split()
    darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
    if image.width > image.height * 1.10:
        # Neutral scan background can be slightly gray. Keep colored marks
        # and reject isolated dust pixels when estimating the crop.
        lightest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        color = ImageChops.subtract(lightest, darkest).point(lambda value: 255 if value >= 12 else 0)
        ink = darkest.point(lambda value: 255 if value < 230 else 0)
        mask = ImageChops.lighter(ink, color)
        bounds = mask.filter(ImageFilter.BoxBlur(3)).point(
            lambda value: 255 if value >= 48 else 0).getbbox()
    else:
        bounds = darkest.point(lambda value: 255 if value < 250 else 0).getbbox()
    if bounds is None:
        return image
    left, top, right, bottom = bounds
    padding = round(min(image.size) * 0.02)
    box = (max(0, left - padding), max(0, top - padding),
           min(image.width, right + padding), min(image.height, bottom + padding))
    original_scale = min(width / image.width, height / image.height)
    cropped_scale = min(width / (box[2] - box[0]), height / (box[3] - box[1]))
    if cropped_scale < original_scale * 1.08:
        return image
    return image.crop(box)


def fitted_image(path, extent, extension):
    if extension != ".jpg" or not os.getenv("KAC_CACHE"):
        return fit_page(path, extent, extension)
    # Fit depends on the Word section dimensions as well as the rendered page.
    name = "fit-v1-{}-{}-{}".format(offer_cache.key(path.read_bytes()),
                                    int(extent.get("cx")), int(extent.get("cy")))
    result = offer_cache.read(name)
    if result is None:
        result = fit_page(path, extent, extension)
        offer_cache.save(name, result)
    return result


def fit_page(path, extent, extension):
    if extension == ".png" and os.getenv("KAC_PDF_ONLY") == "1":
        return path.read_bytes()
    with Image.open(path) as original:
        landscape_offer = extension == ".jpg" and original.width > original.height * 1.10
        dpi = 350 if extension == ".jpg" else 250
        width = round(int(extent.get("cx")) * dpi / 914400)
        height = round(int(extent.get("cy")) * dpi / 914400)
        contents = original.convert("RGB")
        if extension == ".jpg":
            contents = trim_offer_margins(contents, width, height)
        fitted = ImageOps.contain(contents, (width, height), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (width, height), "white")
        canvas.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
        buffer = io.BytesIO()
        if extension == ".jpg":
            canvas.save(buffer, format="JPEG", quality=97 if landscape_offer else 95, subsampling=0)
        else:
            canvas.save(buffer, format="PNG")
        return buffer.getvalue()


def add_summary_footer(section, relationships, content_types, existing_ids, existing_parts, title):
    part = "kac-summary-footer.xml"
    while f"word/{part}" in existing_parts:
        part = "_" + part
    rid = "rIdKacSummaryFooter"
    while rid in existing_ids:
        rid += "_"
    xml.SubElement(relationships, qname("rel", "Relationship"),
                   Id=rid, Type=f"{NS['r']}/footer", Target=part)
    xml.SubElement(content_types, qname("ct", "Override"),
                   PartName=f"/word/{part}",
                   ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml")
    for ref in section.findall("w:footerReference", NS):
        section.remove(ref)
    section.insert(len(section.findall("w:headerReference", NS)),
                   xml.Element(qname("w", "footerReference"),
                               {qname("w", "type"): "default", qname("r", "id"): rid}))
    footer = xml.fromstring(f'''
        <w:ftr xmlns:w="{NS['w']}"><w:p>
          <w:pPr><w:tabs><w:tab w:val="center" w:pos="11339"/>
            <w:tab w:val="right" w:pos="22394"/></w:tabs>
            <w:spacing w:before="0" w:after="0"/></w:pPr>
          <w:r><w:tab/></w:r>
          <w:r><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
            <w:color w:val="000000"/><w:sz w:val="12"/></w:rPr>
            <w:t/></w:r>
          <w:r><w:tab/></w:r>
          <w:fldSimple w:instr=" PAGE \\# &quot;00&quot; ">
            <w:r><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>
              <w:color w:val="000000"/><w:sz w:val="16"/></w:rPr><w:t>00</w:t></w:r>
          </w:fldSimple>
        </w:p></w:ftr>'''.encode())
    footer.find(".//w:r/w:t", NS).text = title
    return f"word/{part}", xml.tostring(footer, encoding="UTF-8", xml_declaration=True)


def blank_summary_header(section, original, following, relationships, content_types,
                         existing_ids, existing_parts):
    part = "kac-summary-header.xml"
    while f"word/{part}" in existing_parts:
        part = "_" + part
    rid = "rIdKacSummaryHeader"
    while rid in existing_ids:
        rid += "_"
    xml.SubElement(relationships, qname("rel", "Relationship"),
                   Id=rid, Type=f"{NS['r']}/header", Target=part)
    xml.SubElement(content_types, qname("ct", "Override"),
                   PartName=f"/word/{part}",
                   ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml")
    for ref in section.findall("w:headerReference", NS):
        section.remove(ref)
    for kind in ("default", "first", "even"):
        section.insert(0, xml.Element(qname("w", "headerReference"),
                       {qname("w", "type"): kind, qname("r", "id"): rid}))
    if following is not None:
        for kind, ref in original.items():
            if following.find(f"w:headerReference[@w:type='{kind}']", NS) is None:
                following.insert(0, deepcopy(ref))
    return f"word/{part}", f'<w:hdr xmlns:w="{NS["w"]}"><w:p/></w:hdr>'.encode()


def insert_summary(document, pages, shape_id, relationships, content_types, existing_ids, existing_parts, title):
    body = document.find("w:body", NS)
    headings = [p for p in body.findall("w:p", NS)
                if paragraph_text(p).casefold() == "сводная таблица результатов конъюнктурного анализа"
                and p.find("w:pPr/w:sectPr", NS) is not None]
    if not headings and (alternate := estimate_heading(document)) is not None:
        following = alternate.getnext()
        if following is not None and DIVIDER.match(paragraph_text(following)):
            placeholder = xml.Element(qname("w", "p"))
            attach_section(placeholder, deepcopy(alternate.find("w:pPr/w:sectPr", NS)))
            alternate.addnext(placeholder)
        headings = [alternate]
    if not headings:
        divider = next(iter(find_dividers(document).values()))
        template = divider.find("w:pPr/w:sectPr", NS)
        heading = appendix_heading(SUMMARY_SECTION_TITLE, template)
        block = xml.Element(qname("w", "p"))
        attach_section(block, deepcopy(heading.find("w:pPr/w:sectPr", NS)))
        divider.addprevious(heading)
        divider.addprevious(block)
        headings = [heading]
    if len(headings) != 1:
        raise ValueError("В DOCX нужен один оформленный раздел «Сводная таблица результатов конъюнктурного анализа».")
    heading_text = headings[0].findall("w:r/w:t", NS)
    if heading_text:
        heading_text[0].text = SUMMARY_SECTION_TITLE
        for fragment in heading_text[1:]:
            fragment.text = ""
    block = headings[0].getnext()
    if not empty_offer_block(block) or block.find("w:pPr/w:sectPr", NS) is None:
        block = xml.Element(qname("w", "p"))
        attach_section(block, deepcopy(headings[0].find("w:pPr/w:sectPr", NS)))
        headings[0].addnext(block)
    props = block.find("w:pPr", NS)
    section = props.find("w:sectPr", NS)
    size, _, _ = page_size(section)
    for key, value in (("w", "23811"), ("h", "16838"), ("orient", "landscape"), ("code", "8")):
        size.set(qname("w", key), value)
    margins = section.find("w:pgMar", NS)
    if margins is None:
        margins = xml.SubElement(section, qname("w", "pgMar"))
    for key in ("top", "bottom", "left", "right", "header", "footer", "gutter"):
        margins.set(qname("w", key), "0")
    initial_start_seen = False
    for paragraph in body:
        props_section = paragraph if paragraph.tag == qname("w", "sectPr") else paragraph.find("w:pPr/w:sectPr", NS)
        if props_section is not None:
            numbering = props_section.find("w:pgNumType", NS)
            if numbering is not None and qname("w", "start") in numbering.attrib:
                if initial_start_seen:
                    numbering.attrib.pop(qname("w", "start"))
                initial_start_seen = True
    original_footer = next((ref for p in reversed(list(body)[:body.index(block) + 1])
                            if (ref := p.find("w:pPr/w:sectPr/w:footerReference[@w:type='default']", NS))
                            is not None), None)
    numbering = section.find("w:pgNumType", NS)
    if numbering is None:
        numbering = xml.Element(qname("w", "pgNumType"))
        section.insert(section.index(margins) + 1, numbering)
    numbering.set(qname("w", "fmt"), "decimalZero")
    next_section = next((s for p in list(body)[body.index(block) + 1:]
                         if (s := p.find("w:pPr/w:sectPr", NS)) is not None), None)
    if (original_footer is not None and next_section is not None
            and next_section.find("w:footerReference[@w:type='default']", NS) is None):
        next_section.insert(len(next_section.findall("w:headerReference", NS)), deepcopy(original_footer))
    original_headers = {}
    for preceding in list(body)[:body.index(block) + 1]:
        for ref in preceding.findall("w:pPr/w:sectPr/w:headerReference", NS):
            original_headers[ref.get(qname("w", "type"))] = ref
    for key, value in (("left", "567"), ("right", "850"), ("top", "850"),
                       ("bottom", "850"), ("footer", "455")):
        margins.set(qname("w", key), value)
    props.remove(section)
    template = populate_empty_block(block)[0]
    block.remove(template)
    footer_part, footer_data = add_summary_footer(
        section, relationships, content_types, existing_ids, existing_parts, title)
    images = {footer_part: footer_data}
    header_part, header_data = blank_summary_header(
        section, original_headers, next_section, relationships, content_types, existing_ids, existing_parts)
    images[header_part] = header_data
    paragraph = block
    for number, png in enumerate(pages, 1):
        if number > 1:
            following = xml.Element(qname("w", "p"))
            paragraph.addnext(following)
            paragraph = following
        properties = paragraph.find("w:pPr", NS)
        if properties is None:
            properties = xml.SubElement(paragraph, qname("w", "pPr"))
        if number > 1:
            xml.SubElement(properties, qname("w", "pageBreakBefore"))
        xml.SubElement(properties, qname("w", "spacing"), {
            qname("w", "before"): "0", qname("w", "after"): "0",
        })
        for tag in ("ind", "jc"):
            for node in properties.findall(f"w:{tag}", NS):
                properties.remove(node)
        xml.SubElement(properties, qname("w", "ind"), {
            qname("w", "left"): "0", qname("w", "right"): "0", qname("w", "firstLine"): "0",
        })
        xml.SubElement(properties, qname("w", "jc"), {qname("w", "val"): "left"})
        run = deepcopy(template)
        for extent in run.xpath(".//wp:extent | .//a:xfrm/a:ext", namespaces=NS):
            extent.set("cx", str(22300 * 635))
            extent.set("cy", str(14950 * 635))
        part, data = prepare_image(run, 0, number, shape_id + number, "Сводная таблица", number,
                                   png, relationships, existing_ids, existing_parts)
        run.find(".//wp:docPr", NS).set("descr", f"KAC-SUMMARY:{number}")
        images[part] = data
        paragraph.append(run)
    attach_section(paragraph, section)
    return images


def write_document(source, target, titles, sections, single, summary_pages=(), summary_title=""):
    with ZipFile(source) as archive, ZipFile(target, "w", ZIP_DEFLATED) as output:
        document = xml.fromstring(archive.read(DOCUMENT))
        relationships = xml.fromstring(archive.read(RELATIONSHIPS))
        content_types = xml.fromstring(archive.read(CONTENT_TYPES))
        layout = prepare_layout(document, titles, single)
        existing_ids = {item.get("Id") for item in relationships}
        shape_id = max((int(item.get("id")) for item in document.findall(".//wp:docPr", NS)), default=0)
        existing_parts = set(archive.namelist())
        images = insert_summary(document, summary_pages, shape_id, relationships, content_types, existing_ids,
                                existing_parts, summary_title) if summary_pages else {}
        shape_id += len(summary_pages)
        for name, data in images.items():
            output.writestr(name, data)
        for section, rows in sections.items():
            block, old_runs = layout[section]
            linux = sys.platform == "linux"
            page_formats = []
            page_style = offer_section(block) if linux else None
            for run in old_runs:
                block.remove(run)
            for index, (offer, page, png) in enumerate(rows, start=1):
                shape_id += 1
                run = deepcopy(old_runs[min(index, len(old_runs)) - 1])
                if linux:
                    with Image.open(png) as image:
                        wide = image.width > image.height * 1.10
                    page_formats.append((wide,))
                    resize_offer_extent(run, page_style, wide)
                image_part, data = prepare_image(
                    run, section, index, shape_id, offer, page, png,
                    relationships, existing_ids, existing_parts,
                )
                output.writestr(image_part, data, compress_type=0)
                block.append(run)
            if linux:
                separate_offer_paragraphs(block, page_formats, page_style)

        if not any(item.get("Extension", "").lower() == "png" for item in content_types):
            xml.SubElement(content_types, qname("ct", "Default"),
                           Extension="png", ContentType="image/png")
        if not any(item.get("Extension", "").lower() == "jpg" for item in content_types):
            xml.SubElement(content_types, qname("ct", "Default"),
                           Extension="jpg", ContentType="image/jpeg")
        updated = {DOCUMENT: document, RELATIONSHIPS: relationships, CONTENT_TYPES: content_types}
        if summary_pages and STYLES in existing_parts:
            styles = xml.fromstring(archive.read(STYLES))
            for style in styles.findall("w:style", NS):
                name = style.find("w:name", NS)
                color = style.find("w:rPr/w:color", NS)
                if name is not None and color is not None and (
                    name.get(qname("w", "val"), "").casefold() in {"hyperlink", "followedhyperlink"}
                    or color.get(qname("w", "val")) == "auto"
                ):
                    color.attrib.clear()
                    color.set(qname("w", "val"), "000000")
            updated[STYLES] = styles
        for part in archive.infolist():
            if part.filename in updated:
                data = xml.tostring(updated[part.filename], encoding="UTF-8",
                                    xml_declaration=True, standalone=True)
                output.writestr(part.filename, data)
            else:
                with archive.open(part) as src, output.open(part.filename, "w", force_zip64=part.file_size >= 2**31) as dst:
                    shutil.copyfileobj(src, dst)


def offer_section(block):
    section = block.find("w:pPr/w:sectPr", NS)
    if section is not None:
        return section
    following = block.getnext()
    if following is not None and following.tag == qname("w", "sectPr"):
        return following
    raise ValueError("В шаблоне не заданы параметры страницы КП.")


def page_size(section):
    size = section.find("w:pgSz", NS)
    if size is None:
        raise ValueError("В шаблоне не задан размер страницы КП.")
    return size, int(size.get(qname("w", "w"))), int(size.get(qname("w", "h")))


def resize_offer_extent(run, section, landscape):
    _, width, height = page_size(section)
    already_oriented = (width > height) == landscape
    if already_oriented and not landscape:
        return
    shift = 0 if already_oriented else (height - width) * 635
    inline = run.find("w:drawing/wp:inline", NS)
    extent = inline.find("wp:extent", NS)
    cx = int(extent.get("cx")) + shift
    cy = int(extent.get("cy")) - shift
    if landscape:
        page_width, page_height = max(width, height), min(width, height)
        margins = section.find("w:pgMar", NS)
        if margins is not None:
            side_space = sum(int(margins.get(qname("w", side), "0"))
                             for side in ("left", "right", "gutter"))
            cx = max(cx, (page_width - side_space - 80) * 635)
    if min(cx, cy) <= 0:
        raise ValueError("Поля шаблона не оставляют места для изображения в выбранной ориентации.")
    for size in [extent, *inline.findall(".//a:xfrm/a:ext", NS)]:
        size.set("cx", str(cx))
        size.set("cy", str(cy))


def oriented_section(template, landscape, *, continuation):
    section = deepcopy(template)
    size, width, height = page_size(section)
    if (width > height) != landscape:
        size.set(qname("w", "w"), str(height))
        size.set(qname("w", "h"), str(width))
        size.set(qname("w", "orient"), "landscape" if landscape else "portrait")
    if continuation:
        kind = section.find("w:type", NS)
        if kind is None:
            kind = xml.Element(qname("w", "type"))
            section.insert(section.index(size), kind)
        kind.set(qname("w", "val"), "nextPage")
        numbering = section.find("w:pgNumType", NS)
        if numbering is not None:
            numbering.attrib.pop(qname("w", "start"), None)
    return section


def separate_offer_paragraphs(block, page_formats, section):
    """Give Writer separate pages and split the section when page format changes."""
    runs = block.findall("w:r", NS)
    properties = block.find("w:pPr", NS)
    tail = section.getparent() is block.getparent()
    if not tail:
        properties.remove(section)
    base_props = deepcopy(properties) if properties is not None else xml.Element(qname("w", "pPr"))
    previous = block
    continuation = False
    for index, run in enumerate(runs[1:], start=1):
        paragraph = xml.Element(qname("w", "p"))
        props = deepcopy(base_props)
        page_break = props.find("w:pageBreakBefore", NS)
        if page_formats[index] != page_formats[index - 1]:
            attach_section(previous, oriented_section(section, *page_formats[index - 1], continuation=continuation))
            continuation = True
            if page_break is not None:
                props.remove(page_break)
        else:
            if page_break is None:
                page_break = xml.Element(qname("w", "pageBreakBefore"))
                preceding = {qname("w", key) for key in ("pStyle", "keepNext", "keepLines")}
                props.insert(sum(child.tag in preceding for child in props), page_break)
            page_break.set(qname("w", "val"), "1")
        paragraph.append(props)
        paragraph.append(run)
        previous.addnext(paragraph)
        previous = paragraph
    final = oriented_section(section, *page_formats[-1], continuation=continuation)
    if tail:
        section.getparent().replace(section, final)
    else:
        attach_section(previous, final)


def attach_section(paragraph, section):
    props = paragraph.find("w:pPr", NS)
    if props is None:
        props = xml.Element(qname("w", "pPr"))
        paragraph.insert(0, props)
    props.append(section)


def prepare_image(run, section, index, shape_id, offer, page, png,
                  relationships, existing_ids, existing_parts):
    for marker in run.findall("w:lastRenderedPageBreak", NS):
        run.remove(marker)
    inline = run.find("w:drawing/wp:inline", NS)
    for attribute in ("anchorId", "editId"):
        inline.attrib.pop(qname("wp14", attribute), None)
    shape = inline.find("wp:docPr", NS)
    shape.set("id", str(shape_id))
    shape.set("name", f"КАЦ {section} — {index}")
    shape.set("descr", f"KAC:{section}:{index}|{offer} — стр. {page}")
    for crop in inline.findall(".//a:srcRect", NS):
        crop.getparent().remove(crop)
    relation_id = f"rIdKac{section}_{index}"
    extension = ".jpg" if png.suffix.lower() == ".jpg" else ".png"
    image_part = f"media/kac_{section}_{index}{extension}"
    while relation_id in existing_ids or f"word/{image_part}" in existing_parts:
        relation_id += "_"
        image_part = image_part.removesuffix(extension) + "_" + extension
    xml.SubElement(relationships, qname("rel", "Relationship"),
                   Id=relation_id, Type=f"{NS['r']}/image", Target=image_part)
    inline.find(".//a:blip", NS).set(qname("r", "embed"), relation_id)
    return f"word/{image_part}", fitted_image(png, inline.find("wp:extent", NS), extension)


def blacken_word_headings(docx):
    """Writer can reintroduce theme colors when saving the result as DOCX."""
    fixed = docx.with_suffix(".fixed.docx")
    with ZipFile(docx) as source:
        document = xml.fromstring(source.read(DOCUMENT))
        styles = xml.fromstring(source.read(STYLES))
        heading_ids = set()
        for style in styles.findall("w:style", NS):
            name = style.find("w:name", NS)
            label = name.get(qname("w", "val"), "").casefold() if name is not None else ""
            if (label.startswith(("heading ", "заголовок ", "toc ", "contents "))
                    or label in {"введение", "hyperlink", "followedhyperlink"}
                    or style.find("w:pPr/w:outlineLvl", NS) is not None):
                heading_ids.add(style.get(qname("w", "styleId")))
                set_black_text(style)
        for paragraph in document.findall("w:body/w:p", NS):
            style = paragraph.find("w:pPr/w:pStyle", NS)
            title = paragraph_text(paragraph)
            if ((style is not None and style.get(qname("w", "val")) in heading_ids)
                    or paragraph.find("w:pPr/w:outlineLvl", NS) is not None
                    or (title.isupper() and len(title) <= 300)):
                for run in paragraph.findall(".//w:r", NS):
                    if run.find("w:t", NS) is not None:
                        set_black_text(run)
        updated = {DOCUMENT: document, STYLES: styles}
        for name in source.namelist():
            if re.fullmatch(r"word/footer[^/]*\.xml", name):
                footer = xml.fromstring(source.read(name))
                if set_page_number_font(footer):
                    updated[name] = footer
        with ZipFile(fixed, "w", ZIP_DEFLATED) as target:
            for item in source.infolist():
                node = updated.get(item.filename)
                if node is not None:
                    target.writestr(item, xml.tostring(node, encoding="UTF-8", xml_declaration=True))
                else:
                    with source.open(item) as src, target.open(item.filename, "w", force_zip64=item.file_size >= 2**31) as dst:
                        shutil.copyfileobj(src, dst)
    fixed.replace(docx)


def set_page_number_font(footer):
    runs = []
    for field in footer.findall(".//w:fldSimple", NS):
        if re.match(r"\s*PAGE\b", field.get(qname("w", "instr"), ""), re.I):
            runs.extend(field.findall(".//w:r", NS))
    for paragraph in footer.findall(".//w:p", NS):
        fields = []
        for run in paragraph.findall(".//w:r", NS):
            char = run.find("w:fldChar", NS)
            kind = char.get(qname("w", "fldCharType")) if char is not None else None
            if kind == "begin":
                fields.append(([], []))
            if fields:
                fields[-1][0].append(run)
                fields[-1][1].extend(run.xpath("./w:instrText/text()", namespaces=NS))
                if kind == "end":
                    parts, instruction = fields.pop()
                    if re.match(r"\s*PAGE\b", "".join(instruction), re.I):
                        runs.extend(parts)
    for run in runs:
        props = run.find("w:rPr", NS)
        if props is None:
            props = xml.Element(qname("w", "rPr"))
            run.insert(0, props)
        fonts = props.find("w:rFonts", NS)
        if fonts is None:
            fonts = xml.Element(qname("w", "rFonts"))
            props.insert(0, fonts)
        fonts.attrib.clear()
        for key in ("ascii", "hAnsi", "eastAsia", "cs"):
            fonts.set(qname("w", key), "Times New Roman")
    return bool(runs)


def set_black_text(element):
    props = element.find("w:rPr", NS)
    if props is None:
        props = xml.Element(qname("w", "rPr"))
        if element.tag == qname("w", "r"):
            element.insert(0, props)
        else:
            element.append(props)
    color = props.find("w:color", NS)
    if color is None:
        color = xml.SubElement(props, qname("w", "color"))
    color.attrib.clear()
    color.set(qname("w", "val"), "000000")


def replace_sheet(writer, target, source):
    """Retain the destination reference used by bookmarks and internal links."""
    from pypdf.generic import NameObject

    replacement = source.clone(writer, ignore_fields=["/Parent", "/StructParents"])
    parent = target.raw_get("/Parent")
    target.clear()
    target.update(replacement)
    target[NameObject("/Parent")] = parent
    for annotation in (target["/Annots"] if "/Annots" in target else []):
        annotation.get_object()[NameObject("/P")] = target.indirect_reference


def edit_pdf(folder, action, pages, *, label="", notices=None, insertion="auto", edits=None, report=lambda *_: None):
    from contextlib import ExitStack
    from pypdf import PdfReader, PdfWriter

    from uploads import parse_edits
    with ExitStack() as stack:
        def read(name, label):
            try:
                reader = PdfReader(stack.enter_context((folder / name).open("rb")))
                if reader.is_encrypted or not len(reader.pages):
                    raise ValueError
                return reader
            except Exception as error:
                raise ValueError(f"{label} не удалось открыть. Выберите PDF со страницами без защиты паролем.") from error

        book = read("book.pdf", "Готовый КАЦ")
        total = len(book.pages)
        if action == "refresh":
            edits = []
        if edits is None:
            edits, files = parse_edits([dict(action=action, pages=pages, insertion=insertion)], total)
            if files:
                files[0].update(file="replacement.pdf", label=label)

        # Keep the original page objects for replacements to preserve link targets.
        kept, positions, readers = [], {}, {}
        cursor = 1
        removed = added = 0
        def keep_until(stop):
            nonlocal cursor
            for n in range(cursor, stop):
                positions[n] = n + added - removed
                kept.append(n - 1)
            cursor = stop

        for step, edit in enumerate(edits):
            report("editing", .25 + .35 * step / len(edits))
            first = edit["first"] + int(edit["action"] == "insert")
            last = edit["last"]
            keep_until(first)
            size = last - first + 1
            extra = 0
            if edit.get("file"):
                if edit.get("summary"):
                    workbook = folder / "summary.xlsx"
                    check_office(workbook)
                    with TemporaryDirectory(dir=folder) as temp:
                        try:
                            render_summary(workbook, Path(temp), original=edit["original"], pdf_only=True)
                        except (OSError, subprocess.SubprocessError) as error:
                            raise ValueError("Не удалось напечатать Excel. Проверьте область печати и защиту книги.") from error
                        (Path(temp) / "summary.pdf").replace(folder / edit["file"])
                pdf = read(edit["file"], f"Действие {edit['index']}. Файл замены")
                readers[edit["file"]] = pdf
                extra = len(pdf.pages)
            dest = first + added - removed
            edit.update(start=first, dest=dest, added=extra)
            keep_until(first + min(size, extra))
            cursor = last + 1
            removed += size
            added += extra
        keep_until(total + 1)
        count = total - removed + added
        writer = PdfWriter()
        report("writing", .62)
        writer.append(book, pages=kept)
        for edit in edits:
            if not edit["added"]:
                continue
            replacement = readers[edit["file"]]
            size = edit["last"] - edit["start"] + 1
            if edit.get("summary") and edit["original"]:
                for sheet in replacement.pages:
                    repair_calc_footer(sheet)
            for sheet in replacement.pages:
                if sheet.rotation and not sheet.get("/Annots"):
                    sheet.transfer_rotation_to_content()
            for index in range(min(edit["added"], size)):
                replace_sheet(writer, writer.pages[edit["dest"] - 1 + index], replacement.pages[index])
            if edit["added"] > size:
                writer.merge(edit["dest"] - 1 + size, replacement, pages=(size, edit["added"]), import_outline=False)
        from revision import plan_revision
        expected, links, outline = {}, [], {}
        changes = plan_revision(folder / "book.pdf", book, writer, edits, positions, notices, expected, links, outline,
                                refresh=pages if action == "refresh" else None)
        # Clone reachable pages only, without decoding JBIG2 scans for deduplication.
        from tempfile import TemporaryFile
        intermediate = stack.enter_context(TemporaryFile())
        writer.write(intermediate)
        writer = PdfWriter(clone_from=PdfReader(intermediate))
        output = folder / "result.pdf"
        with output.open("wb") as stream:
            writer.write(stream)
        if changes:
            from revision import apply_numbers
            apply_numbers(output, changes, notices)
        if expected or links:
            from revision import verify_revision
            verify_revision(output, expected, links)
        report("checking", .94)
        from revision import verify_outline
        verify_outline(output, **outline)
        if len(PdfReader(output).pages) != count:
            raise ValueError("Число страниц после правки отличается от ожидаемого. Проверьте диапазон и новый PDF.")
        return count, removed, added


def verify_numbers(pages, sections):
    # A consistent offset can disambiguate visible numbers, but cannot prove a missing number.
    offsets = {p["printed"] - p["physical"] for p in pages if p.get("printed") is not None}
    warnings = []
    for item in pages:
        if item.get("repaired"):
            warnings.append(f"Страница PDF {item['physical']}. По соседним листам восстановлен номер {item['printed']}. Проверьте его перед выдачей.")
        if item.get("printed") is not None:
            continue
        physical = item["physical"]
        numbers = item.get("numbers", [])
        if len(offsets) == 1 and physical + next(iter(offsets)) in numbers:
            item["printed"] = physical + next(iter(offsets))
            continue
        offer, number, _ = sections[item["section"]][item["index"] - 1]
        reason = ("внизу страницы не удалось прочитать отдельный номер" if not numbers
                  else "внизу страницы несколько чисел (" + ", ".join(map(str, numbers[:5])) + ")")
        warnings.append(f"Страница PDF {physical}, раздел {item['section']}, «{offer}», стр. {number} — {reason}. "
                        "Проверьте номер в готовом PDF и поле номера страницы в нижнем колонтитуле Word.")
        item["printed"] = None
    return warnings


def export(docx, pdf, report):
    if sys.platform == "linux":
        subprocess.run([
            "/usr/bin/python3", str(Path(__file__).with_name("export-libreoffice.py")),
            str(docx), str(pdf), str(report.parent),
        ], check=True, timeout=300)
        if os.getenv("KAC_PDF_ONLY") != "1":
            blacken_word_headings(docx)
        pages = tagged_offer_pages(pdf)
        with pdfium.PdfDocument(pdf) as exported:
            for item in pages:
                with closing(exported[item["physical"] - 1]) as page, closing(page.get_textpage()) as text:
                    numbers = []
                    for left in (page.get_width() * 0.55, 0):
                        footer = text.get_text_bounded(left=left, bottom=0, right=page.get_width(), top=58)
                        numbers = [int(n) for n in re.findall(r"(?m)^\s*(\d{1,6})\s*$", footer)]
                        if numbers:
                            break
                item["numbers"] = numbers
                if len(numbers) == 1:
                    item["printed"] = numbers[0]
        from revision import restore_missing
        restore_missing(pdf, pages)
        return pages
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
               str(Path(__file__).with_name("export-word.ps1")),
               "-Docx", str(docx), "-Pdf", str(pdf), "-Report", str(report)]
    subprocess.run(command, check=True)
    return json.loads(report.read_text(encoding="utf-8-sig"))


def tagged_offer_pages(pdf, *, summary=False, names=False):
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, DictionaryObject

    reader = PdfReader(pdf)
    structure = reader.root_object.get("/StructTreeRoot")
    if structure is None:
        raise ValueError("В итоговом PDF не найдены метки страниц КП. Проверьте разделители и встроенные изображения в Word.")

    def visit(ref, page=None):
        node = ref.get_object()
        if isinstance(node, ArrayObject):
            for child in node:
                yield from visit(child, page)
        elif isinstance(node, DictionaryObject):
            page = node.get("/Pg", page)
            pattern = r"KAC-SUMMARY:(\d+)$" if summary else r"KAC:(\d+):(\d+)\|"
            marker = re.match(pattern, str(node.get("/Alt", "")))
            if marker:
                physical = reader.get_page_number(page)
                if physical is None or physical < 0:
                    raise ValueError("Не удалось определить страницу изображения КП в PDF.")
                section, index = (0, int(marker[1])) if summary else map(int, marker.groups())
                item = {"section": section, "index": index, "physical": physical + 1}
                if names:
                    item["name"] = re.sub(r"\s+— стр\. \d+$", "", str(node["/Alt"])[marker.end():])
                yield item
            if "/K" in node:
                yield from visit(node.get("/K"), page)

    return sorted(visit(structure), key=lambda item: (item["physical"], item["section"], item["index"]))


def repair_calc_footer(page):
    """Expand only a clipped Calc footer, preserving the sheet and its print scale."""
    from pypdf.generic import DecodedStreamObject

    contents = page.get_contents()
    if contents is None:
        return
    data = contents.get_data()
    # Calc emits the footer as a separate marked artifact before the table.
    # At small print scales its baseline can fall below the clipping rectangle.
    num = rb"(\d+(?:\.\d+)?)"
    rect = re.compile(rb"Q\s+q\s+" + rb"\s+".join([num] * 4)
                      + rb"\s+re\s+W\*?\s+n\b")
    for match in rect.finditer(data, 0, 65536):
        # Calc may put the header and footer inside the same artifact.
        prefix = data[:match.start()]
        if prefix.rfind(b"/Artifact") <= prefix.rfind(b"EMC"):
            continue
        _, bottom, width, height = map(float, match.groups())
        if not (0 < bottom < 55 and height < 38 and width > float(page.mediabox.width) / 2):
            continue
        end = data.find(b"EMC", match.end(), match.end() + 65536)
        if end < 0:
            continue
        lines = re.findall(rb"BT\s+[\d.]+\s+" + num + rb"\s+Td\s+/\S+\s+" + num
                           + rb"\s+Tf", data[match.end():end])
        if not lines:
            continue
        lower = max(0, min(float(y) - float(size) * .35 for y, size in lines))
        if lower >= bottom:
            continue
        # Keep the upper edge fixed. No translation or rasterization of text.
        stream = DecodedStreamObject()
        stream.set_data(data[:match.start(2)] + b"%.4f %s %.4f" % (
            lower, match[3], height + bottom - lower) + data[match.end(4):])
        page.replace_contents(stream.flate_encode())
        return


def restore_vector_summary(pdf, summary_pdf, *, original=False, report=(), warnings=None):
    """Keep Writer's page references and use Calc's original page contents."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject

    from revision import apply_numbers, footer_numbers, plan_summary_numbers, verify_revision
    from pypdf.generic import TextStringObject
    warnings = warnings if warnings is not None else []
    slots = tagged_offer_pages(pdf, summary=True)
    changes, expected = {}, {}
    if original:
        offsets = {row["printed"] - row["physical"] for row in report if row.get("printed") is not None}
        if len(offsets) != 1:
            warnings.append("Не удалось определить сквозную нумерацию КАЦ. Проверьте номера листов сводной таблицы.")
        else:
            targets = {slot["index"]: slot["physical"] for slot in slots}
            plan_summary_numbers(summary_pdf, targets, footer_numbers(summary_pdf, 1),
                                 offsets.pop(), changes, expected, warnings)
    with summary_pdf.open("rb") as source, pdf.open("rb") as original_stream:
        summary = PdfReader(source)
        physical = [slot["physical"] for slot in slots]
        if ([slot["index"] for slot in slots] != list(range(1, len(summary.pages) + 1))
                or len(physical) != len(set(physical))):
            raise ValueError("Не удалось сопоставить страницы сводной таблицы с итоговым PDF.")
        writer = PdfWriter(clone_from=original_stream)
        original_stream.seek(0)
        writer_export = PdfReader(original_stream)
        for slot, sheet in zip(slots, summary.pages, strict=True):
            page = writer.pages[slot["physical"] - 1]
            if original:
                replace_sheet(writer, page, sheet)
                repair_calc_footer(page)
                page[NameObject("/KacSummary")] = TextStringObject("1")
                continue
            if any(abs(float(a) - float(b)) > 3 for a, b in zip(page.mediabox, sheet.mediabox)):
                raise ValueError("Размер страницы сводной таблицы в итоговом PDF отличается от A3.")
            page.replace_contents(None)
            page.pop(NameObject("/Annots"), None)
            footer = writer_export.pages[slot["physical"] - 1]
            footer.cropbox.upper_right = (float(page.mediabox.right), 36)
            page.merge_page(sheet)
            page.merge_page(footer)
        with pdf.with_suffix(".vector.pdf").open("wb") as output:
            writer.write(output)
    pdf.with_suffix(".vector.pdf").replace(pdf)
    if changes:
        apply_numbers(pdf, changes, warnings)
    if expected:
        verify_revision(pdf, expected, [])


def check_pagination(sections, report, warnings):
    pages = [page for page in report if page["section"] in sections]
    expected = [(number, index) for number, rows in sections.items()
                for index in range(1, len(rows) + 1)]
    actual = [(page["section"], page["index"]) for page in pages]
    if actual != expected:
        mismatch = next(((wanted, found) for wanted, found in zip(expected, actual)
                         if wanted != found), None)
        detail = f" Первое расхождение (раздел, лист КП): {mismatch[0]} → {mismatch[1]}." if mismatch else ""
        raise ValueError(f"Страницы КП не соответствуют списку исходников: "
                         f"ожидалось {len(expected)}, найдено {len(actual)}.{detail}")
    warnings.extend(verify_numbers(pages, sections))
    previous = None
    for item in pages:
        if item["printed"] is None:
            continue
        if previous and item["printed"] - previous["printed"] != item["physical"] - previous["physical"]:
            raise ValueError(f"Сбой нумерации на странице PDF {item['physical']} в разделе {item['section']}. "
                             f"На странице {previous['physical']} напечатано {previous['printed']}, "
                             f"здесь — {item['printed']}. Проверьте в Word продолжение нумерации после разрыва раздела.")
        previous = item
    for current, following in zip(pages, pages[1:]):
        step = 1 if following["section"] == current["section"] else 2
        if following["physical"] - current["physical"] != step:
            raise ValueError(f"Нарушен порядок листов у раздела {following['section']}. "
                             f"Страницы PDF {current['physical']} → {following['physical']}. "
                             "Проверьте лишние пустые листы и разрывы разделов в Word.")
    return pages


def align_summary_tables(pdf, work, *, align=True):
    from pypdf import PdfWriter, Transformation

    bounds = []
    with pdfium.PdfDocument(pdf) as document:
        if not 1 <= len(document) <= 250:
            raise ValueError("Сводная таблица должна занимать от 1 до 250 страниц.")
        for page in document:
            with closing(page):
                width = page.get_width()
                lines = Counter()
                for element in page.get_objects():
                    left, bottom, right, top = element.get_bounds()
                    if right - left > width * 0.65 and top - bottom < 2:
                        lines[round(left, 1), round(right, 1)] += 1
                bounds.append(lines.most_common(1)[0][0] if lines and max(lines.values()) >= 3 else None)
    aligned = work / "aligned-summary.pdf"
    with pdf.open("rb") as source, aligned.open("wb") as target:
        writer = PdfWriter(clone_from=source)
        for page, span in zip(writer.pages, bounds, strict=True):
            repair_calc_footer(page)
            if not align or span is None:
                continue
            left, right = span
            desired_left = 10 * 72 / 25.4
            desired_right = float(page.mediabox.width) - 15 * 72 / 25.4
            scale = (desired_right - desired_left) / (right - left)
            if 0.9 <= scale <= 1.15:
                page.add_transformation(Transformation().scale(scale, 1).translate(
                    tx=desired_left - left * scale))
        writer.write(target)
    aligned.replace(pdf)


DEFAULT_CAPTION = "Сводная таблица результатов конъюнктурного анализа"


def sheet_branding(source, *, preview=False):
    """Read the printed caption and right header graphic of the first visible sheet."""
    import posixpath

    with ZipFile(source) as book:
        def part(path):
            if book.getinfo(path).file_size > 32_000_000:
                raise ValueError("Слишком большой элемент оформления Excel.")
            return book.read(path)

        def target(path, rid):
            folder, name = posixpath.split(path)
            links = xml.fromstring(part(f"{folder}/_rels/{name}.rels"))
            link = next(x for x in links if x.get("Id") == rid and x.get("TargetMode") != "External")
            return posixpath.normpath(posixpath.join(folder, link.get("Target"))).lstrip("/")

        sheet = next(x for x in xml.fromstring(part("xl/workbook.xml")).findall("./{*}sheets/{*}sheet")
                     if x.get("state", "visible") == "visible")
        path = target("xl/workbook.xml", sheet.xpath("@*[local-name()='id']")[0])
        root = xml.fromstring(part(path))
        footer = root.findtext("./{*}headerFooter/{*}oddFooter") or ""
        caption = ""
        for section in re.split(r"&[CLR]", footer.replace("&&", "\x00")):
            label = re.sub(r'&("[^"]*"|K[\da-fA-F]{6}|\d+|[A-Za-z]|\[[^\]]+\])', "", section)
            label = " ".join(label.replace("\x00", "&").split())
            if re.fullmatch(r"(?:страница|стр\.?|лист|page)(?:\s+(?:из|of))?", label, re.I):
                continue
            if len(label) > len(caption) and re.search("[а-яА-ЯёЁa-zA-Z]", label):
                caption = label
        drawing = root.find("{*}legacyDrawingHF")
        if preview or drawing is None or root.find("{*}headerFooter") is None:
            return caption, None
        vml = target(path, drawing.xpath("@*[local-name()='id']")[0])
        shape = xml.fromstring(part(vml)).find(".//{*}shape[@id='RH']/{*}imagedata")
        if shape is None:
            return caption, None
        data = part(target(vml, shape.xpath("@*[local-name()='relid']")[0]))
        style = shape.getparent().get("style", "")
        sizes = dict(re.findall(r"(width|height):\s*([\d.]+)pt", style))
        setup = root.find("{*}pageSetup")
        header = root.find("{*}headerFooter")
        factor = 1.0
        if setup is not None and header.get("scaleWithDoc", "1") not in ("0", "false"):
            factor = float(setup.get("scale", "100")) / 100
        label = header.findtext("{*}oddHeader") or ""
        left = re.search(r"&L(.*?)(?=&[RC]|$)", label)
        code = re.sub(r'&("[^"]*"|K[\da-fA-F]{6}|\d+|[A-Za-z])', "", left[1]).strip() if left else ""
        return caption, (data, float(sizes.get("width", 78)) * factor,
                         float(sizes.get("height", 19)) * factor, code)


def header_positions(pdf, code):
    with pdfium.PdfDocument(pdf) as document:
        for page in document:
            with closing(page), closing(page.get_textpage()) as text:
                h = page.get_height()
                anchor = None
                if code:
                    match = text.search(code).get_next()
                    if match:
                        start, length = match
                        boxes = [text.get_charbox(i) for i in range(start, start + length)]
                        x = min(b[0] for b in boxes)
                        y = (min(b[1] for b in boxes) + max(b[3] for b in boxes)) / 2
                        if x < page.get_width() / 3 and y > h - 90:
                            anchor = x, y
                yield anchor


def add_sheet_logo(pdf, logo):
    from pypdf import PdfReader, PdfWriter, Transformation

    data, width, height, code = logo
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("Слишком большой логотип Excel.")
        image = image.convert("RGBA")
        white = Image.new("RGB", image.size, "white")
        white.paste(image, mask=image.getchannel("A"))
        stamp = io.BytesIO()
        white.save(stamp, "PDF", quality=96, resolution=72)
    graphic = PdfReader(stamp).pages[0]
    output = pdf.with_suffix(".logo.pdf")
    with pdf.open("rb") as stream:
        writer = PdfWriter(clone_from=stream)
        anchors = list(header_positions(pdf, code))
        for page, anchor in zip(writer.pages, anchors, strict=True):
            w, h = float(page.mediabox.width), float(page.mediabox.height)
            margin, center = anchor or (29, h - 20)
            scale = min(width / white.width, height / white.height,
                        2 * (h - center) / white.height, w / 4 / white.width)
            page.merge_transformed_page(graphic, Transformation().scale(scale).translate(
                w - margin - white.width * scale, center - white.height * scale / 2))
        writer.write(output)
    output.replace(pdf)


def render_summary(workbook, work, prepared=None, *, original=False, pdf_only=False):
    if sys.platform != "linux":
        raise ValueError("Вставка XLSX поддерживается обработчиком КАЦ на Linux с LibreOffice Calc.")
    pdf = work / "summary.pdf"
    try:
        caption, logo = sheet_branding(workbook)
    except (KeyError, IndexError, StopIteration, xml.XMLSyntaxError, ValueError):
        caption, logo = "", None
    manual = workbook.with_name("kac-caption.txt")
    override = manual.read_text("utf8").strip() if manual.is_file() else ""
    (work / "footer.txt").write_text(override or caption or DEFAULT_CAPTION, encoding="utf8")
    subprocess.run([
        "/usr/bin/python3", str(Path(__file__).with_name("export-libreoffice.py")),
        str(workbook), str(pdf), str(work), *(["--original-xlsx"] if original else [str(prepared)] if prepared else []),
    ], check=True, timeout=300)
    align_summary_tables(pdf, work, align=not original)
    if logo:
        try:
            add_sheet_logo(pdf, logo)
        except (OSError, ValueError, Image.DecompressionBombError):
            print("KAC:notice Не удалось вставить логотип. Проверьте изображение вверху справа.", flush=True)
    if prepared and not original:
        # Calc writes explicit heights with customHeight=false. Excel can then
        # recalculate them on open and lose the extra space.
        fixed = work / "fixed-summary.xlsx"
        with ZipFile(workbook) as input_book, ZipFile(prepared) as source, ZipFile(fixed, "w", ZIP_DEFLATED) as target:
            names = xml.fromstring(source.read("xl/workbook.xml"))
            header_rows = {}
            for name in names.findall(".//{*}definedName"):
                if name.get("name") == "_xlnm.Print_Titles":
                    match = re.search(r"!\$(\d+):\$(\d+)", name.text or "")
                    if match:
                        header_rows[int(name.get("localSheetId", "0")) + 1] = int(match[2])
            for item in source.infolist():
                data = source.read(item)
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", item.filename):
                    sheet = xml.fromstring(data)
                    index = int(re.search(r"sheet(\d+)", item.filename)[1])
                    header = header_rows.get(index, 14)
                    original_heights = {}
                    if item.filename in input_book.namelist():
                        original_sheet = xml.fromstring(input_book.read(item.filename))
                        original_heights = {row.get("r"): float(row.get("ht"))
                                            for row in original_sheet.findall("./{*}sheetData/{*}row")
                                            if row.get("ht") is not None}
                    for row in sheet.findall("./{*}sheetData/{*}row"):
                        if row.get("ht") is not None:
                            n = int(row.get("r"))
                            if row.get("hidden") not in {"1", "true"} and (n > header or header - 2 <= n < header):
                                height = max(float(row.get("ht")), original_heights.get(str(n), 0))
                                row.set("ht", str(round(min(409, height + (18 if n < header else 9)), 2)))
                            row.set("customHeight", "1")
                    data = xml.tostring(sheet, encoding="UTF-8", xml_declaration=True)
                target.writestr(item, data)
        fixed.replace(prepared)
    pages = []
    with pdfium.PdfDocument(pdf) as document:
        if not 1 <= len(document) <= 250:
            raise ValueError("Сводная таблица должна занимать от 1 до 250 страниц.")
        if pdf_only:
            return
        for index, page in enumerate(document):
            if original or os.getenv("KAC_PDF_ONLY") == "1":
                # The final PDF gets the full Calc page. Word only needs a tagged slot for pagination.
                png = work / f"summary-{index + 1}.png"
                with closing(page), closing(page.render(scale=0.25)) as bitmap:
                    bitmap.to_pil().save(png)
                pages.append(png)
                continue
            with closing(page), closing(page.render(scale=3, crop=(
                9 * 72 / 25.4, 14 * 72 / 25.4, 14 * 72 / 25.4, 14 * 72 / 25.4,
            ))) as bitmap:
                width, height = page.get_size()
                if abs(width - 1191) > 3 or abs(height - 842) > 3:
                    raise ValueError("Не удалось экспортировать сводную таблицу в альбомном формате A3.")
                png = work / f"summary-{index + 1}.png"
                bitmap.to_pil().save(png)
                pages.append(png)
    return pages


def check_office(path, titles=None, single=False, *, summary=False):
    """Check only the XML structure. Do not render or extract embedded images."""
    word = path.suffix.lower() == ".docx"
    label = "Word" if word else "Excel"
    try:
        with ZipFile(path) as archive:
            document = xml.fromstring(archive.read(DOCUMENT if word else "xl/workbook.xml"))
            if not word:
                sheets = document.findall("./{*}sheets/{*}sheet")
                if not any(sheet.get("state", "visible") == "visible" for sheet in sheets):
                    raise ValueError("В Excel нет видимых листов. Покажите лист со сводной таблицей и сохраните книгу.")
                return []
            for part in (CONTENT_TYPES, RELATIONSHIPS):
                xml.fromstring(archive.read(part))
            if document.find("w:body", NS) is None:
                raise ValueError("Не удалось прочитать текст Word. Сохраните файл как новый DOCX.")
            if titles:
                layout = prepare_layout(document, titles, single)
                if sys.platform == "linux":
                    for number, (block, _) in layout.items():
                        try:
                            page_size(offer_section(block))
                        except (TypeError, ValueError) as error:
                            raise ValueError(f"В Word не определён формат страницы раздела №{number}. "
                                             "Задайте размер бумаги и проверьте разрыв раздела.") from error
            if summary:
                headings = [p for p in document.findall("w:body/w:p", NS)
                            if paragraph_text(p).casefold() == "сводная таблица результатов конъюнктурного анализа"
                            and p.find("w:pPr/w:sectPr", NS) is not None]
                if len(headings) > 1:
                    raise ValueError("В Word несколько заголовков сводной таблицы. Оставьте один раздел для вставки Excel.")
            for part in archive.namelist():
                if not re.fullmatch(r"word/footer[^/]*\.xml", part):
                    continue
                footer = xml.fromstring(archive.read(part))
                fields = footer.xpath(".//w:instrText/text() | .//w:fldSimple/@w:instr", namespaces=NS)
                if re.search(r"\bPAGE\b", "".join(fields), re.I):
                    return []
            return ["В нижних колонтитулах Word не найден автоматический номер страницы. "
                    "Проверьте нумерацию. В Word её можно добавить через «Вставка → Номер страницы»."]
    except (OSError, KeyError, BadZipFile, xml.XMLSyntaxError, RuntimeError) as error:
        raise ValueError(f"Не удалось прочитать файл {label}. Откройте его в {label}, "
                         f"снимите защиту паролем и сохраните новую копию {path.suffix.upper()}.") from error


def check_pdfs(source_sections):
    errors = []
    for section, (_, offers) in source_sections.items():
        for offer in offers:
            try:
                with pdfium.PdfDocument(offer) as pdf:
                    if not len(pdf):
                        raise ValueError("нет страниц")
                    for page in pdf:
                        with closing(page):
                            if min(page.get_size()) <= 0:
                                raise ValueError("неверный размер страницы")
            except (OSError, ValueError, pdfium.PdfiumError) as error:
                reason = "нужен пароль" if "password" in str(error).lower() else "не удалось открыть все страницы"
                errors.append(f"Раздел №{section}, «{offer.name}» — {reason}.")
    if errors:
        remaining = f" Ещё файлов с ошибками: {len(errors)-8}." if len(errors) > 8 else ""
        raise ValueError(" ".join(errors[:8]) + remaining +
                         " Откройте эти PDF и сохраните их заново без защиты. Обработка страниц КП ещё не началась.")


def duplicate_offers(source_sections, fingerprints=None):
    import hashlib
    duplicates = []
    hashes = {}
    for section, (_, offers) in source_sections.items():
        for offer in offers:
            with offer.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()
            if fingerprints is not None:
                fingerprints[offer] = digest.hex()
            title = f"раздел №{section}, «{offer.name}»"
            if digest in hashes:
                duplicates.append(f"Одинаковые PDF: {hashes[digest]} и {title}. Оба оставлены в книге.")
            else:
                hashes[digest] = title
    return duplicates


def assemble(source, folder, output, *, approve, workbook=None, original=False):
    if source.suffix.lower() != ".docx" or not source.is_file():
        raise ValueError("Укажите существующий основной файл DOCX.")
    single, source_sections, empty = find_sections(folder)
    titles = {number: title for number, (title, _) in source_sections.items()}
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError(f"Папка результата уже существует: {output}")
    print("KAC:preflight", flush=True)
    preliminary = check_office(source, titles, single, summary=bool(workbook))
    for notice in preliminary:
        print("KAC:notice " + notice, flush=True)
    if workbook:
        check_office(workbook)
    check_pdfs(source_sections)
    from revision import order_warnings, Remark, split_notices
    fingerprints = {}
    duplicates = duplicate_offers(source_sections, fingerprints)
    entries = [(str(section),offer.name) for section,(_,files) in source_sections.items() for offer in files]
    duplicates.extend(order_warnings(dict(enumerate(entries,1))))
    for message in duplicates:
        print(("KAC:remark " if isinstance(message, Remark) else "KAC:notice ") + message, flush=True)
    with TemporaryDirectory(dir=output.parent, prefix=".kac-") as temporary:
        work = Path(temporary)
        result = work / "result"
        result.mkdir()
        if workbook:
            print("KAC:spreadsheet", flush=True)
        summary_pages = render_summary(workbook, work, result / "summary.xlsx", original=original) if workbook else []
        print("KAC:rendering", flush=True)
        sections = {}
        png_root = result / "Картинки"
        png_root.mkdir()
        tasks = [(section, offer) for section, (_, offers) in source_sections.items() for offer in offers]
        # PDFium is not thread safe. Consume results in the original order.
        with ProcessPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(render_cached, offer, png_root / f"Раздел {section}", fingerprints[offer])
                       for section, offer in tasks]
            for done, ((section, offer), future) in enumerate(zip(tasks, futures), 1):
                rows, cached = future.result()
                sections.setdefault(section, []).extend(rows)
                print("KAC:item " + json.dumps([done, len(tasks), section, offer.name, cached, len(rows)]), flush=True)
                if done == len(tasks) or tasks[done][0] != section:
                    print(f"Раздел {section} — {len(source_sections[section][1])} КП, {len(sections[section])} стр.")
        print("KAC:writing", flush=True)
        if empty:
            print(f"Разделы без PDF: {', '.join(map(str, empty))}.")
        if not approve and input("Собрать этот список? [д/н] ").strip().lower() not in {"д", "да", "y"}:
            return
        name = f"КАЦ — раздел {next(iter(sections))}" if single else "КАЦ — полный комплект"
        docx = result / f"{name}.docx"
        pdf = docx.with_suffix(".pdf")
        write_document(source, docx, titles, sections, single, summary_pages)
        print("Обновление оглавления и экспорт PDF…")
        warnings = preliminary + duplicates
        pages = check_pagination(sections, export(docx, pdf, work / "pages.json"), warnings)
        print("KAC:checking", flush=True)
        if summary_pages:
            restore_vector_summary(pdf, work / "summary.pdf", original=original, report=pages, warnings=warnings)
        if warnings:
            for category, messages in split_notices(warnings).items():
                if messages:
                    (result / f"{category}.json").write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
            for warning in warnings:
                print(warning)
        rows = [row for section_rows in sections.values() for row in section_rows]
        with pdfium.PdfDocument(pdf) as exported:
            if len(exported) < pages[-1]["physical"]:
                raise ValueError("В PDF отсутствуют страницы из отчёта экспорта.")
            if sys.platform == "linux":
                for (_, _, png), item in zip(rows, pages, strict=True):
                    with Image.open(png) as image, closing(exported[item["physical"] - 1]) as page:
                        if (image.width > image.height * 1.10) != (page.get_width() > page.get_height()):
                            raise ValueError(f"Неверная ориентация страницы PDF {item['physical']}.")
        from revision import index_assembled
        index_assembled(pdf, rows, pages)
        with (result / "Страницы КП.csv").open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(["Раздел", "Файл КП", "Страница КП", "Страница PDF", "Номер на листе", "Изображение"])
            for (offer, number, image), page in zip(rows, pages, strict=True):
                writer.writerow([page["section"], offer, number, page["physical"],
                                 page["printed"], str(image.relative_to(result))])
        result.rename(output)
    print(f"Готово: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docx", type=Path, nargs="?")
    parser.add_argument("folder", type=Path, nargs="?", help="Папка прайс-листов или одного раздела")
    parser.add_argument("-o", "--output", type=Path, help="Новая папка результата")
    parser.add_argument("--original-xlsx", action="store_true", help="Сохранить настройки печати исходной книги")
    parser.add_argument("--xlsx", type=Path, help="Книга сводной таблицы")
    parser.add_argument("-y", "--yes", action="store_true", help="Собрать показанный список без подтверждения")
    args = parser.parse_args()
    try:
        docx = args.docx or Path(input("Путь к основному DOCX: ").strip().strip('"'))
        folder = args.folder or Path(input("Путь к папке прайс-листов или раздела: ").strip().strip('"'))
        output = args.output or Path(input("Путь к новой папке результата: ").strip().strip('"'))
        assemble(docx.resolve(), folder.resolve(), output.resolve(), approve=args.yes,
                 workbook=args.xlsx.resolve() if args.xlsx else None, original=args.original_xlsx)
    except (KeyError, xml.XMLSyntaxError, BadZipFile):
        print("Ошибка: Не удалось прочитать структуру DOCX или XLSX. Откройте документы в Office и сохраните новые копии без пароля.", file=sys.stderr)
        return 1
    except subprocess.SubprocessError as error:
        kind = "таблицу Excel" if ".xlsx" in str(error) else "документ Word"
        print(f"Ошибка: Не удалось перевести {kind} в PDF. Проверьте открытие и предварительный просмотр печати исходника.", file=sys.stderr)
        return 1
    except (OSError, ValueError, EOFError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
