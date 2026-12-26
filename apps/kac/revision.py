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


def inspect_book(folder):
    source = folder / "book.docx"
    path = folder / "book.pdf"
    if source.exists():
        try:
            subprocess.run(["/usr/bin/python3", str(Path(__file__).with_name("export-libreoffice.py")),
                            str(source), str(path), str(folder)], check=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Не удалось открыть Word. Сохраните копию DOCX без пароля или загрузите PDF.") from error
    try:
        book = PdfReader(path)
        if book.is_encrypted or not len(book.pages):
            raise ValueError
        mapping = offers(path, book)
    except Exception as error:
        raise ValueError("Не удалось прочитать страницы КАЦ. Проверьте открытие файла и сохраните копию без защиты.") from error
    groups = []
    for i, (section, name) in sorted(mapping.items()):
        if groups and groups[-1]["last"] == i - 1 and (groups[-1]["section"], groups[-1]["name"]) == (section, name):
            groups[-1]["last"] = i
        else:
            groups.append(dict(section=section, name=name, first=i, last=i))
    return dict(pages=len(book.pages), offers=groups, word=source.exists())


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


def footer_numbers(path, start):
    numbers = {}
    with pdfium.PdfDocument(path) as doc:
        for i in range(start, len(doc) + 1):
            with closing(doc[i - 1]) as page, closing(page.get_textpage()) as text:
                candidates = []
                for obj in page.get_objects(filter=[1], max_depth=1):
                    if obj.get_bounds()[3] > 58:
                        continue
                    obj.textpage = text
                    value = obj.extract().strip()
                    if value.isdecimal() and len(value) <= 6:
                        candidates.append((int(value), obj.get_matrix().get()[4:], obj.get_font_size()))
                if len(candidates) == 1:
                    numbers[i] = candidates[0]
    return numbers


def plan_revision(path, book, writer, first, last, added, label, notices):
    mapping = offers(path, book)
    offset = added - (last - first + 1)
    selected = {mapping.get(n) for n in range(first, last + 1)}
    old = mapping.get(first) if len(selected) == 1 else None
    if first > last:
        old = mapping.get(last)
    new = {}
    for i, info in mapping.items():
        if not first <= i <= last:
            new[i if i < first else i + offset] = info
    if old:
        whole = (first > last or mapping.get(first - 1) != old) and mapping.get(last + 1) != old
        for i in range(first, first + added):
            new[i] = (old[0], label if label and whole else old[1])
    for n, (section, name) in new.items():
        page = writer.pages[n - 1]
        page[NameObject("/KacSection")] = TextStringObject(section)
        page[NameObject("/KacOffer")] = TextStringObject(name)
    if notices is None:
        return {}
    if not old:
        notices.append("Выбраны листы без общей метки КП. Проверьте вручную номера страниц и оглавление.")
        return {}
    if not added and not any(item[0] == old[0] for item in new.values()):
        notices.append(f"В разделе №{old[0]} больше нет КП. Заголовок раздела остался в документе. Проверьте, нужен ли он.")
    start = min(mapping)
    numbers = footer_numbers(path, start)
    offsets = {num - i for i, (num, _, _) in numbers.items()}
    if len(offsets) != 1 or len(numbers) < min(2, len(mapping)) or (len(mapping) == 1 and start not in numbers):
        notices.append("Не удалось подтвердить сквозную нумерацию. Проверьте колонтитулы и оглавление.")
        return {}
    delta = offsets.pop()
    changes = {}
    for n in range(first, first + added):
        changes[n] = [(None, n + delta, numbers.get(first, next(iter(numbers.values())))[1:])]
    if offset:
        for i in range(last + 1, len(book.pages) + 1):
            if i in numbers:
                changes[i + offset] = [(i + delta, i + delta + offset, None)]
            else:
                notices.append(f"Страница {i + offset}. Проверьте номер внизу листа, его не удалось прочитать.")
        notices.append("Проверьте оглавление. Автоматически меняются только отдельные номера в ссылках на перенесённые страницы.")
        for i, target, rect in internal_links(book, start - 1):
            if target > last:
                change = (target + delta, target + delta + offset, rect)
                if change not in changes.setdefault(i, []):
                    changes[i].append(change)
    return changes


def draw_number(doc, page, x, y, size, number):
    raw = pdfium.raw
    obj = raw.FPDFPageObj_NewTextObj(doc, b"Helvetica", size)
    if not obj:
        raise ValueError("Не удалось создать номер страницы.")
    if not raw.FPDFText_SetCharcodes(obj, (ctypes.c_uint * len(str(number)))(*map(ord, str(number))), len(str(number))):
        raise ValueError("Не удалось напечатать номер страницы.")
    raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, y)
    raw.FPDFPage_InsertObject(page, obj)


def apply_numbers(output, changes, notices):
    temp = output.with_suffix(".numbers.pdf")
    try:
        with pdfium.PdfDocument(output) as doc:
            for n, edits in changes.items():
                with closing(doc[n - 1]) as page:
                    dirty = False
                    for old, new, position in edits:
                        if old is None:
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
                            draw_number(doc, page, min(x, width - 48), y, size, new)
                        else:
                            candidates = []
                            with closing(page.get_textpage()) as text:
                                for obj in page.get_objects(filter=[1], max_depth=1):
                                    a, b, c, d = obj.get_bounds()
                                    if position is None:
                                        if d > 58:
                                            continue
                                    else:
                                        l, bottom, r, top = position
                                        if not (l-2 <= (a+c)/2 <= r+2 and bottom-2 <= (b+d)/2 <= top+2):
                                            continue
                                    obj.textpage = text
                                    if obj.extract().strip() == str(old):
                                        candidates.append(obj)
                            if len(candidates) != 1:
                                notices.append(f"Страница {n}. Проверьте замену номера {old} на {new}.")
                                continue
                            obj = candidates[0]
                            x, y = obj.get_matrix().get()[4:]
                            size = obj.get_font_size()
                            page.remove_obj(obj)
                            obj.close()
                            draw_number(doc, page, x, y, size, new)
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
                    draw_number(doc, page, x, y, size, before["printed"]+1)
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
