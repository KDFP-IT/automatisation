import sys
import unittest
from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as pd


class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(pd.TEMPLATE) as z:
            cls.ref = pd.load_parts(z)

    def convert(self, content):
        doc = pd.ET.fromstring(f'<w:document xmlns:w="{pd.W}" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><w:body>{content}</w:body></w:document>')
        parts = {**self.ref, pd.MAIN: doc}
        for _ in range(2):
            c = pd.Check(True)
            pd.structural_roles(c, parts)
            pd.text_style_fidelity(c, parts, self.ref)
        return doc

    def test_profile(self):
        self.assertEqual(len(pd.profile.BY_STYLE), 14)
        self.assertFalse(set(pd.profile.BY_STYLE) - set(pd.styles(self.ref[pd.STYLES])))

    def test_literal(self):
        d = self.convert('<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>2.3.1 Проектные решения</w:t></w:r></w:p>')
        self.assertEqual(pd.style(pd.one(d, ".//w:p")), "3Ctrl3")
        self.assertEqual(pd.xp(d, ".//w:numId/@w:val"), ["0"])

    def test_not_heading(self):
        self.assertIsNone(pd.profile.explicit_heading("2.3 МПа при температуре 20 °С."))
        self.assertIsNone(pd.profile.explicit_heading("2.3.2026 Дата работ"))

    def test_math(self):
        d = self.convert('<w:p><w:r><w:t>По формуле определяем значение.</w:t></w:r><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></w:p><w:p><m:oMath/></w:p>')
        self.assertEqual(pd.xp(d, ".//w:pStyle/@w:val"), ["CtrlAlt0"])
        self.assertEqual(len(pd.xp(d, ".//*[local-name()='oMath']")), 2)

    def test_list_format(self):
        d = self.convert('<w:p><w:pPr><w:pStyle w:val="CtrlAlt1"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial"/><w:b/><w:highlight w:val="yellow"/></w:rPr><w:t>Данные</w:t></w:r></w:p>')
        self.assertFalse(pd.xp(d, ".//w:rFonts"))
        self.assertEqual(len(pd.xp(d, ".//w:b|.//w:highlight")), 2)


    def test_requirements_trace_to_word_and_code(self):
        import ast
        import json
        root = Path(pd.__file__).parent
        rules = json.loads((root / "pd_rules.json").read_text(encoding="utf8"))
        self.assertEqual(len({r["id"] for r in rules}), len(rules))
        with ZipFile(pd.TEMPLATE) as z:
            comments = pd.ET.fromstring(z.read("word/comments.xml"))
        self.assertEqual({int(c.get(pd.w("id"))) for c in comments},
                         {n for rule in rules for n in rule["comments"]})
        for rule in rules:
            if rule["coverage"] == "missing":
                continue
            self.assertTrue(rule["handlers"])
            for handler in rule["handlers"]:
                mod, _, function = handler.partition(".")
                tree = ast.parse((root / (mod + ".py")).read_text(encoding="utf-8-sig"))
                if function:
                    self.assertIn(function, {getattr(n, "name", "") for n in tree.body})

    def test_title_budget_preserves_tall_rows_and_is_stable(self):
        from copy import deepcopy
        for height, changed in [(2678, True), (3675, False)]:
            doc = deepcopy(self.ref[pd.MAIN])
            rows = pd.xp(doc, "./w:body/w:tbl[1]/w:tr")
            p, *rest = pd.xp(rows[9], ".//w:t")
            for node in rest:
                node.text = ""
            p.text = "Объект " * 51
            h = pd.one(rows[9], "./w:trPr/w:trHeight")
            h.attrib.pop(pd.w("hRule"), None)
            h.set(pd.w("val"), str(height))
            # The reference volume label is a placeholder until the project is filled.
            for t in pd.xp(doc, "./w:body/w:tbl[1]//w:t"):
                if (t.text or "").strip().lower() == "том":
                    t.text = "Том 1"
            original = pd.plain(doc)
            c = pd.Check(True)
            for _ in range(2):
                pd.cover_title_space(c, doc)
            self.assertEqual(len(c.findings), int(changed))
            self.assertEqual(pd.plain(doc), original)

    def test_field_result_is_not_a_heading(self):
        d = self.convert('<w:p><w:r><w:instrText> PAGEREF _Ref </w:instrText></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>2.3 Высотные отметки</w:t></w:r></w:p>')
        self.assertFalse(pd.xp(d, ".//w:pStyle"))

    def test_symbols_and_emphasis(self):
        d = self.convert('<w:p><w:pPr><w:pStyle w:val="CtrlAlt2"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Symbol"/></w:rPr><w:t>+ </w:t></w:r><w:r><w:rPr><w:i/><w:vertAlign w:val="superscript"/></w:rPr><w:t>2</w:t></w:r></w:p>')
        self.assertEqual(pd.xp(d, ".//w:rFonts/@w:ascii"), ["Symbol"])
        self.assertEqual(len(pd.xp(d, ".//w:i|.//w:vertAlign")), 2)
