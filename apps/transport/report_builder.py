import uuid
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.shared import Inches, Pt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side


def build_excel_report(rows: list[dict], output_dir: Path) -> str:
    wb = Workbook()
    ws = wb.active
    ws.title = "Транспортные схемы КАЦ"

    headers = [
        "№ п/п",
        "Источник (КАЦ / ПОС)",
        "Наименование материала",
        "Поставщик",
        "Откуда (склад)",
        "Куда (объект)",
        "Правило транспорта",
        "Авто (км)",
        "Время (авто)",
        "ЖД станция отпр. (ЕСР)",
        "ЖД станция назн. (ЕСР)",
        "ЖД расстояние (км)",
        "Сравнение Авто vs ЖД",
        "В т.ч. по региону",
        "Класс груза",
        "Тип покрытия",
        "Скрин Авто",
        "Скрин ЖД",
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    thin = Side(style="thin", color="888888")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = Font(bold=True, size=10)
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for idx, item in enumerate(rows, start=1):
        row_values = [
            idx,
            item.get("source_type", "КАЦ"),
            item.get("material", ""),
            item.get("supplier", ""),
            item.get("address_from", ""),
            item.get("address_to", ""),
            item.get("recommended_transport", ""),
            item.get("distance_km", ""),
            item.get("duration", ""),
            item.get("rail_station_from", "-"),
            item.get("rail_station_to", "-"),
            item.get("rail_distance_km", "-"),
            item.get("comparison_summary", ""),
            item.get("region_distance_note", ""),
            item.get("cargo_class", ""),
            item.get("road_surface", ""),
            item.get("image_file", ""),
            item.get("rail_image_file", "-"),
        ]
        ws.append(row_values)
        r_idx = idx + 1
        for c_idx in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=c_idx)
            c.alignment = Alignment(vertical="top", wrap_text=True)
            c.border = border

    widths = [6, 13, 24, 20, 28, 28, 24, 11, 12, 24, 24, 14, 30, 22, 12, 20, 20, 20]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w

    filename = f"transport_summary_{uuid.uuid4().hex[:8]}.xlsx"
    wb.save(output_dir / filename)
    return filename


def build_word_report(rows: list[dict], output_dir: Path, project_title: str) -> str:
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.top_margin = Inches(0.4)
    section.bottom_margin = Inches(0.4)
    section.left_margin = Inches(0.45)
    section.right_margin = Inches(0.45)

    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)

    today_str = datetime.now().strftime("%d.%m.%Y")

    for idx, item in enumerate(rows, start=1):
        title_p = doc.add_paragraph()
        title_p.paragraph_format.space_after = Pt(4)
        run_t = title_p.add_run(
            f"Транспортная схема № {idx} ({item.get('source_type', 'КАЦ')}) — {project_title}"
        )
        run_t.bold = True
        run_t.font.size = Pt(11.5)

        info_table = doc.add_table(rows=3, cols=4)
        info_table.style = "Table Grid"
        r0 = info_table.rows[0].cells
        r0[0].text = f"Материал: {item.get('material', '-')}"
        r0[1].text = f"Поставщик: {item.get('supplier', '-')}"
        r0[2].text = f"Правило: {item.get('recommended_transport', '-')}"
        r0[3].text = f"Класс: {item.get('cargo_class', '-')} | Покрытие: {item.get('road_surface', '-')}"

        r1 = info_table.rows[1].cells
        r1[0].text = f"Откуда: {item.get('address_from', '')}"
        r1[1].text = f"Куда: {item.get('address_to', '')}"
        r1[2].text = f"Авто: {item.get('distance', '-')} ({item.get('duration', '-')})"
        r1[3].text = f"По региону: {item.get('region_distance_note', '-')}"

        r2 = info_table.rows[2].cells
        r2[0].text = f"ЖД отпр.: {item.get('rail_station_from', '-')}"
        r2[1].text = f"ЖД назн.: {item.get('rail_station_to', '-')}"
        rail_km = item.get("rail_distance_km")
        r2[2].text = f"ЖД расстояние: {rail_km} км" if rail_km else "ЖД: не требуется"
        r2[3].text = f"Итог / сравнение: {item.get('comparison_summary', '-')}"

        for row in info_table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    p.paragraph_format.space_before = Pt(1)
                    p.paragraph_format.space_after = Pt(1)
                    for r in p.runs:
                        r.font.size = Pt(8)

        auto_img = output_dir / item["image_file"] if item.get("image_file") else None
        rail_img = output_dir / item["rail_image_file"] if item.get("rail_image_file") else None

        has_auto = bool(auto_img and auto_img.exists())
        has_rail = bool(rail_img and rail_img.exists())

        if has_auto and has_rail:
            # Два скрина рядом для наглядного сравнения Авто vs ЖД
            img_tbl = doc.add_table(rows=2, cols=2)
            img_tbl.rows[0].cells[0].paragraphs[0].add_run(
                f"Автотранспорт (Яндекс.Карты): {item.get('distance', '')}"
            ).bold = True
            img_tbl.rows[0].cells[1].paragraphs[0].add_run(
                f"ЖД транспорт (FreiCON): {item.get('rail_distance_km', '')} км"
            ).bold = True
            img_tbl.rows[1].cells[0].paragraphs[0].add_run().add_picture(str(auto_img), width=Inches(5.15))
            img_tbl.rows[1].cells[1].paragraphs[0].add_run().add_picture(str(rail_img), width=Inches(5.15))
        elif has_rail:
            img_p = doc.add_paragraph()
            img_p.paragraph_format.space_before = Pt(4)
            img_p.add_run().add_picture(str(rail_img), width=Inches(8.2))
        elif has_auto:
            img_p = doc.add_paragraph()
            img_p.paragraph_format.space_before = Pt(4)
            img_p.add_run().add_picture(str(auto_img), width=Inches(8.2))

        sign_p = doc.add_paragraph()
        sign_p.paragraph_format.space_before = Pt(6)
        sign_p.paragraph_format.space_after = Pt(0)
        r_s = sign_p.add_run(
            f"СОГЛАСОВАНО Заказчиком: ___________________ / ___________________ /   "
            f"Должность: _______________________   Дата: {today_str}"
        )
        r_s.font.size = Pt(9)

        if idx < len(rows):
            doc.add_page_break()

    filename = f"transport_schemes_{uuid.uuid4().hex[:8]}.docx"
    doc.save(output_dir / filename)
    return filename