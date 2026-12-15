"""Regression cases for custom Word styles. Run with the PD service dependencies."""
import sys
import unittest
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as pd


class Roles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(pd.TEMPLATE) as archive:
            cls.ref = pd.load_parts(archive)

    def convert(self, xml):
        doc = pd.ET.fromstring(
            f'<w:document xmlns:w="{pd.W}"><w:body>{xml}</w:body></w:document>')
        parts = {pd.MAIN: doc, pd.STYLES: pd.ET.Element(pd.w("styles")),
                 pd.NUMBERING: pd.ET.Element(pd.w("numbering"))}
        check = pd.Check(True)
        pd.catalog(check, parts, self.ref, "aa")
        pd.structural_roles(check, parts)
        pd.data_table_format(check, parts, self.ref)
        self.assertEqual(pd.signature(parts[pd.STYLES]), pd.signature(self.ref[pd.STYLES]))
        self.assertTrue(all(pd.val(n) in pd.styles(self.ref[pd.STYLES]) for n in pd.xp(doc, pd.REFS)))
        return doc

    def test_same_unknown_style_different_uses(self):
        doc = self.convert("""
        <w:p><w:pPr><w:pStyle w:val="foreign"/><w:outlineLvl w:val="1"/></w:pPr>
        <w:r><w:t>2.1 Сведения</w:t></w:r></w:p>
        <w:p><w:pPr><w:pStyle w:val="foreign"/></w:pPr>
        <w:r><w:t>Результаты приведены в таблице </w:t></w:r>
        <w:fldSimple w:instr="REF _Ref1"><w:r><w:t>2.1</w:t></w:r></w:fldSimple></w:p>
        <w:p><w:pPr><w:pStyle w:val="foreign"/></w:pPr><w:r><w:drawing/></w:r></w:p>
        <w:p><w:pPr><w:pStyle w:val="foreign"/></w:pPr><w:r><w:t>Таблица 2.1 – Данные</w:t></w:r></w:p>
        <w:tbl><w:tblPr><w:tblStyle w:val="customGrid"/></w:tblPr>
        <w:tr><w:tc><w:p><w:pPr><w:pStyle w:val="foreign"/></w:pPr><w:r><w:t>Объём</w:t></w:r></w:p></w:tc></w:tr>
        <w:tr><w:tc><w:p><w:pPr><w:pStyle w:val="foreign"/></w:pPr>
        <w:r><w:rPr><w:rStyle w:val="customFont"/><w:highlight w:val="yellow"/></w:rPr><w:t>12</w:t></w:r>
        </w:p></w:tc></w:tr></w:tbl>""")
        self.assertEqual([pd.style(p) for p in pd.xp(doc, ".//w:p")],
                         ["2Ctrl2","CtrlAlt0","CtrlAlt0","CtrlAltT",pd.TABLE_HEADER,pd.TABLE_BODY])
        self.assertEqual(pd.xp(doc, ".//w:highlight/@w:val"), ["yellow"])
        self.assertEqual(pd.xp(doc, ".//w:fldSimple/@w:instr"), ["REF _Ref1"])
        self.assertEqual(len(pd.xp(doc, ".//w:drawing")), 1)
        self.assertEqual(pd.xp(doc, ".//w:numId/@w:val"), ["0","0"])

    def test_numbered_paragraph_uses_original_level(self):
        parts = dict(self.ref)
        parts[pd.MAIN] = pd.ET.fromstring(f"""
        <w:document xmlns:w="{pd.W}"><w:body>
        <w:p><w:pPr><w:pStyle w:val="Ctrl1"/></w:pPr><w:r><w:t>Раздел</w:t></w:r></w:p>
        <w:p><w:pPr><w:pStyle w:val="CtrlAlt0"/><w:numPr>
        <w:ilvl w:val="2"/><w:numId w:val="211"/></w:numPr></w:pPr>
        <w:r><w:t>Пункт</w:t></w:r></w:p></w:body></w:document>""")
        parts[pd.NUMBERING] = pd.ET.fromstring(f"""
        <w:numbering xmlns:w="{pd.W}"><w:abstractNum w:abstractNumId="15">
        <w:lvl w:ilvl="2"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>
        <w:num w:numId="211"><w:abstractNumId w:val="15"/></w:num></w:numbering>""")
        pd.narrative_styles(pd.Check(True), parts)
        para = pd.one(parts[pd.MAIN], "./w:body/w:p[2]")
        self.assertEqual(pd.style(para), "CtrlAlt1")
        self.assertEqual(pd.xp(para,"./w:pPr/w:numPr/*/@w:val"), ["2","211"])

    def test_formula_is_not_a_data_grid(self):
        doc = self.convert("""
        <w:tbl><w:tr><w:tc><w:p><m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
        <m:r><m:t>x</m:t></m:r></m:oMath></w:p></w:tc>
        <w:tc><w:p><w:pPr><w:pStyle w:val="unknown"/></w:pPr>
        <w:r><w:t>(1.2)</w:t></w:r></w:p></w:tc></w:tr></w:tbl>""")
        number = pd.one(doc, ".//w:tc[2]/w:p")
        self.assertEqual(pd.style(number),"CtrlAltF")
        self.assertEqual(pd.plain(number),"(1.2)")
        self.assertEqual(pd.one(number,".//w:numId/@w:val"),"0")

    def test_wrong_repeat_flags(self):
        rows = []
        for values in (("Вода","Стоки"),("10","20"),("12","22")):
            row = pd.ET.Element(pd.w("tr"))
            pd.ET.SubElement(pd.ET.SubElement(row,pd.w("trPr")),pd.w("tblHeader"))
            for value in values:
                cell = pd.ET.SubElement(row,pd.w("tc"))
                pd.ET.SubElement(cell,pd.w("t")).text = value
            rows.append(row)
        self.assertEqual(pd.first_header_rows(rows), {0})

    def test_drawing_caption_not_body_reference(self):
        doc = self.convert("""
        <w:p><w:r><w:drawing/></w:r></w:p>
        <w:p><w:r><w:t>Рисунок 1.1 – Схема</w:t></w:r></w:p>
        <w:p><w:r><w:t>Рисунок 1.2 – ссылка в тексте</w:t></w:r></w:p>""")
        self.assertEqual([pd.style(p) for p in pd.xp(doc,".//w:p")], ["","CtrlAltR",""])


if __name__ == "__main__":
    unittest.main()
