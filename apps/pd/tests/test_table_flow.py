"""Logical header hierarchy, column numbers and safe group boundaries."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as pd
import layout_repairs as layout


def row(*specs):
    tr = pd.ET.Element(pd.w("tr"))
    for text, span, merge in specs:
        cell = pd.ET.SubElement(tr, pd.w("tc"))
        props = pd.ET.SubElement(cell, pd.w("tcPr"))
        if span > 1:
            props.append(pd.property_node("gridSpan", str(span)))
        if merge:
            props.append(pd.property_node("vMerge", merge))
        p = pd.ET.SubElement(cell, pd.w("p"))
        pd.ET.SubElement(pd.ET.SubElement(p, pd.w("r")), pd.w("t")).text = text
    return tr


def cells(*texts):
    return row(*[(t, 1, None) for t in texts])


class TableFlow(unittest.TestCase):
    def test_three_levels_and_merged_side(self):
        rows = [row(("№", 1, "restart"), ("Нагрузка", 3, None)),
                row(("", 1, "continue"), ("Ток", 1, "restart"), ("Мощность", 2, None)),
                row(("", 1, "continue"), ("", 1, "continue"), ("Активная", 1, None), ("Полная", 1, None)),
                cells("1", "3", "7", "9")]
        self.assertEqual(pd.first_header_rows(rows), {0, 1, 2})

    def test_two_levels_without_flags(self):
        rows = [row(("Длина", 2, None), ("Ширина", 2, None)),
                cells("От", "До", "От", "До"), cells("4", "6", "5", "10")]
        self.assertEqual(pd.first_header_rows(rows), {0, 1})

    def test_number_row_ends_header(self):
        rows = [cells("Склад", "Площадь"), cells("1", "2"), cells("Первый", "10")]
        for tr in rows:
            layout.repeat_header(tr)
        self.assertEqual(pd.first_header_rows(rows), {0, 1})

    def test_ignore_unused_grid_boundaries(self):
        table = pd.ET.Element(pd.w("tbl"))
        grid = pd.ET.SubElement(table, pd.w("tblGrid"))
        for width in (100, 200, 300):
            pd.ET.SubElement(grid, pd.w("gridCol"), {pd.w("w"): str(width)})
        table.append(row(("Позиция", 2, None), ("Цена", 1, None)))
        table.append(row(("Товар", 2, None), ("20", 1, None)))
        sample = layout.template_number_row()
        for _ in range(2):
            headers = sorted(pd.first_header_rows(table.findall(pd.w("tr"))))
            self.assertTrue(layout.add_number_row(table, headers, sample))
        rows = table.findall(pd.w("tr"))
        self.assertEqual(len(rows), 3)
        self.assertTrue(layout.is_number_row(rows[1], 3))
        self.assertEqual(pd.column_number_values(rows[1]), ["1", "2"])
        self.assertEqual(pd.xp(rows[1], "./w:tc/w:tcPr/w:tcW/@w:w"), ["300", "300"])

    def test_overflow(self):
        rows = [cells("№", "Объект"), cells("А", "Вводная"),
                row(("1", 1, "restart"), ("Склад", 1, None)),
                row(("", 1, "continue"), ("Насосная", 1, None)), cells("2", "Отвал")]
        self.assertEqual(layout.merged_overflow_cut(rows, 1, 4, "насосная", "склад"), 2)
        self.assertEqual(layout.merged_overflow_cut(rows, 1, 4, "отвал", "насосная"), 4)

    def test_group_only_inside_merge(self):
        rows = [cells("Вводная", "Склад"),
                row(("1", 1, "restart"), ("Первая", 1, None)),
                row(("", 1, "continue"), ("Вторая", 1, None)), cells("2", "Новая")]
        layout.group_rows(rows)
        self.assertEqual([len(pd.xp(r, ".//w:keepNext")) for r in rows], [0, 2, 0, 0])
