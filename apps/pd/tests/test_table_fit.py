import sys
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as c
from pd_table_fit import fit


TABLE = """
<w:p><w:r><w:t>– Участки</w:t></w:r></w:p>
<w:tbl>
  <w:tblPr>
    <w:tblW w:type="dxa" w:w="15191"/>
    <w:tblLayout w:type="fixed"/>
  </w:tblPr>
  <w:tblGrid><w:gridCol w:w="458"/><w:gridCol w:w="2111"/><w:gridCol w:w="12622"/></w:tblGrid>
  <w:tr>
    <w:tc><w:tcPr><w:tcW w:type="dxa" w:w="2569"/><w:gridSpan w:val="2"/><w:vMerge w:val="restart"/></w:tcPr><w:p/></w:tc>
    <w:tc><w:tcPr><w:tcW w:type="dxa" w:w="12622"/></w:tcPr><w:p><w:r><w:t>Позиция</w:t></w:r></w:p></w:tc>
  </w:tr>
  <w:tr>
    <w:tc><w:tcPr><w:tcW w:type="dxa" w:w="2569"/><w:gridSpan w:val="2"/><w:vMerge/></w:tcPr><w:p/></w:tc>
    <w:tc><w:tcPr><w:tcW w:type="dxa" w:w="12622"/><w:noWrap/></w:tcPr><w:p><w:r><w:t>3</w:t></w:r></w:p></w:tc>
  </w:tr>
</w:tbl>"""
SECTION = """
<w:sectPr><w:pgSz w:w="16838" w:h="11906" w:orient="landscape"/>
<w:pgMar w:left="1134" w:right="1134" w:gutter="0"/></w:sectPr>"""


def package(body):
    source = BytesIO()
    with ZipFile(source, "w") as archive:
        archive.writestr(c.MAIN, f'<w:document xmlns:w="{c.W}"><w:body>{body}</w:body></w:document>')
        archive.writestr("word/media/test.bin", b"unchanged")
    return source


class TableFitTests(unittest.TestCase):
    def test_padding_preserves_space_for_text_and_respects_overrides(self):
        for explicit in (True, False):
            source = package((TABLE.replace("<w:tcPr>", "<w:tcPr><w:tcMar/>")
                              if explicit else TABLE) + SECTION)
            with ZipFile(source, "a") as z:
                z.writestr(c.STYLES, f"""<w:styles xmlns:w="{c.W}">
                    <w:style w:type="table" w:default="1"><w:tblPr><w:tblCellMar>
                    <w:left w:type="dxa" w:w="108"/><w:right w:type="dxa" w:w="108"/>
                    </w:tblCellMar></w:tblPr></w:style></w:styles>""")
            output = BytesIO()
            fit(source, output)
            with ZipFile(output) as z:
                doc = c.read(z, c.MAIN)
                self.assertEqual(c.xp(doc, "//w:tblCellMar/*/@w:w"), [] if explicit else ["54", "54"])

    def test_width_spans_and_idempotence(self):
        out = BytesIO()
        self.assertEqual(fit(package(TABLE+SECTION), out), [
            dict(label="Участки", before_mm=267.95, after_mm=257.0)])
        with ZipFile(out) as archive:
            doc = c.read(archive, c.MAIN)
            self.assertEqual(archive.read("word/media/test.bin"), b"unchanged")
        self.assertEqual(c.xp(doc, "//w:gridCol/@w:w"), ["439", "2025", "12106"])
        self.assertEqual(c.xp(doc, "//w:tcW/@w:w"), ["2464", "12106"] * 2)
        self.assertEqual(len(c.xp(doc, "//w:vMerge")), 2)
        self.assertEqual(c.plain(doc), "– УчасткиПозиция3")
        again = BytesIO()
        self.assertFalse(fit(out, again))
        self.assertEqual(again.getvalue(), b"")

    def test_separate_sections_indent_and_gutter(self):
        indented = TABLE.replace("<w:tblLayout", '<w:tblInd w:type="dxa" w:w="100"/><w:tblLayout')
        end = SECTION.replace('gutter="0"', 'gutter="200"')
        wider = SECTION.replace('w:w="16838"', 'w:w="22000"')
        out = BytesIO()
        fit(package(indented + "<w:p><w:pPr>" + end + "</w:pPr></w:p>" + TABLE + wider), out)
        with ZipFile(out) as archive:
            doc = c.read(archive, c.MAIN)
        self.assertEqual(c.xp(doc, "//w:tblW/@w:w"), ["14270", "15191"])

    def test_unsupported_layouts_and_incomplete_grids_are_untouched(self):
        for body in (
            TABLE,
            TABLE.replace("fixed", "autofit")+SECTION,
            TABLE.replace('w:val="2"', 'w:val="3"')+SECTION,
            TABLE.replace('w:val="2"', 'w:val="unknown"')+SECTION,
            TABLE.replace("<w:p/>", "<w:p><w:r><w:drawing/></w:r></w:p>")+SECTION,
            TABLE+SECTION.replace("</w:sectPr>", '<w:cols w:num="2"/></w:sectPr>'),
            TABLE+SECTION.replace('w:w="16838"', 'w:w="11906"'),
        ):
            with self.subTest(body=body):
                out = BytesIO()
                self.assertFalse(fit(package(body), out))
                self.assertEqual(out.getvalue(), b"")
