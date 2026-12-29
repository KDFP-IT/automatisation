from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pypdf import PdfReader, PdfWriter

from assemble import check_pagination, edit_pdf


class PdfChangesTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.make_book("book", [100, 200, 300, 400])

    def test_render_cache_isolation_integrity_and_expiry(self):
        import os
        from unittest.mock import patch
        import offer_cache
        from assemble import render_cached

        root = self.folder / "cache"
        source = self.folder / "book.pdf"
        def render(user, digest):
            with patch.dict(os.environ, KAC_CACHE=str(root / user)):
                return render_cached(source, self.folder / "render", digest)[1]

        digest = offer_cache.key(source.read_bytes())
        self.assertFalse(render("one", digest))
        self.assertTrue(render("one", digest))
        self.assertFalse(render("two", digest))
        path = next((root / "one").iterdir())
        path.write_bytes(b"broken")
        self.assertFalse(render("one", digest))
        os.utime(path, (0, 0))
        offer_cache.prune(root)
        self.assertFalse(path.exists())
        source.write_bytes(source.read_bytes() + b"\n")
        self.assertFalse(render("two", offer_cache.key(source.read_bytes())))

    def test_calc_footer_clip_only(self):
        from assemble import repair_calc_footer
        from pypdf.generic import DecodedStreamObject

        page = PdfWriter().add_blank_page(1191, 842)
        block = (b"/Artifact BMC\nQ q 22.695 14.185 1145.103 4.412 re\nW* n\n"
                 b"q BT\n481.772 13.215 Td /F1 5.61 Tf (Title) Tj ET Q EMC\n")
        header = block.replace(b"14.185", b"814.185")
        table = block.replace(b"/Artifact", b"/Table")
        stream = DecodedStreamObject()
        stream.set_data(header + block + table)
        page.replace_contents(stream)
        repair_calc_footer(page)
        fixed = page.get_contents().get_data()
        self.assertEqual(fixed, header + block.replace(b"14.185 1145.103 4.412",
                                                      b"11.2515 1145.103 7.3455") + table)
        repair_calc_footer(page)
        self.assertEqual(page.get_contents().get_data(), fixed)

        # A3 export can put both clips in a single marked-content block.
        shared = header.split(b"EMC")[0] + block.split(b"BMC")[1]
        stream = DecodedStreamObject()
        stream.set_data(shared + table)
        page.replace_contents(stream)
        repair_calc_footer(page)
        self.assertEqual(page.get_contents().get_data(), shared.replace(
            b" 14.185 1145.103 4.412", b" 11.2515 1145.103 7.3455") + table)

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

    def test_batch_original_coordinates(self):
        from uploads import parse_edits
        edits, _ = parse_edits([
            dict(action="replace", pages="4"),
            dict(action="insert", pages="2"),
            dict(action="delete", pages="1, 3"),
        ], 4)
        self.make_book("replacement-0", [444])
        self.make_book("replacement-1", [210, 220])
        self.assertEqual(edit_pdf(self.folder, "batch", "", edits=edits), (4, 3, 3))
        reader = self.read([200, 210, 220, 444])
        self.assertEqual(reader.get_destination_page_number(reader.outline[0]), 0)

    def test_summary_upload_order_and_format(self):
        from io import BytesIO
        from uploads import Upload, parse_edits
        edits, files = parse_edits([
            dict(action="replace", pages="4"),
            dict(action="insert", pages="1", summary=True, original=True),
        ], 4)
        transfer = Upload(self.folder, "tester", 2, action="batch")
        transfer.revision, transfer.batch = "source", files
        transfer.append(0, 0, 3, "replacement", "offer.pdf", BytesIO(b"pdf"))
        with self.assertRaises(ValueError):
            transfer.append(1, 0, 3, "replacement", "offer.pdf", BytesIO(b"pdf"))
        transfer.append(1, 0, 3, "xlsx", "sheet.xlsx", BytesIO(b"abc"))
        self.assertEqual((self.folder / "summary.xlsx").read_bytes(), b"abc")
        self.assertTrue(edits[0]["original"])
        self.assertEqual(edits[1]["file"], "replacement-0.pdf")

    def test_protect_offers_and_existing_summary(self):
        from revision import validate_summary
        from uploads import parse_edits
        catalog = dict(summaryPages=[2, 3], offers=[dict(first=4, last=5)])
        for action, pages in [("replace","2"), ("replace","2-4"), ("insert","1")]:
            with self.assertRaises(ValueError):
                validate_summary(parse_edits([dict(action=action, pages=pages, summary=True)], 5)[0], catalog)
        row = dict(action="replace", pages="2-3", summary=True)
        validate_summary(parse_edits([row], 5)[0], catalog)
        with self.assertRaises(ValueError):
            parse_edits([row, dict(action="insert", pages="1", summary=True)], 5)

    def test_summary_insert_and_shrink_preserves_tags(self):
        from unittest.mock import patch
        from uploads import parse_edits
        from revision import inspect_book
        import shutil
        for action, pages, widths, expected in [
            ("insert", "2", [551,552], [100,200,551,552,300,400]),
            ("replace", "3-4", [553], [100,200,553,300,400]),
        ]:
            edits,_ = parse_edits([dict(action=action, pages=pages, summary=True)], 6)
            def export(workbook, folder, **kwargs):
                writer = PdfWriter()
                for w in widths:
                    writer.add_blank_page(w, 500)
                writer.write(folder / "summary.pdf")
            with patch("assemble.check_office"), patch("assemble.render_summary", side_effect=export):
                edit_pdf(self.folder, "batch", "", edits=edits)
            self.read(expected)
            shutil.copyfile(self.folder / "result.pdf", self.folder / "book.pdf")
            self.assertEqual(inspect_book(self.folder)["summaryPages"], list(range(3,3+len(widths))))

    def test_word_scans_preserve_break_and_section(self):
        from assemble import NS, xml
        from revision import split_scan_paragraph
        scan = '<w:r><w:drawing><wp:inline><wp:extent cx="6000000" cy="8400000"/></wp:inline></w:drawing></w:r>'
        body = xml.fromstring((
            f'<w:body xmlns:w="{NS["w"]}" xmlns:wp="{NS["wp"]}">'
            '<w:p><w:pPr><w:sectPr/></w:pPr>' + scan * 3 +
            '<w:r><w:br w:type="page"/></w:r></w:p></w:body>').encode())
        self.assertTrue(split_scan_paragraph(body[0]))
        self.assertEqual(len(body), 3)
        for i, para in enumerate(body):
            self.assertEqual(len(para.findall('w:r/w:drawing', NS)), 1)
            self.assertEqual(len(para.findall('w:pPr/w:pageBreakBefore', NS)), int(i>0))
            self.assertEqual(len(para.findall('w:pPr/w:sectPr', NS)), int(i==2))
            self.assertEqual(len(para.findall('w:r/w:br', NS)), int(i==2))
        self.assertFalse(split_scan_paragraph(body[-1]))

    def test_word_appendix_restart(self):
        from assemble import DOCUMENT, NS, xml, qname
        from revision import continue_word_numbers
        from zipfile import ZipFile
        source = self.folder / "example.docx"
        paragraphs = "".join(
            f'<w:p><w:pPr><w:sectPr><w:pgNumType w:start="{n}"/></w:sectPr></w:pPr>'
            f'<w:r><w:t>{title}</w:t></w:r></w:p>'
            for n,title in [(2,"Основной текст"), (11,"ПРАЙС-ЛИСТЫ К РАЗДЕЛУ КАЦ №1 – Мост"),
                            (11,"ПРАЙС-ЛИСТЫ К РАЗДЕЛУ КАЦ №2 – Свет")])
        with ZipFile(source, "w") as archive:
            archive.writestr(DOCUMENT, f'<w:document xmlns:w="{NS["w"]}"><w:body>{paragraphs}</w:body></w:document>')
        self.assertTrue(continue_word_numbers(source))
        with ZipFile(source) as archive:
            doc = xml.fromstring(archive.read(DOCUMENT))
            self.assertEqual([x.get(qname("w","start")) for x in doc.findall(".//w:pgNumType", NS)],
                             ["2",None,None])
        self.assertFalse(continue_word_numbers(source))

    def test_summary_bookmark_without_offer_tags(self):
        from revision import rebuild_outline, verify_outline
        from pypdf.generic import NameObject, TextStringObject
        writer = PdfWriter()
        for i in range(4):
            writer.add_blank_page(595,842)
        writer.pages[1][NameObject("/KacSummary")] = TextStringObject("1")
        writer.add_outline_item("Анализ цен",0)
        ref = writer.add_outline_item("Прайс-листы",2)
        writer.add_outline_item("11",2,parent=ref)
        writer.add_outline_item("Предложение",3,parent=ref)
        targets = rebuild_outline(writer,{})
        self.assertEqual(targets,[("Анализ цен",1),("Сводная таблица",2),
                                  ("Прайс-листы",3),("Предложение",4)])
        path = self.folder/"outline.pdf"
        writer.write(path)
        verify_outline(path,{},targets)

    def test_conflicts(self):
        from uploads import parse_edits
        for pages in ("1,1", "1–3, 3", "1,2–4", "0", "5"):
            with self.assertRaises(ValueError):
                parse_edits([dict(action="delete", pages=pages)], 4)
        with self.assertRaises(ValueError):
            parse_edits([dict(action="insert", pages="2"), dict(action="replace", pages="1-2")], 4)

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

    def test_index_after_insert_and_delete(self):
        from shutil import copyfile
        from pypdf.annotations import Link
        from revision import apply_numbers, contents, footer_numbers

        self.make_book("book", [595] * 5)
        self.make_book("replacement", [595])
        path = self.folder / "book.pdf"
        writer = PdfWriter(clone_from=PdfReader(path))
        for y in (95, 110):
            writer.add_annotation(0, Link(rect=(40, y, 530, y+15), target_page_index=3))
        writer.write(path)
        changes = {i: [(None, i, ((555, 25), 11))] for i in range(1, 6)}
        apply_numbers(path, changes, [])
        import pypdfium2 as pdfium
        from revision import draw_number
        with pdfium.PdfDocument(path) as doc:
            sheet = doc[0]
            draw_number(doc, sheet, 520, 98, 11, 4)
            sheet.gen_content()
            doc.save(self.folder / 'linked.pdf')
        copyfile(self.folder / 'linked.pdf', path)
        for action, page, target in [("insert", "2", 5), ("delete", "3", 4)]:
            warnings = []
            edit_pdf(self.folder, action, page, notices=warnings)
            self.assertEqual(warnings, [])
            copyfile(self.folder / "result.pdf", path)
            book = PdfReader(path)
            self.assertEqual([(t, n) for _, t, n, _ in contents(path, book)], [(target, target)])
            self.assertEqual([x[0] for x in footer_numbers(path, 1).values()],
                             list(range(1, len(book.pages)+1)))

    def test_renamed_copy_across_sections(self):
        from assemble import duplicate_offers
        first = self.folder / "book.pdf"
        copy = self.folder / "renamed.pdf"
        copy.write_bytes(first.read_bytes())
        notices = duplicate_offers({1: ("", [first]), 2: ("", [copy])})
        self.assertEqual(len(notices), 1)
        self.assertIn("renamed.pdf", notices[0])

    def test_offer_order(self):
        from revision import order_warnings
        rows = {1:("2","КП 2.11.1-2.14.1 А.pdf"),2:("2","КП 2.11.1-2.14.1 А.pdf"),
                3:("2","КП 2.11.3 Б.pdf"),4:("2","КП 2.11.2 В.pdf"),
                5:("2","КП 2.11.3 Г.pdf"),6:("3","КП 3.1 Д.pdf")}
        warnings=list(order_warnings(rows))
        self.assertEqual(len(warnings),3)
        for word, warning in zip(("пропуск","порядок","повторяется"),warnings):
            self.assertIn(word,warning)

    def test_wrong_bookmark_destination(self):
        from revision import verify_outline
        with self.assertRaisesRegex(ValueError, "закладки"):
            verify_outline(self.folder/"book.pdf", {}, [("Second",3)])

    def test_duplicate_text_and_image(self):
        from PIL import Image, ImageDraw
        from revision import compare_candidates
        scan = Image.new("L", (1200,1600))
        changed = scan.copy()
        ImageDraw.Draw(changed).rectangle((590,795,610,805),fill=255)
        def fields(price):
            return [(0,0,.1,.1,str(n)) for n in range(10,20)] + [
                (.4,.49,.6,.51,price),(.4,.512,.6,.52,"7085,59")]
        old = scan,fields("22818,88")
        self.assertEqual(compare_candidates(old,old)[0],"same")
        self.assertEqual(compare_candidates(old,(scan,[]))[0],"uncertain")
        verdict, detail = compare_candidates(old,(changed,fields("24518,88")))
        self.assertEqual(verdict,"changed")
        self.assertIn("24518,88",detail)
        self.assertNotIn("7085,59",detail)

    def test_scan_header_not_product_code(self):
        from revision import matching_details
        fields = [(0,.15,.2,.17,"995/303"), (.7,.154,.9,.169,"07.08.2026"),
                  (.3,.308,.4,.32,"27/4200")]
        fields += [(0,.5,.5,.6,f"{i},00") for i in range(10,18)]
        verdict, reason = matching_details(fields,fields.copy())
        self.assertEqual(verdict, "same")
        self.assertIn("995/303", reason)
        self.assertNotIn("27/4200", reason)
        for index, value in [(0,"995/304"),(1,"08.08.2026"),(-1,"18,00")]:
            other = fields.copy()
            other[index] = (*fields[index][:4],value)
            self.assertEqual(matching_details(fields,other)[0], "uncertain")

    def test_clipped_layer_moves_with_sheet(self):
        import pypdfium2 as pdfium
        from revision import group_page_content, apply_numbers
        from pypdf.generic import DecodedStreamObject, NameObject
        writer = PdfWriter()
        page = writer.add_blank_page(500,500)
        stream = DecodedStreamObject()
        stream.set_data(b"q 50 10 100 20 re W n 0 0 500 500 re f Q\n")
        page[NameObject("/Contents")] = writer._add_object(stream)
        group_page_content(writer,page)
        path = self.folder/"clip.pdf"
        writer.write(path)
        apply_numbers(path,{1:[(None,1,((470,25),11))]},[])
        with pdfium.PdfDocument(path) as doc:
            sheet = doc[0]
            bitmap = sheet.render(scale=1,grayscale=True)
            image = bitmap.to_pil()
            self.assertLess(image.getpixel((100,423)),50)
            self.assertGreater(image.getpixel((100,480)),200)
            self.assertGreater(image.getpixel((300,423)),200)

    def test_missing_offer_number(self):
        from revision import order_warnings
        message, = order_warnings({42:("2","source1.pdf")})
        self.assertIn("В имени файла",message)
        self.assertIn("КП 2.1",message)

    def test_table_digit_is_not_footer(self):
        from revision import footer_numbers
        from pypdf.generic import DecodedStreamObject, NameObject, DictionaryObject
        writer = PdfWriter()
        for grid in (True, False):
            page = writer.add_blank_page(595,842)
            font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                     NameObject("/Subtype"): NameObject("/Type1"),
                                     NameObject("/BaseFont"): NameObject("/Helvetica")})
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F"):font})})
            stream = DecodedStreamObject()
            lines = b"503 23 m 503 720 l S 525 23 m 525 720 l S 10 23 m 525 23 l S 10 57 m 525 57 l S "
            stream.set_data((lines if grid else b"") + b"BT /F 5 Tf 512 51 Td (2) Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
        path = self.folder/"table.pdf"
        writer.write(path)
        self.assertEqual(list(footer_numbers(path,1)), [2])

    def test_refresh_without_page_edits(self):
        from revision import footer_numbers, apply_numbers
        path = self.folder / "book.pdf"
        self.make_book("book", [595] * 5)
        apply_numbers(path, {n: [(None, n-1, ((550,25),11))] for n in (2, 4, 5)}, [])
        self.assertEqual(edit_pdf(self.folder, "refresh", {}), (5, 0, 0))
        result = self.folder / "result.pdf"
        self.assertEqual({i: v[0] for i,v in footer_numbers(result,1).items()}, {2:1, 3:2, 4:3, 5:4})
        edit_pdf(self.folder, "refresh", {"start": 2, "number": 7})
        self.assertEqual([v[0] for v in footer_numbers(result,1).values()], [7, 8, 9, 10])

    def test_original_excel_numbering_and_repair(self):
        from unittest.mock import patch
        from assemble import restore_vector_summary
        from revision import footer_numbers, apply_numbers
        path = self.folder/"book.pdf"
        self.make_book("book", [595]*5)
        self.make_book("summary", [1191,1191])
        apply_numbers(path,{n:[(None,n-1,((550,25),11))] for n in (2,5)},[])
        slots = [dict(index=1,physical=3),dict(index=2,physical=4)]
        with patch("assemble.tagged_offer_pages",return_value=slots):
            restore_vector_summary(path,self.folder/"summary.pdf",original=True,
                                   report=[dict(physical=5,printed=4)])
        self.assertEqual([x[0] for x in footer_numbers(path,1).values()],[1,2,3,4])
        writer = PdfWriter(clone_from=path)
        writer.pages[2].replace_contents(None)
        writer.write(self.folder/"legacy.pdf")
        (self.folder/"legacy.pdf").replace(path)
        self.make_book("replacement",[595])
        edit_pdf(self.folder,"insert","2")
        result = self.folder/"result.pdf"
        self.assertEqual([x[0] for x in footer_numbers(result,1).values()],[1,2,3,4,5])
        self.assertEqual(PdfReader(result).pages[3].mediabox.width,1191)

    def test_summary_without_space_warns(self):
        from revision import plan_summary_numbers
        from pypdf.generic import DecodedStreamObject, NameObject
        writer = PdfWriter()
        page = writer.add_blank_page(595,842)
        stream = DecodedStreamObject()
        stream.set_data(b"0 0 595 50 re f")
        page[NameObject("/Contents")] = writer._add_object(stream)
        path = self.folder/"full.pdf"
        writer.write(path)
        changes, expected, warnings = {}, {}, []
        plan_summary_numbers(path,{1:9},{},-1,changes,expected,warnings)
        self.assertFalse(changes)
        self.assertFalse(expected)
        self.assertIn("номер 8",warnings[0])

    def test_separate_messages_by_severity(self):
        from revision import order_warnings, split_notices
        groups = split_notices(order_warnings({
            1: ("2", "КП 2.1 А.pdf"), 2: ("2", "КП 2.3 Б.pdf"),
            3: ("2", "source.pdf"), 4: ("2", "КП 2.1 В.pdf")}))
        self.assertEqual(len(groups["remarks"]), 2)
        self.assertIn("Возможен пропуск", groups["remarks"][0])
        self.assertIn("В имени файла", groups["remarks"][1])
        self.assertEqual(len(groups["warnings"]), 1)
        self.assertIn("повторяется", groups["warnings"][0])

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
