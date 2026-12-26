from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pypdf import PdfWriter
import assemble


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / "source.docx"
        with ZipFile(self.source, "w") as archive:
            archive.writestr(assemble.DOCUMENT, f"""<w:document xmlns:w="{assemble.NS['w']}"><w:body>
                <w:p><w:r><w:t>Титул</w:t></w:r></w:p>
                <w:sectPr><w:pgSz w:w="11900" w:h="16840"/></w:sectPr>
                </w:body></w:document>""")
            for part in (assemble.CONTENT_TYPES, assemble.RELATIONSHIPS):
                archive.writestr(part, "<root/>")
        self.folder = self.root / "Раздел 1 - Тест"
        self.folder.mkdir()
        pdf = PdfWriter()
        pdf.add_blank_page(420, 590)
        pdf.write(self.folder / "КП 1.1.pdf")
        self.render = self.enterContext(patch("assemble.render_offers"))

    def run_assembly(self, workbook=None):
        assemble.assemble(self.source, self.folder, self.root / "result", approve=True, workbook=workbook)

    def test_bad_last_pdf_stops_before_first_render(self):
        (self.folder / "КП 1.2.pdf").write_bytes(b"%PDF-1.6 broken")
        (self.folder / "КП 1.3.pdf").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "КП 1.2.pdf.*КП 1.3.pdf"):
            self.run_assembly()
        self.render.assert_not_called()

    def test_bad_excel_before_any_offer(self):
        workbook = self.root / "list.xlsx"
        workbook.write_bytes(b"not excel")
        with self.assertRaisesRegex(ValueError, "Excel"):
            self.run_assembly(workbook)
        self.render.assert_not_called()

    def test_print_error_before_any_offer(self):
        workbook = self.root / "list.xlsx"
        with ZipFile(workbook, "w") as archive:
            archive.writestr("xl/workbook.xml", "<workbook><sheets><sheet/></sheets></workbook>")
        with patch("assemble.render_summary", side_effect=ValueError("Печать")):
            with self.assertRaisesRegex(ValueError, "Печать"):
                self.run_assembly(workbook)
        self.render.assert_not_called()

    def test_word_warning_without_page_field(self):
        self.assertIn("автоматический номер", assemble.check_office(self.source)[0])
