"""Regression cases for imports of older paired title pages."""
import sys
import unittest
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as c
import legacy_layout as legacy
import layout_repairs
import pd_server
import re


class LegacyLayout(unittest.TestCase):
    def setUp(self):
        self.cover = c.ET.fromstring(f'<w:sdt xmlns:w="{c.W}"><w:sdtContent/></w:sdt>')
        common = ["Заказчик –", "ООО А", "Объект", "Проектная документация",
                  "Решения", "АБ-24", "Том 2"]
        for people in ([], ["Технический директор", "А. Иванов", "Главный инженер проекта", "Б. Петров"]):
            node = self.cover[0]
            for tag in ("tbl","tr","tc","tbl","tr","tc"):
                node = c.ET.SubElement(node, c.w(tag))
            for text in common + people + ["Изм.", "№. док.", "Подпись", "Дата", "2025"]:
                p = c.ET.SubElement(node, c.w("p"))
                c.ET.SubElement(c.ET.SubElement(p, c.w("r")), c.w("t")).text = text

    def test_title_fields(self):
        with ZipFile(c.TEMPLATE) as z:
            sample = c.one(c.read(z, c.MAIN), "./w:body")
        blocks = legacy.covers(sample, legacy.fields(self.cover))
        for t in (blocks[0], blocks[3]):
            self.assertIn("Объект", c.plain(t))
            self.assertIn("АБ-24", c.plain(t))
            self.assertIn("2025", c.plain(t))
            self.assertNotIn("ШИФР", c.plain(t))
        self.assertIn("Б. Петров", c.plain(blocks[3]))
        self.assertNotIn("Судаков", c.plain(blocks[3]))

    def test_disagreeing_titles_and_extra_data(self):
        node = c.xp(self.cover, ".//w:t")[2]
        node.text = "Другой объект"
        self.assertIsNone(legacy.fields(self.cover))
        node.text = "Объект"
        c.ET.SubElement(node.getparent(), c.w("drawing"))
        self.assertIsNone(legacy.fields(self.cover))

    def test_dash_reference(self):
        self.assertEqual(layout_repairs.CROSS_REFERENCE.search("на рисунке 2-4.")[2], "2-4")

    def test_caption_numbers(self):
        for number in ("2-1", "3.14", "В.1"):
            pattern = layout_repairs.table_pattern("Расчёт")
            hit = re.search(pattern, layout_repairs.norm(f"Таблица {number} Расчёт"))
            self.assertEqual(hit[1].upper(), number)

    def test_boundary_does_not_cut_a_vertical_merge(self):
        table = c.ET.fromstring(f'<w:tbl xmlns:w="{c.W}">' + ''.join(
            f'<w:tr><w:tc><w:tcPr>{prop}</w:tcPr><w:p><w:r><w:t>Значение</w:t></w:r></w:p></w:tc></w:tr>'
            for prop in ("",'<w:vMerge w:val="restart"/>',"<w:vMerge/>","","")) + '</w:tbl>')
        pages = [("", [], ""), ("", [{"top":70, "text":"Значение"}], "")]
        self.assertEqual(layout_repairs.grid_cut(list(table), [0], 0, [[80,115,180],[65]], pages),3)

    def test_live_findings_only_visible_to_owner(self):
        from threading import Event
        from unittest.mock import patch
        import time
        job = dict(owner="A", file="test.docx", id="a", stage="Сверка", step="template",
                   started=time.monotonic(), cancel=Event(), notices=["Ошибка документа"])
        with patch.object(pd_server, "active_check", job), pd_server.app.test_client() as client:
            for user, expected in (("A",job["notices"]), ("B",[])):
                response = client.get("/pd/api/check/status", headers={"X-Auth-User":user})
                self.assertEqual(response.get_json()["notices"], expected)

    def test_figure_spacing_is_idempotent(self):
        with ZipFile(c.TEMPLATE) as z:
            ref = c.load_parts(z)
        doc = c.ET.fromstring(f'<w:document xmlns:w="{c.W}"><w:body>'
            '<w:p><w:pPr><w:pStyle w:val="CtrlAltR"/></w:pPr><w:r><w:t>Карта</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Описание</w:t></w:r></w:p></w:body></w:document>')
        for _ in range(2):
            c.figure_layout(c.Check(True), doc, ref[c.NUMBERING], ref)
        self.assertEqual(len(doc[0]), 3)
        self.assertTrue(c.empty_p(doc[0][1]))

    def test_plain_grid(self):
        old = c.ET.fromstring(f'<w:style xmlns:w="{c.W}" w:type="table"><w:tblPr>'
                              '<w:tblBorders>' + ''.join(f'<w:{e} w:val="single"/>' for e in
                              "left top bottom right insideH insideV".split()) +
                              '</w:tblBorders></w:tblPr></w:style>')
        with ZipFile(c.TEMPLATE) as z:
            styles = c.styles(c.read(z, c.STYLES))
        self.assertEqual(c.mapping({"foreign": old}, styles, None)["foreign"], "aa")
        old.find(".//"+c.w("top")).set(c.w("val"), "nil")
        self.assertNotIn("foreign", c.mapping({"foreign": old}, styles, None))


if __name__ == "__main__":
    unittest.main()
