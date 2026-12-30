import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as c
from pd_section_ends import explain


BEFORE = "Предложение было начато на предыдущей странице"
END = "в конце раздела приведены две технические характеристики."
TITLE = "Проектные решения"


def document(*texts, heading="Ctrl1"):
    root = c.ET.Element(c.w("document"))
    body = c.ET.SubElement(root, c.w("body"))
    for text in (*texts, TITLE):
        p = c.ET.SubElement(body, c.w("p"))
        c.set_property(p, "pStyle", c.property_node("pStyle", heading if text == TITLE else "CtrlAlt0"))
        c.ET.SubElement(c.ET.SubElement(p, c.w("r")), c.w("t")).text = text
    style = c.ET.Element(c.w("style"))
    c.ET.SubElement(style, c.w("pPr")).append(c.property_node("pageBreakBefore", "1"))
    return root, {heading: style}


def pages(before=BEFORE, tail=END, after="2 ПРОЕКТНЫЕ РЕШЕНИЯ\nПродолжение"):
    return [(f"{i}\nШифр объекта\nНазвание проекта\n{text}", fill)
            for i, (text, fill) in enumerate(((before, .91), (tail, .17), (after, .8)), 1)]


class SectionEndTests(unittest.TestCase):
    def test_long_paragraph_continues_before_new_section(self):
        root, styles = document(BEFORE+" "+END, "", heading="Ctrl0")
        self.assertTrue(explain(root, styles, pages(after=TITLE), 2))
        self.assertIsNone(explain(root, styles, pages(before="Другой абзац"), 2))

    def test_completed_list_with_pdf_bullets(self):
        root, styles = document(BEFORE, "Последние сведения:", "Первый пункт;", END)
        p = pages(tail="Последние сведения:\n\uf02d Первый пункт;\n\uf02d "+END)
        self.assertTrue(explain(root, styles, p, 2))
        self.assertIsNone(explain(root, styles, pages(tail="Последние сведения:\n"+END), 2))

    def test_missing_or_unrelated_heading(self):
        root, styles = document(BEFORE, END)
        self.assertIsNone(explain(root, styles, pages(after="Пример. "+TITLE), 2))
        self.assertIsNone(explain(root, styles, pages(after=TITLE+" приведены далее."), 2))
        self.assertIsNone(explain(root, {}, pages(), 2))
        heading = root.find(c.w("body"))[-1]
        c.set_property(heading, "pageBreakBefore", c.property_node("pageBreakBefore", "0"))
        self.assertIsNone(explain(root, styles, pages(), 2))

    def test_forced_break_or_drawing_preserves_warning(self):
        for kind in ("br", "drawing", "sectPr"):
            root, styles = document(BEFORE, END)
            p = root.find(c.w("body"))[1]
            c.ET.SubElement(p, c.w(kind))
            self.assertIsNone(explain(root, styles, pages(), 2))

    def test_detached_list_ending_or_short_adjacent_sheet(self):
        for parts in (("- "+BEFORE, END), ("- "+BEFORE+" "+END,)):
            root, styles = document(*parts)
            self.assertIsNone(explain(root, styles, pages(before="- "+BEFORE), 2))
        root, styles = document(BEFORE, END)
        sheets = pages()
        sheets[0] = (BEFORE, .3)
        self.assertIsNone(explain(root, styles, sheets, 2))
        for position in (1, 3):
            self.assertIsNone(explain(root, styles, pages(), position))
