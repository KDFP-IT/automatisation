"""Read existing KAC page tags and update only identifiable page numbers."""
from contextlib import closing
from pathlib import Path
import ctypes
import subprocess

from pypdf import PdfReader
from pypdf.generic import NameObject, TextStringObject
import pypdfium2 as pdfium


def offers(path, book):
    result = {}
    if "/StructTreeRoot" in book.root_object:
        from assemble import tagged_offer_pages
        for row in tagged_offer_pages(path, names=True):
            i = row["physical"]
            if i in result or not row["name"]:
                raise ValueError("Две метки КП на одном листе или нет имени. Проверьте разделители в Word.")
            result[i] = (str(row["section"]), row["name"])
    for i, page in enumerate(book.pages, 1):
        if "/KacOffer" in page and "/KacSection" in page:
            result[i] = (str(page["/KacSection"]), str(page["/KacOffer"]))
    return result


def split_scan_paragraph(node):
    """Preserve Word's page boundaries for full-sheet scans in a single paragraph."""
    from copy import deepcopy
    from assemble import NS, qname, xml
    runs = node.findall("w:r", NS)
    trailing = []
    while runs and runs[-1].find("w:br", NS) is not None and all(
            part.tag in (qname("w","br"),qname("w","rPr")) for part in runs[-1]):
        trailing.insert(0, runs.pop())
    if len(runs) < 2 or any(c.tag not in (qname("w","pPr"),qname("w","r")) for c in node):
        return False
    for run in runs:
        extent = run.find("w:drawing/wp:inline/wp:extent", NS)
        if (extent is None or min(int(extent.get(k, 0)) for k in ("cx","cy")) < 4000000
                or len(run.findall("w:drawing", NS)) != 1
                or run.find("w:t", NS) is not None or run.find("w:br", NS) is not None):
            return False
    props = node.find("w:pPr", NS)
    if props is None:
        props = xml.Element(qname("w","pPr"))
        node.insert(0, props)
    section = props.find("w:sectPr", NS)
    if section is not None:
        props.remove(section)
    previous = node
    for run in runs[1:]:
        paragraph = xml.Element(qname("w","p"))
        copy = deepcopy(props)
        if copy.find("w:pageBreakBefore", NS) is None:
            copy.insert(0, xml.Element(qname("w","pageBreakBefore")))
        paragraph.append(copy)
        paragraph.append(run)
        previous.addnext(paragraph)
        previous = paragraph
    previous.extend(trailing)
    if section is not None:
        previous[0].append(section)
    return True


def continue_word_numbers(source):
    """Continue numbering through the price lists in the private upload only."""
    from zipfile import ZipFile
    from assemble import DOCUMENT, DIVIDER, NS, paragraph_text, qname, xml

    start = qname("w", "start")
    with ZipFile(source) as archive:
        root = xml.fromstring(archive.read(DOCUMENT))
        earlier_start = changed = appendix = split = False
        for node in list(root.find("w:body", NS)):
            if node.tag == qname("w", "p") and DIVIDER.match(paragraph_text(node)):
                if node.find("w:pPr/w:sectPr", NS) is not None:
                    appendix = True
            section = node if node.tag == qname("w", "sectPr") else node.find("w:pPr/w:sectPr", NS)
            if appendix and node.tag == qname("w","p"):
                split |= split_scan_paragraph(node)
            if section is None:
                continue
            numbering = section.find("w:pgNumType", NS)
            if numbering is None or start not in numbering.attrib:
                continue
            if appendix and earlier_start:
                del numbering.attrib[start]
                changed = True
            earlier_start = True
        if not (changed or split):
            return False
        tmp = source.with_suffix(".tmp")
        with ZipFile(tmp, "w") as out:
            for part in archive.infolist():
                data = (xml.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
                        if part.filename == DOCUMENT else archive.read(part))
                out.writestr(part, data)
    tmp.replace(source)
    return changed


def trim_word_padding(path, book):
    """Writer can append a parity page containing only its line-width command."""
    from pypdf import PdfWriter
    last = len(book.pages) - 1
    page = book.pages[last]
    if not last or page.get("/Annots") or page.get("/KacOffer") or page.get("/KacSummary"):
        return book
    if not page.get("/Contents") or page.get_contents().get_data().strip() != b"0.1 w":
        return book
    if any(n == last+1 for _,n,_ in internal_links(book,last)):
        return book
    def points_here(items):
        return any(points_here(t) if isinstance(t,list) else book.get_destination_page_number(t)==last
                   for t in items)
    if points_here(book.outline) or points_here(book.named_destinations.values()):
        return book
    writer = PdfWriter(clone_from=book)
    writer.remove_page(last)
    with path.with_suffix(".trim.pdf").open("wb") as stream:
        writer.write(stream)
    path.with_suffix(".trim.pdf").replace(path)
    return PdfReader(path)


def inspect_book(folder):
    source = folder / "book.docx"
    path = folder / "book.pdf"
    normalized = False
    if source.exists():
        try:
            normalized = continue_word_numbers(source)
            subprocess.run(["/usr/bin/python3", str(Path(__file__).with_name("export-libreoffice.py")),
                            str(source), str(path), str(folder)], check=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Не удалось открыть Word. Сохраните копию DOCX без пароля или загрузите PDF.") from error
    try:
        book = PdfReader(path)
        if book.is_encrypted or not len(book.pages):
            raise ValueError
        if source.exists():
            book = trim_word_padding(path, book)
        mapping = offers(path, book)
    except Exception as error:
        raise ValueError("Не удалось прочитать страницы КАЦ. Проверьте открытие файла и сохраните копию без защиты.") from error
    groups = []
    for i, (section, name) in sorted(mapping.items()):
        if groups and groups[-1]["last"] == i - 1 and (groups[-1]["section"], groups[-1]["name"]) == (section, name):
            groups[-1]["last"] = i
        else:
            groups.append(dict(section=section, name=name, first=i, last=i))
    sheets = sorted(summary_pages(path, book))
    after = None
    if not sheets:
        # Only suggest a location if a price list heading actually exists.
        def headings(items):
            for entry in items:
                if isinstance(entry, list):
                    yield from headings(entry)
                elif "ПРАЙС" in entry.title.upper() and "КАЦ" in entry.title.upper():
                    yield book.get_destination_page_number(entry)
        after = min((n for n in headings(book.outline) if n and n > 0 and (not groups or n < groups[0]["first"]-1)), default=None)
    return dict(pages=len(book.pages), offers=groups, word=source.exists(),
                summaryPages=sheets, summaryAfter=after, normalized=normalized)


def validate_summary(edits, catalog):
    sheets = set(catalog.get("summaryPages", []))
    for edit in edits:
        if not edit.get("summary"):
            continue
        first, last = edit["first"], edit["last"]
        insert = edit["action"] == "insert"
        if insert and sheets:
            raise ValueError("В книге уже есть сводная таблица. Выберите замену.")
        if not insert and not all(first <= n <= last for n in sheets):
            raise ValueError("Укажите весь диапазон сводной таблицы, включая все найденные листы.")
        for offer in catalog["offers"]:
            if (offer["first"] <= first < offer["last"] if insert else
                    first <= offer["last"] and last >= offer["first"]):
                raise ValueError("Сводная таблица не должна разделять или заменять КП. Проверьте диапазон.")


def internal_links(book, stop):
    for i in range(stop):
        for ref in (book.pages[i]["/Annots"] if "/Annots" in book.pages[i] else []):
            annot = ref.get_object()
            if annot.get("/Subtype") != "/Link" or "/Rect" not in annot:
                continue
            action = annot["/A"] if "/A" in annot else {}
            dest = annot.get("/Dest") or action.get("/D")
            if isinstance(dest, str):
                target = book.named_destinations.get(dest)
                n = book.get_destination_page_number(target) if target else None
            elif isinstance(dest, list) and dest:
                n = book.get_page_number(dest[0].get_object())
            else:
                continue
            if n is not None and n >= 0:
                yield i + 1, n + 1, tuple(map(float, annot["/Rect"]))


def in_table_cell(page, bounds):
    """Reject numbers enclosed by the grid of a spreadsheet near the footer."""
    x, y, right, top = bounds
    middle = (y + top) / 2
    edges = [obj.get_bounds() for obj in page.get_objects(filter=[2], max_depth=1)
             if obj.get_bounds()[1] < top + 60 and obj.get_bounds()[2] >= x - 150]
    vertical = [(l+r)/2 for l,b,r,t in edges if r-l <= 3 and b < middle < t]
    if not any(v < x for v in vertical) or not any(v > right for v in vertical):
        return False
    horizontal = [(b+t)/2 for l,b,r,t in edges if t-b <= 3 and l < x and r > right]
    return any(h < y for h in horizontal) and any(h > top for h in horizontal)


def footer_numbers(path, start):
    numbers = {}
    with pdfium.PdfDocument(path) as doc:
        for i in range(start, len(doc) + 1):
            with closing(doc[i - 1]) as page, closing(page.get_textpage()) as text:
                candidates = []
                for obj in page.get_objects(filter=[1], max_depth=1):
                    if obj.get_bounds()[3] > 58 or obj.get_bounds()[0] < page.get_width()-95:
                        continue
                    obj.textpage = text
                    value = obj.extract().strip()
                    if value.isdecimal() and len(value) <= 6 and not in_table_cell(page, obj.get_bounds()):
                        candidates.append((int(value), obj.get_matrix().get()[4:], obj.get_font_size()))
                if len(candidates) == 1:
                    numbers[i] = candidates[0]
    return numbers


def contents(path, book):
    """Match the printed column to live destinations, including wrapped headings."""
    grouped = {}
    for page, target, rect in internal_links(book, len(book.pages)):
        if rect[2] - rect[0] > 100:
            grouped.setdefault((page, target), []).append(rect)
    with pdfium.PdfDocument(path) as doc:
        for i in sorted({key[0] for key in grouped}):
            with closing(doc[i-1]) as page, closing(page.get_textpage()) as text:
                digits = []
                for obj in page.get_objects(filter=[1], max_depth=1):
                    obj.textpage = text
                    value = obj.extract().strip()
                    if value.isdecimal():
                        digits.append((obj.get_bounds(), int(value)))
                for (source, target), rects in grouped.items():
                    if source != i:
                        continue
                    for l, b, r, t in sorted(rects, key=lambda a:a[1]):
                        hits = [(x, v) for (x,y,right,top),v in digits
                                if b <= (y+top)/2 <= t and r-30 < right <= r+2]
                        if hits:
                            yield i, target, max(hits)[1], (r-32,b,r+2,t)
                            break


def verify_revision(path, expected, links):
    numbers = footer_numbers(path, 1)
    for i, value in expected.items():
        if numbers.get(i, (None,))[0] != value:
            raise ValueError(f"Страница PDF {i}. Не удалось подтвердить номер {value} после правки.")
    if links:
        actual = {(i,target,value) for i,target,value,_ in contents(path, PdfReader(path))}
        for i,target,value in links:
            if (i,target,value) not in actual:
                raise ValueError(f"Содержание на странице {i}. Не подтверждён переход на страницу PDF {target} с номером {value}.")


class Remark(str):
    """Informational message. Other messages require review before release."""


def split_notices(messages):
    groups = {"warnings": [], "remarks": []}
    for message in messages:
        groups["remarks" if isinstance(message, Remark) else "warnings"].append(str(message))
    return groups


def order_warnings(mapping):
    from kac_names import OFFER_NAME
    last = {}
    seen = {}
    for i, (section, name) in sorted(mapping.items()):
        if mapping.get(i-1) == (section, name):
            continue
        match = OFFER_NAME.match(Path(name).stem)
        if not match:
            yield Remark(f"Раздел №{section}, стр. {i}. В имени файла «{name}» не найден номер КП. Для проверки порядка укажите его в начале имени, например «КП {section}.1 Поставщик.pdf». Нумерацию страниц это не меняет.")
            continue
        number = tuple(map(int,match[1].split(".")))
        prior = last.get(section)
        if (section,number) in seen:
            yield f"Раздел №{section}. Номер КП {match[1]} повторяется на стр. {seen[section,number]} и {i}."
        elif prior:
            prev, old = prior
            if number < prev:
                yield f"Раздел №{section}, стр. {i}. Нарушен порядок КП. После {old} идёт {match[1]}."
            elif number[:-1] == prev[:-1] and number[-1] > prev[-1]+1:
                yield Remark(f"Раздел №{section}, стр. {i}. Возможен пропуск между КП {old} и {match[1]}.")
        seen[section,number] = i
        last[section] = number, match[1]


def page_sample(page):
    # Compare the embedded offer without the KAC letterhead and footer.
    from PIL import Image, ImageOps
    width,height=page.get_size()
    with closing(page.render(scale=950/max(width,height))) as bitmap:
        image=bitmap.to_pil().convert("L")
    if not page.get_rotation():
        boxes=[o.get_bounds() for o in page.get_objects(filter=[3],max_depth=1)]
        large=[box for box in boxes if (box[2]-box[0])*(box[3]-box[1]) > width*height*.42]
        if len(large)==1 and len(boxes)<=2 and large[0][1]>70 and large[0][3]<height-35:
            x,y,r,t=large[0]
            s=image.width/width
            image=image.crop((round(x*s),round((height-t)*s),round(r*s),round((height-y)*s)))
        else:
            image.paste(255,(int(image.width*.84),int(image.height*.934),image.width,image.height))
    ink=ImageOps.invert(image).point(lambda v:max(0,v-32))
    bounds=ink.point(lambda v:255 if v>60 else 0).getbbox()
    if not bounds:
        return None
    return ink.crop(bounds).resize((80,100), Image.Resampling.BOX)


def similar(a,b):
    from PIL import ImageChops,ImageStat
    if a is None or b is None:
        return False
    energy=sum(ImageStat.Stat(im).sum2[0] for im in (a,b))
    return energy>10000 and ImageStat.Stat(ImageChops.difference(a,b)).sum2[0]<energy*.23


def offer_image(page):
    """Render the commercial offer alone at a bounded resolution."""
    width, height = page.get_size()
    boxes = [o.get_bounds() for o in page.get_objects(filter=[3], max_depth=1)]
    large = [(x,y,r,t) for x,y,r,t in boxes if (r-x)*(t-y) > width*height*.42]
    crop = (0,0,0,0)
    if not page.get_rotation() and len(large)==1 and len(boxes)<=2:
        x,y,r,t = large[0]
        if y>70 and t<height-35:
            crop = (max(0,x), y, max(0,width-r), height-t)
    scale = min(4, 2400/max(width-crop[0]-crop[2],height-crop[1]-crop[3]))
    with closing(page.render(scale=scale, crop=crop)) as bitmap:
        return bitmap.to_pil().convert('L')


def read_candidate(doc, index):
    import shutil
    from PIL import ImageOps
    from assemble import tesseract_result
    with closing(doc[index]) as page:
        image = offer_image(page)
    bounds = image.point(lambda v: 255 if v<140 else 0).getbbox()
    if not bounds:
        return None, []
    x,y,r,t = bounds
    normalized = ImageOps.invert(image.crop(bounds).resize((1200,1600)))
    words = []
    executable = shutil.which('tesseract')
    if executable:
        data = tesseract_result(image, executable, 'rus+eng', '6', 'tsv')
        for line in data.decode('utf8','replace').splitlines()[1:]:
            fields = line.split('\t',11)
            if len(fields)!=12 or fields[0]!='5':
                continue
            left,top,w,h = map(int, fields[6:10])
            value = fields[11].strip(' |')
            if value and any(c.isalnum() for c in value):
                words.append(((left-x)/(r-x),(top-y)/(t-y),(left+w-x)/(r-x),
                              (top+h-y)/(t-y),value))
    return normalized, words


def matching_details(left, right):
    """Corroborate aligned scans using independent document and price fields."""
    import re
    def fields(words):
        dates, ids, amounts = [], [], set()
        for _, top, _, bottom, word in words:
            value = word.strip(".,:;()[]№")
            middle = (top + bottom) / 2
            if top < .35 and re.fullmatch(r"\d{2}[./-]\d{2}[./-]\d{2,4}", value):
                dates.append((middle, value))
            elif top < .35 and re.fullmatch(r"\d{2,}[/\-]\d{2,}", value):
                ids.append((middle, value))
            elif re.fullmatch(r"\d+[.,]\d{2}", value):
                amounts.add(value.replace(".", ","))
        headers = {(num, date) for y, date in dates for pos, num in ids if abs(pos-y) < .012}
        return headers, amounts

    headers, amounts = fields(left)
    other_headers, other_amounts = fields(right)
    if len(headers) != 1 or len(other_headers) != 1:
        return None
    if headers != other_headers:
        return 'uncertain', 'Номер или дата КП прочитаны по-разному. Сверьте реквизиты.'
    common = amounts & other_amounts
    def largest(values):
        return max(int(v.replace(",", "")) for v in values)
    if (len(common) >= 6 and len(common) >= .75 * min(len(amounts), len(other_amounts))
            and largest(amounts) == largest(other_amounts)):
        number, date = next(iter(headers))
        return 'same', f"Совпали номер КП {number}, дата {date} и денежные значения в таблице ({len(common)})."
    if amounts and other_amounts and largest(amounts) != largest(other_amounts):
        return 'uncertain', 'Распознанные суммы различаются. Сверьте цены и итог КП.'


def compare_candidates(old, new):
    """Require local ink differences as well as a difference in the words."""
    import re
    from collections import Counter
    from PIL import Image, ImageChops, ImageFilter
    a, left = old
    b, right = new
    if not left or not right:
        return 'uncertain', 'Не удалось прочитать текст для сверки.'
    def difference(x,y):
        nearby = y.filter(ImageFilter.MaxFilter(5))
        return ImageChops.subtract(x,nearby).point(lambda v:255 if v>90 else 0)
    mask = ImageChops.lighter(difference(a,b),difference(b,a))
    tiles = mask.resize((50,64), Image.Resampling.BOX)
    changed = tiles.point(lambda v:255 if v>=4 else 0).getbbox()
    def tokens(words):
        return Counter(w.casefold() for *_,w in words if len(w)>1)
    first, second = tokens(left), tokens(right)
    common = sum((first & second).values())
    overlap = 2*common/max(1,sum(first.values())+sum(second.values()))
    if common<6:
        return 'uncertain', 'Недостаточно читаемого текста для уверенного сравнения.'
    if not changed:
        if overlap >= .55:
            details = matching_details(left, right)
            if details:
                return details
        if overlap>=.65:
            return 'same','Существенных отличий в тексте и изображении не обнаружено.'
        return 'uncertain','Текст прочитан по-разному. Сверьте оригиналы.'
    if overlap<.35:
        return 'different',''
    x,y,r,t = changed
    if r-x>24 or t-y>10:
        return 'changed','Различаются несколько участков. Проверьте таблицу и реквизиты.'
    # Use the actual changed ink, not the full tiles crossing adjacent rows.
    start, end = y*25, t*25
    ink = mask.crop((x*24,start,r*24,end)).getbbox()
    center = (start+(ink[1]+ink[3])/2)/1600
    def nearby(words):
        return ' '.join(s for l,u,v,d,s in words if
                        v>x/50-.008 and l<r/50+.008 and u-.002<=center<=d+.002)[:120]
    before, after = nearby(left), nearby(right)
    if not before or not after or before==after:
        return 'uncertain','Внешний вид различается. Проверьте данные на листе.'
    for title,pattern in (('Дата',r'\b\d{2}[./-]\d{2}[./-]\d{2,4}\b'),
                          ('Числовое значение',r'(?<![\d.,])\d+[,.]\d{2}\b')):
        values = [re.findall(pattern,s) for s in (before,after)]
        if all(len(v)==1 for v in values) and values[0]!=values[1]:
            return 'changed',f'{title} в книге «{values[0][0]}», в новом PDF «{values[1][0]}».'
    return 'changed',f'В книге «{before}», в новом PDF «{after}».'


def duplicate_pages(path, mapping, incoming_path, label="", excluded=()):
    if not mapping:
        return
    from functools import lru_cache
    from collections import defaultdict
    matches = defaultdict(list)
    with pdfium.PdfDocument(incoming_path) as doc, pdfium.PdfDocument(path) as book:
        incoming = []
        for i in range(len(doc)):
            with closing(doc[i]) as page:
                incoming.append(page_sample(page))
        # Never retain scan data across requests.
        read = lru_cache(maxsize=6)(read_candidate)
        for i,(section,name) in sorted(mapping.items()):
            if i in excluded:
                continue
            with closing(book[i-1]) as page:
                sample = page_sample(page)
            for j,other in enumerate(incoming,1):
                if not similar(sample,other):
                    continue
                state,reason = compare_candidates(read(book,i-1),read(doc,j-1))
                if state!='different':
                    matches[section,name].append((i,j,state,reason))
        read.cache_clear()
    for (section,name), hits in matches.items():
        pages = sorted(i for i,v in mapping.items() if v==(section,name))
        title = f'Раздел №{section}, «{name}»'
        pairs = [(i,j) for i,j,state,_ in hits if state=='same']
        if len(incoming)==len(pages) and pairs==list(zip(pages,range(1,len(pages)+1))) and len(pairs)==len(hits):
            span = str(pages[0]) if len(pages)==1 else f'{pages[0]}–{pages[-1]}'
            reason = hits[0][3] if len(hits) == 1 else 'Совпали все листы.'
            yield (f'Вероятный полный дубль. {title}, стр. {span} исходной книги и «{label or incoming_path.name}». '
                   f'{reason} Проверьте, нужно ли оставлять обе копии.')
            continue
        for i,j,state,reason in hits:
            message = {'same':'Похожий лист', 'uncertain':'Проверьте сходство',
                       'changed':'Похожее КП с отличиями'}[state]
            detail = f'{message}. {title}, стр. {i} исходной книги и лист {j} нового PDF. {reason}'
            yield Remark(detail) if state == 'changed' else detail

def verify_outline(path, expected=None, targets=None):
    book=PdfReader(path)
    mapping=offers(path,book)
    if expected is not None and mapping!=expected:
        raise ValueError("После записи изменились границы КП. Проверьте исходную книгу.")
    actual=[]
    def visit(items):
        for entry in items:
            if isinstance(entry,list):
                visit(entry)
            else:
                index=book.get_destination_page_number(entry)
                if index is None or not 0<=index<len(book.pages):
                    raise ValueError(f"Закладка «{entry.title}» ведёт на отсутствующую страницу.")
                actual.append((entry.title,index+1))
    visit(book.outline)
    if targets is not None and actual!=targets:
        raise ValueError("Не все закладки ведут на нужные страницы.")
    if mapping:
        for n,offer in mapping.items():
            if mapping.get(n-1)!=offer and (Path(offer[1]).stem,n) not in actual:
                raise ValueError(f"Не подтверждена закладка «{offer[1]}» на стр. {n}.")


def rebuild_outline(writer, mapping):
    """Replace exported field numbers with one destination per commercial offer."""
    import re
    first_sheet = next((i for i, page in enumerate(writer.pages) if page.get("/KacSummary")), None)
    if not mapping:
        if first_sheet is None:
            return
        # Manually filled Word books have headings but no individual offer tags.
        # Keep their named hierarchy, discarding Writer's stale page-field labels.
        def named(items):
            result = []
            for item in items:
                if isinstance(item, list):
                    if result:
                        result[-1][2].extend(named(item))
                    continue
                title = item.title.strip()
                index = writer.get_destination_page_number(item)
                if title and not title.isdecimal() and title != "Сводная таблица" and index is not None and index >= 0:
                    result.append((title, index, []))
            return result

        entries = named(writer.outline)
        entries.append(("Сводная таблица", first_sheet, []))
        writer.root_object.pop("/Outlines", None)
        targets = []

        def write(items, parent=None):
            for title, index, children in sorted(items, key=lambda row: row[1]):
                ref = writer.add_outline_item(title, index, parent=parent)
                targets.append((title, index + 1))
                write(children, ref)

        write(entries)
        return targets
    headings = {}
    groups = {}
    def visit(items):
        for entry in items:
            if isinstance(entry, list):
                visit(entry)
                continue
            title = " ".join(entry.title.split())
            page = writer.get_destination_page_number(entry)
            if page is None or page < 0 or not title or title.isdecimal() or page+1 in mapping:
                continue
            match = re.search(r'РАЗДЕЛУ\s+КАЦ\s*№\s*(\d+)', title, re.I)
            if match:
                groups[match[1]] = page
            headings.setdefault(page, title)
    visit(writer.outline)
    if first_sheet is not None:
        headings.setdefault(first_sheet, "Сводная таблица")
    writer.root_object.pop("/Outlines", None)
    targets = []
    parents = {}
    previous = None
    for i, page in enumerate(writer.pages):
        if i in headings:
            targets.append((headings[i],i+1))
            parents[i] = writer.add_outline_item(headings[i], i)
        offer = mapping.get(i+1)
        if offer and offer != previous:
            section, name = offer
            parent = groups.setdefault(section, i)
            if parent not in parents:
                targets.append((f"Раздел №{section}",i+1))
                parents[parent] = writer.add_outline_item(f"Раздел №{section}", i)
            targets.append((Path(name).stem,i+1))
            writer.add_outline_item(Path(name).stem, i, parent=parents[parent])
        previous = offer
    return targets


def index_assembled(path, rows, pages):
    from pypdf import PdfWriter
    writer = PdfWriter(clone_from=PdfReader(path))
    mapping = {}
    for (name, _, _), item in zip(rows, pages, strict=True):
        n = item['physical']
        section = str(item['section'])
        mapping[n] = (section, str(name))
        writer.pages[n-1][NameObject('/KacSection')] = TextStringObject(section)
        writer.pages[n-1][NameObject('/KacOffer')] = TextStringObject(str(name))
    targets = rebuild_outline(writer, mapping)
    temp = path.with_suffix('.index.pdf')
    writer.write(temp)
    verify_outline(temp, mapping, targets)
    temp.replace(path)


def numeral_font(doc):
    for i in range(min(len(doc), 12)):
        with closing(doc[i]) as page:
            for obj in page.get_objects(filter=[1], max_depth=1):
                if obj.get_font().get_base_name().split('+')[-1] in ('TimesNewRomanPSMT','TimesNewRoman'):
                    return pdfium.raw.FPDFTextObj_GetFont(obj)
    return None


def incoming_offer(mapping, edit):
    first, last, added = edit["start"], edit["last"], edit["added"]
    insertion, label = edit["insertion"], edit["label"]
    selected = {mapping.get(n) for n in range(first, last + 1)}
    old = mapping.get(first) if len(selected) == 1 else None
    if first > last:
        old = mapping.get(last)
        if insertion == "new":
            if old and old == mapping.get(first):
                raise ValueError("Новое КП нельзя вставить между листами одного предложения. Выберите последний лист КП.")
            old = old or mapping.get(first)
            if not old or not label:
                raise ValueError("Не удалось определить раздел. Выберите КП из списка и добавьте файл после него.")
            if any(mapping.get(i)==(old[0],label) for i in (first,last)):
                raise ValueError("У соседнего КП такое же имя. Укажите отдельный номер и имя для нового КП.")
        elif insertion == "continue" and not old:
            raise ValueError("Выберите лист существующего КП, которое нужно продолжить.")
    elif added and len(selected)>1 and any(selected):
        raise ValueError("Для замены выберите листы одного КП.")
    if old:
        whole = insertion == "new" if first > last else mapping.get(first-1) != old and mapping.get(last+1) != old
        return old[0], label if label and whole else old[1]


def group_page_content(writer, page):
    """Keep clip paths, transparency and graphics state together during scaling."""
    from pypdf.generic import DecodedStreamObject, DictionaryObject, RectangleObject
    stream = page.get_contents()
    if stream is None:
        return
    form = DecodedStreamObject()
    form.set_data(stream.get_data())
    form[NameObject("/Type")] = NameObject("/XObject")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/BBox")] = RectangleObject(page.cropbox)
    form[NameObject("/Resources")] = page.get("/Resources", DictionaryObject())
    if "/Group" in page:
        form[NameObject("/Group")] = page.pop("/Group")
    resources = DictionaryObject()
    resources[NameObject("/XObject")] = DictionaryObject({
        NameObject("/OfferSheet"): writer._add_object(form.flate_encode())
    })
    content = DecodedStreamObject()
    content.set_data(b"q /OfferSheet Do Q\n")
    page[NameObject("/Resources")] = resources
    page[NameObject("/Contents")] = writer._add_object(content)


def summary_pages(path, book):
    result = {i for i, page in enumerate(book.pages, 1) if page.get("/KacSummary")}
    if "/StructTreeRoot" in book.root_object:
        from assemble import tagged_offer_pages
        result.update(row["physical"] for row in tagged_offer_pages(path, summary=True))
    return result


def plan_summary_numbers(path, targets, numbers, delta, changes, expected, notices):
    """Use only the free right margin, leaving the Excel print layout intact."""
    if not targets:
        return
    with pdfium.PdfDocument(path) as doc:
        for index, dest in targets.items():
            value = dest + delta
            existing = numbers.get(index)
            if existing:
                if existing[0] != value:
                    changes.setdefault(dest, []).append((existing[0], value, None))
            else:
                with closing(doc[index-1]) as page:
                    w, h = page.get_size()
                    free = False
                    if not page.get_rotation() and w > 110 and h > 90:
                        for right, y in ((27, 24), (12, 12)):
                            x = w - right - 4.5 * len(str(value))
                            with closing(page.render(scale=2, crop=(x-3, y-4, right-3, h-y-11))) as area:
                                if area.to_pil().convert("L").getextrema()[0] >= 245:
                                    free = True
                                    break
                    if not free:
                        notices.append(f"Страница PDF {dest}. Не удалось безопасно поставить номер {value} "
                                       "в нижнем правом углу. Проверьте свободное место.")
                        continue
                    changes.setdefault(dest, []).append((None, value, ("summary", x, y)))
            expected[dest] = value


def plan_revision(path, book, writer, edits, positions, notices, expected, links, outline, refresh=None):
    mapping = offers(path, book)
    changed = {i for edit in edits for i in range(edit["start"], edit["last"] + 1)}
    retained = {i: info for i, info in mapping.items() if i not in changed}
    new = {positions[i]: info for i, info in retained.items()}
    for edit in edits:
        if not edit["added"]:
            continue
        try:
            info = None if edit.get("summary") else incoming_offer(mapping, edit)
        except ValueError as exc:
            raise ValueError(f"Действие {edit['index']}. {exc}") from exc
        for n in range(edit["dest"], edit["dest"] + edit["added"]):
            if info:
                new[n] = info
            else:
                for key in ("/KacSection", "/KacOffer"):
                    writer.pages[n-1].pop(key, None)
    new = dict(sorted(new.items()))
    for n, (section, name) in new.items():
        page = writer.pages[n - 1]
        page[NameObject("/KacSection")] = TextStringObject(section)
        page[NameObject("/KacOffer")] = TextStringObject(name)
    summary = summary_pages(path, book)
    targets = {i: positions[i] for i in sorted(summary) if i not in changed}
    sheets = set(targets.values())
    for edit in edits:
        if edit.get("summary"):
            sheets.update(range(edit["dest"], edit["dest"] + edit["added"]))
    for dest in sheets:
        writer.pages[dest-1][NameObject("/KacSummary")] = TextStringObject("1")
    outline.update(expected=new, targets=rebuild_outline(writer, new))
    if notices is None:
        notices = []
    notices.extend(order_warnings(new))
    for section in sorted({v[0] for v in mapping.values()} - {v[0] for v in new.values()}):
        notices.append(f"В разделе №{section} больше нет КП. Проверьте заголовок раздела.")
    toc = list(contents(path, book))
    for i, target, _, _ in toc:
        if i in changed:
            raise ValueError("В выбранном диапазоне само содержание. Измените его в исходном Word и пересоберите книгу.")
        if target not in positions:
            raise ValueError(f"Лист {target} — начало раздела в содержании. Сохраните заголовок или пересоберите структуру в Word.")
    for edit in edits:
        if edit["added"] and not edit.get("summary"):
            prefix = f"Действие {edit['index']}. " if len(edits) > 1 else ""
            for msg in duplicate_pages(path, mapping, path.with_name(edit["file"]), edit["label"], changed):
                notices.append(Remark(prefix + msg) if isinstance(msg, Remark) else prefix + msg)
    numbers = footer_numbers(path, 1)
    if refresh is not None:
        from collections import Counter
        if refresh:
            start = refresh["start"]
            delta = refresh["number"] - start
        else:
            votes = Counter(num-i for i,(num,_,_) in numbers.items() if i not in summary)
            if not votes or votes.most_common(1)[0][1] <= sum(votes.values()) / 2:
                raise ValueError("Не удалось определить нумерацию. Укажите первый нумеруемый лист PDF и его номер.")
            delta = votes.most_common(1)[0][0]
            start = min(i for i,(num,_,_) in numbers.items() if num == i + delta)
        changes = {}
        if not toc:
            notices.append("Содержание со ссылками не найдено. Проверьте его вручную.")
        for i, target, value, rect in toc:
            if target < start:
                notices.append(f"Переход на лист PDF {target} ведёт до начала нумерации. Проверьте содержание.")
                continue
            number = target + delta
            links.append((i, target, number))
            if number != value:
                changes.setdefault(i, []).append((value, number, rect))
        plan_summary_numbers(path, {i:i for i in range(start,len(book.pages)+1)},
                             numbers, delta, changes, expected, notices)
        return changes
    if len(numbers) < 2:
        notices.append("Не найдена сквозная нумерация. Для автоматического пересчёта используйте PDF из сборки КАЦ.")
        return {}
    offsets = {num-i for i,(num,_,_) in numbers.items() if i not in summary}
    if not offsets:
        notices.append("Для сквозной нумерации нужны номера страниц за пределами сводной таблицы.")
        return {}
    if len(offsets) != 1:
        from collections import Counter
        usual = Counter(num-i for i,(num,_,_) in numbers.items()).most_common(1)[0][0]
        examples = [f"стр. PDF {i} — номер {num}" for i,(num,_,_) in numbers.items() if num-i != usual]
        raise ValueError("Нумерация исходной книги неоднозначна. Проверьте колонтитулы: " + ", ".join(examples[:5]) + ".")
    delta = offsets.pop()
    start = min(numbers)
    changes = {}
    if not toc:
        notices.append("В PDF не найдено содержание со ссылками. Проверьте содержание вручную.")
    for i,target,value,rect in toc:
        source, dest = positions[i], positions[target]
        number = dest + delta
        links.append((source,dest,number))
        if number != value:
            changes.setdefault(source, []).append((value,number,rect))
    plan_summary_numbers(path, targets, numbers, delta, changes, expected, notices)
    missing = []
    for i in range(start,len(book.pages)+1):
        if i in changed or i in summary:
            continue
        dest = positions[i]
        if i not in numbers:
            missing.append(dest)
            continue
        expected[dest] = dest + delta
        if dest != i:
            changes.setdefault(dest, []).append((i+delta,dest+delta,None))
    if missing:
        from itertools import groupby
        spans = []
        for _, group in groupby(enumerate(missing), key=lambda pair: pair[1]-pair[0]):
            pages = [n for _, n in group]
            spans.append(str(pages[0]) if len(pages)==1 else f"{pages[0]}–{pages[-1]}")
        notices.append("Страницы PDF " + ", ".join(spans) + ". Отдельные номера в колонтитулах не найдены. "
                       "Листы учтены в общем количестве, их содержимое оставлено без изменений.")
    for edit in edits:
        if edit.get("summary"):
            source = path.with_name(edit["file"])
            incoming = {i+1: edit["dest"]+i for i in range(edit["added"])}
            plan_summary_numbers(source, incoming, footer_numbers(source, 1), delta, changes, expected, notices)
            continue
        if not edit["added"] or edit["start"] < start:
            continue
        first = edit["start"]
        sample = numbers[min(numbers,key=lambda i:abs(first-i))]
        source = path.with_name(edit["file"])
        existing = footer_numbers(source, 1)
        for n in range(edit["dest"], edit["dest"] + edit["added"]):
            expected[n] = n+delta
            previous = existing.get(n-edit["dest"]+1)
            if previous and abs(previous[1][1]-sample[1][1]) < 2 and abs(previous[1][0]-sample[1][0]) < 12 and abs(previous[2]-sample[2]) < 1:
                if previous[0] != n+delta:
                    changes[n] = [(previous[0],n+delta,None)]
            else:
                page = writer.pages[n-1]
                if not page.get("/Annots") and not page.rotation:
                    group_page_content(writer, page)
                changes[n] = [(None,n+delta,sample[1:])]
    return changes


def draw_number(doc, page, x, y, size, number, font=None):
    raw = pdfium.raw
    obj = raw.FPDFPageObj_CreateTextObj(doc, font, size) if font else raw.FPDFPageObj_NewTextObj(doc, b"Times-Roman", size)
    if not obj:
        raise ValueError("Не удалось создать номер страницы.")
    digits = (ctypes.c_ushort * (len(str(number))+1))(*map(ord,str(number)),0)
    if not raw.FPDFText_SetText(obj, digits):
        raise ValueError("Не удалось напечатать номер страницы.")
    raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, y)
    raw.FPDFPage_InsertObject(page, obj)


def apply_numbers(output, changes, notices):
    temp = output.with_suffix(".numbers.pdf")
    try:
        with pdfium.PdfDocument(output) as doc:
            font = numeral_font(doc)
            for n, edits in changes.items():
                with closing(doc[n - 1]) as page:
                    dirty = False
                    for old, new, position in edits:
                        if old is None:
                            if position[0] == "summary":
                                _, x, y = position
                                draw_number(doc, page, x, y, 8, new, font)
                                dirty = True
                                continue
                            (x, y), size = position
                            width, height = page.get_size()
                            if page.get_rotation() or not (0 < y < 58 and 0 < size < 30 and height > 180):
                                notices.append(f"Страница {n}. Проверьте номер на вставленном листе.")
                                continue
                            # Leave a clear footer strip on newly inserted commercial offers.
                            objects = list(page.get_objects(max_depth=1))
                            if any(obj.get_bounds()[1] < 58 for obj in objects):
                                if pdfium.raw.FPDFPage_GetAnnotCount(page):
                                    notices.append(f"Страница {n}. Внизу нового листа есть содержимое и на странице есть пометки. Номер не добавлен.")
                                    continue
                                scale = (height - 60) / height
                                for obj in objects:
                                    obj.transform(pdfium.PdfMatrix(scale, 0, 0, scale, width * (1-scale)/2, 60))
                            draw_number(doc, page, max(10, width - 32) if x < width - 95 else min(x, width - 28), y, size, new, font)
                        else:
                            candidates = []
                            with closing(page.get_textpage()) as text:
                                for obj in page.get_objects(filter=[1], max_depth=1):
                                    a, b, c, d = obj.get_bounds()
                                    if position is None:
                                        if d > 58 or a < page.get_width()-95:
                                            continue
                                    else:
                                        l, bottom, r, top = position
                                        if not (l-2 <= (a+c)/2 <= r+2 and bottom-2 <= (b+d)/2 <= top+2):
                                            continue
                                    obj.textpage = text
                                    value = obj.extract().strip()
                                    if (value.isdecimal() and len(value) <= 6 and int(value) == old
                                            and not (position is None and in_table_cell(page, obj.get_bounds()))):
                                        candidates.append(obj)
                            if len(candidates) != 1:
                                notices.append(f"Страница {n}. Проверьте замену номера {old} на {new}.")
                                continue
                            obj = candidates[0]
                            x, y = obj.get_matrix().get()[4:]
                            size = obj.get_font_size()
                            if position is not None:
                                # Keep the right-aligned contents column inside its link.
                                # Shorten a separate dotted leader if a digit was added.
                                x += (len(str(old))-len(str(new))) * size / 2
                                if len(str(new)) > len(str(old)):
                                    with closing(page.get_textpage()) as text:
                                        for leader in page.get_objects(filter=[1], max_depth=1):
                                            left, bottom, right, top = leader.get_bounds()
                                            if not (left < x-10 < right and bottom-2 < y < top+2):
                                                continue
                                            leader.textpage = text
                                            dots = leader.extract().strip()
                                            if len(dots) >= 3 and not dots.strip(".…· "):
                                                scale = min(1, (x-left-1.5)/(right-left))
                                                leader.transform(pdfium.PdfMatrix(scale,0,0,1,left*(1-scale),0))
                            page.remove_obj(obj)
                            obj.close()
                            draw_number(doc, page, x, y, size, new, font)
                        dirty = True
                    if dirty:
                        page.gen_content()
            doc.save(temp)
        temp.replace(output)
    except Exception as error:
        raise ValueError("Не удалось обновить нумерацию страниц. Проверьте колонтитулы исходного КАЦ и новый PDF.") from error


def restore_missing(pdf, pages):
    """Fill a clear, empty footer only between two matching neighbours in the same section."""
    missing = [i for i in range(1, len(pages)-1)
               if not pages[i].get("numbers") and pages[i].get("printed") is None]
    if not missing:
        return
    repaired = []
    temp = pdf.with_suffix(".footer.pdf")
    try:
        with pdfium.PdfDocument(pdf) as doc:
            for i in missing:
                before, item, after = pages[i-1:i+2]
                n = item["physical"]
                if not (before["section"] == item["section"] == after["section"]
                        and before["physical"] == n-1 and after["physical"] == n+1
                        and before.get("printed") is not None and after.get("printed") == before["printed"]+2):
                    continue
                with closing(doc[n-1]) as page:
                    if page.get_rotation() or pdfium.raw.FPDFPage_GetAnnotCount(page):
                        continue
                    if any(obj.get_bounds()[1] < 58 for obj in page.get_objects(max_depth=1)):
                        continue
                    anchors = []
                    for j, neighbour in ((n-2, before), (n, after)):
                        with closing(doc[j]) as other, closing(other.get_textpage()) as text:
                            if other.get_size() != page.get_size() or other.get_rotation():
                                continue
                            for obj in other.get_objects(filter=[1], max_depth=1):
                                if obj.get_bounds()[3] > 58:
                                    continue
                                obj.textpage = text
                                if obj.extract().strip() == str(neighbour["printed"]):
                                    anchors.append((*obj.get_matrix().get()[4:], obj.get_font_size()))
                    if len(anchors) != 2 or any(abs(a-b)>2 for a,b in zip(*anchors)):
                        continue
                    x,y,size = anchors[0]
                    if not (0 < x < page.get_width() and 0 < y < 58 and 0 < size < 30):
                        continue
                    draw_number(doc, page, x, y, size, before["printed"]+1, numeral_font(doc))
                    page.gen_content()
                    repaired.append((item, before["printed"]+1))
            if repaired:
                doc.save(temp)
        if repaired:
            with pdfium.PdfDocument(temp) as doc:
                for item, number in repaired:
                    with closing(doc[item["physical"]-1]) as page, closing(page.get_textpage()) as text:
                        if text.get_text_bounded(left=0, bottom=0, right=page.get_width(), top=58).strip() != str(number):
                            return
            temp.replace(pdf)
            for item, number in repaired:
                item["printed"] = number
                item["repaired"] = True
    except Exception:
        # Keep the exported original. The normal verification reports missing numbers.
        return
    finally:
        temp.unlink(missing_ok=True)
