"""Read the route workbook and render the approval document."""
from dataclasses import dataclass
from io import BytesIO
import math
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.image.image import Image
from docx.shared import Cm, Pt
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


HEADERS = ("Адрес отправления", "Адрес объекта", "Поставщик", "Материал", "Примечание")
MAX_UPLOAD = 5 * 1024 * 1024
MAX_ROWS = 30


@dataclass(frozen=True)
class Shipment:
    row: int
    address_from: str
    address_to: str
    supplier: str
    material: str
    note: str = ""


def load_shipments(content: bytes) -> list[Shipment]:
    if len(content) > MAX_UPLOAD:
        raise ValueError("Размер Excel превышает 5 МБ.")
    stream = BytesIO(content)
    try:
        with ZipFile(stream) as archive:
            if sum(item.file_size for item in archive.infolist()) > 25 * 1024 * 1024:
                raise ValueError("Содержимое Excel превышает допустимый размер.")
        stream.seek(0)
        workbook = load_workbook(stream, read_only=True, keep_links=False)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as error:
        raise ValueError("Не удалось прочитать Excel. Проверьте, что это корректный XLSX до 5 МБ.") from error
    try:
        if "Маршруты" not in workbook.sheetnames:
            raise ValueError("В Excel нужен лист «Маршруты».")
        rows = workbook["Маршруты"].iter_rows(max_col=40)
        cols = [str(c.value or "").strip().casefold() for c in next(rows, ())]
        positions = {}
        for header in HEADERS:
            key = header.casefold()
            if key in cols:
                if cols.count(key) != 1:
                    raise ValueError(f"Колонка «{header}» повторяется.")
                positions[header] = cols.index(key)
            elif header in HEADERS[:2]:
                raise ValueError(f"Отсутствует колонка «{header}».")
        shipments = []
        for number, row in enumerate(rows, 2):
            def value(header):
                if header not in positions:
                    return ""
                cell = row[positions[header]]
                if cell.data_type in ("f", "e"):
                    raise ValueError(f"Строка {number}, «{header}» — требуется обычный текст.")
                label = str(cell.value or "").strip()
                if len(label) > 400:
                    raise ValueError(f"Строка {number}, «{header}» — максимум 400 символов.")
                return label

            fields = [value(header) for header in HEADERS]
            if not any(fields):
                continue
            if not all(fields[:2]):
                raise ValueError(f"Строка {number} — заполните оба адреса.")
            shipments.append(Shipment(number, *fields))
            if len(shipments) > MAX_ROWS:
                raise ValueError(f"В одном пакете допускается до {MAX_ROWS} маршрутов.")
        if not shipments:
            raise ValueError("На листе «Маршруты» нет заполненных строк.")
        return shipments
    finally:
        workbook.close()


def km(value):
    # Километраж в документе округляется вверх до целых км (как в ручной редакции):
    # 4,2 км -> 5 км, 4 083,0 км -> 4 083 км.
    rounded = int(math.ceil(float(value) - 1e-9))
    return f"{rounded:,}".replace(",", " ")


def ceil_km(value):
    return int(math.ceil(float(value) - 1e-9))


def approval_report(results, output_dir: Path, role: str, signatory: str) -> str:
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.top_margin, section.bottom_margin = Cm(0.75), Cm(0.5)
    section.left_margin, section.right_margin = Cm(1.25), Cm(1.2)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Times New Roman", Pt(12)
    normal.paragraph_format.space_after = Pt(4)

    number = 0
    for shipment, variants, note in results:
        # Keep unresolved rows visible in a separate page without a signature.
        if not variants:
            if doc.paragraphs:
                doc.add_page_break()
            doc.add_paragraph(f"Строка Excel {shipment.row} — маршрут не рассчитан").runs[0].bold = True
            doc.add_paragraph(f"{shipment.address_from} → {shipment.address_to}")
            doc.add_paragraph(note)
            continue
        for label, legs in variants:
            if doc.paragraphs:
                doc.add_page_break()
            number += 1
            header = doc.add_paragraph(f"Транспортная схема №{number}")
            header.runs[0].bold = True
            header.alignment = WD_ALIGN_PARAGRAPH.CENTER
            if shipment.supplier:
                doc.add_paragraph(shipment.supplier).alignment = WD_ALIGN_PARAGRAPH.CENTER
            if shipment.material:
                doc.add_paragraph(shipment.material).alignment = WD_ALIGN_PARAGRAPH.CENTER
            chain = " – ".join([legs[0]["from"], *(leg["to"] for leg in legs)])
            # Итог — сумма округлённых вверх участков (как в ручной редакции).
            rounded_legs = [ceil_km(leg["km"]) for leg in legs]
            summands = " + ".join(km(v) + " км" for v in rounded_legs)
            doc.add_paragraph(f"{chain} – ({summands}). Итого {km(sum(rounded_legs))} км.")
            doc.add_paragraph(label)
            if note:
                doc.add_paragraph(note)
            for index, leg in enumerate(legs):
                if index:
                    doc.add_page_break()
                    continued = doc.add_paragraph(f"Транспортная схема №{number} — продолжение")
                    continued.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    continued.runs[0].bold = True
                    continued.paragraph_format.keep_with_next = True
                p = doc.add_paragraph(f"Участок {index + 1} из {len(legs)}: {leg['from']} – {leg['to']} – {km(leg['km'])} км")
                p.runs[0].bold = True
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.keep_with_next = True
                tp = doc.add_paragraph("Транспортировка железнодорожным транспортом."
                                  if leg["mode"] == "ЖД" else "Транспортировка автомобильным транспортом.")
                tp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                tp.paragraph_format.keep_with_next = True
                path = output_dir / Path(leg["image"]).name
                image = Image.from_file(str(path))
                ratio = image.px_width / image.px_height
                # Как в эталоне: уменьшенный скрин целиком на странице участка, не съезжает.
                width_cm = 24.5
                height_cm = width_cm / ratio
                # Reserve room for the first-page heading and the final approval block.
                max_height = 15.2
                if index == 0:
                    max_height -= 2.4
                    if note:
                        max_height -= 1.0
                else:
                    max_height -= 0.6
                if index == len(legs) - 1:
                    max_height -= 1.5
                if height_cm > max_height:
                    height_cm = max_height
                    width_cm = height_cm * ratio
                picture = doc.add_paragraph()
                picture.alignment = WD_ALIGN_PARAGRAPH.CENTER
                picture.paragraph_format.space_after = Pt(2)
                picture.paragraph_format.space_before = Pt(2)
                picture.add_run().add_picture(str(path), width=Cm(width_cm), height=Cm(height_cm))
            approval = doc.add_paragraph("Согласованно:")
            approval.paragraph_format.keep_with_next = True
            doc.add_paragraph(role).paragraph_format.keep_with_next = True
            doc.add_paragraph(f"____________________ {signatory}")
    filename = f"transport_approval_{uuid4().hex}.docx"
    doc.save(output_dir / filename)
    return filename
