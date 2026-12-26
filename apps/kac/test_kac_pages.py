from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pypdf import PdfReader, PdfWriter

from assemble import check_pagination, edit_pdf


class PdfChangesTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.make_book("book", [100, 200, 300, 400])

    def make_book(self, name, widths):
        writer = PdfWriter()
        for width in widths:
            writer.add_blank_page(width, 500)
        if name == "book":
            writer.add_outline_item("Second", 1)
        writer.write(self.folder / (name + ".pdf"))

    def read(self, expected):
        reader = PdfReader(self.folder / "result.pdf")
        self.assertEqual([page.mediabox.width for page in reader.pages], expected)
        return reader

    def test_replace_and_keep_destination(self):
        self.make_book("replacement", [111])
        self.assertEqual(edit_pdf(self.folder, "replace", "2-3"), (3, 2, 1))
        reader = self.read([100, 111, 400])
        self.assertEqual(reader.get_destination_page_number(reader.outline[0]), 1)

    def test_expand_at_end(self):
        self.make_book("replacement", [111, 222])
        self.assertEqual(edit_pdf(self.folder, "replace", "4"), (5, 1, 2))
        self.read([100, 200, 300, 111, 222])

    def test_delete_middle(self):
        self.assertEqual(edit_pdf(self.folder, "delete", "2-3"), (2, 2, 0))
        self.read([100, 400])

    def test_invalid_operation_cannot_remove_book(self):
        for value in ("4-2", "5", "1-4", "0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                edit_pdf(self.folder, "delete", value)
        with self.assertRaises(ValueError):
            edit_pdf(self.folder, "other", "1")
        self.assertFalse((self.folder / "result.pdf").exists())

    def test_insert_after_sheet(self):
        self.make_book("replacement", [111, 222])
        self.assertEqual(edit_pdf(self.folder, "insert", "2"), (6, 0, 2))
        self.read([100, 200, 111, 222, 300, 400])

    def test_bad_replacement(self):
        (self.folder / "replacement.pdf").write_bytes(b"not pdf")
        with self.assertRaisesRegex(ValueError, "Файл замены"):
            edit_pdf(self.folder, "replace", "1")


class NumberingTest(unittest.TestCase):
    def setUp(self):
        self.sections = {2: [("КП 2.4.pdf", n, None) for n in range(1, 4)]}
        self.report = [dict(section=2, index=1, physical=40, printed=39),
                       dict(section=2, index=2, physical=41, numbers=[7, 40]),
                       dict(section=2, index=3, physical=42, printed=41)]

    def test_disambiguate_offset(self):
        warnings = []
        check_pagination(self.sections, self.report, warnings)
        self.assertEqual(self.report[1]["printed"], 40)
        self.assertEqual(warnings, [])

    def test_missing_and_unresolved_are_reported(self):
        for numbers in ([], [11, 12]):
            self.report[1]["numbers"] = numbers
            warnings = []
            check_pagination(self.sections, self.report, warnings)
            self.assertIsNone(self.report[1]["printed"])
            self.assertIn("41, раздел 2, «КП 2.4.pdf», стр. 2", warnings[0])

    def test_numbering_restart_still_fails(self):
        self.report[2]["printed"] = 1
        with self.assertRaisesRegex(ValueError, "Сбой нумерации"):
            check_pagination(self.sections, self.report, [])

    def test_gap_cannot_be_ignored_with_missing_footer(self):
        for page in self.report:
            page.pop("printed", None)
        self.report[2]["physical"] = 43
        with self.assertRaisesRegex(ValueError, "Нарушен порядок"):
            check_pagination(self.sections, self.report, [])

class RestoreFooterTest(unittest.TestCase):
    def test_blank_only_with_consistent_neighbours(self):
        from contextlib import closing
        import pypdfium2 as pdfium
        from revision import draw_number, restore_missing, footer_numbers

        folder = Path(self.enterContext(TemporaryDirectory()))
        for middle in ([], [17, 91]):
            with self.subTest(middle=middle):
                path = folder / "test.pdf"
                with pdfium.PdfDocument.new() as doc:
                    for nums in ([40], middle, [42]):
                        with closing(doc.new_page(595, 842)) as page:
                            for i, n in enumerate(nums):
                                draw_number(doc, page, 510, 22 + i * 18, 11, n)
                            page.gen_content()
                    doc.save(path)
                rows = [dict(section=2, physical=1, printed=40),
                        dict(section=2, physical=2, numbers=middle),
                        dict(section=2, physical=3, printed=42)]
                restore_missing(path, rows)
                if middle:
                    self.assertNotIn("printed", rows[1])
                    self.assertNotIn(2, footer_numbers(path, 1))
                else:
                    self.assertEqual(rows[1]["printed"], 41)
                    self.assertEqual(footer_numbers(path, 1)[2][0], 41)
