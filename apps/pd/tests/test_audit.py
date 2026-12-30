import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_pd as c
import pd_audit as audit
import pd_vision as ai


class AuditTests(unittest.TestCase):
    def test_statuses_do_not_hide_geometry_ranges_or_uncertainty(self):
        items = [dict(kind=k, page=i, verdict="ok") for i, k in
                 enumerate(("caption", "sparse", "break", "audit", "overflow", "columns", "empty", "overlap"), 1)]
        items.extend([dict(kind="break", page=10, last=14, verdict="ok"),
                      dict(kind="audit", page=15), dict(kind="audit", page=18, verdict="uncertain")])
        pending, accepted, unchecked = audit.classify(items)
        self.assertEqual([x["page"] for x in accepted], [1,2,3,4])
        self.assertEqual([x["page"] for x in pending], [5,6,7,8,10,18])
        self.assertEqual([x["page"] for x in unchecked], [15])

    def test_diverse_independent_pages(self):
        def page(count):
            lines = [dict(height=30, top=130, x0=i*50) for i in range(count)]
            return SimpleNamespace(height=800, width=600, vertical_edges=lines, images=[])
        pages = [page(n) for n in (15, 15, 9, 0, 0, 9, 0, 0, 6, 0, 0, 5)]
        ranked = audit.rank_sheets(pages, lambda:None)
        self.assertEqual([x["page"] for x in audit.select([], ranked, [])], [3,9,12])
        chosen = audit.select([dict(page=3, last=8)], ranked, [dict(page=12)])
        self.assertEqual([x["page"] for x in chosen], [9])

    @patch.dict(os.environ, OPENWEBUI_API_KEY="test")
    @patch.object(ai, "picture", return_value="sample")
    @patch.object(ai, "api")
    def test_reserve_blind_review_and_parse_category(self, api, picture):
        api.side_effect = [[{"id":"local"}]] + [
            {"choices":[{"finish_reason":"stop","message":{"parsed":{
                "verdict":"issue", "kind":"split_row", "reason":"Разрыв строки"}}}]}]*3
        items = [dict(kind="columns", page=n, message="Пропуск") for n in (3,4,5)]
        items.append(dict(kind="audit", page=8, message="Подсказка невидима"))
        result = ai.review(None, items, True, lambda:None, 10)
        self.assertEqual(result["answered"], 3)
        self.assertEqual(items[-1]["category"], "split_row")
        self.assertNotIn("Подсказка", str(api.call_args.args[2]))
        self.assertIn("ai_error", items[2])

    def document(self, label, content):
        return c.ET.fromstring(f"""<w:document xmlns:w="{c.W}"><w:body>
            <w:p><w:pPr><w:pStyle w:val="CtrlAltT"/></w:pPr><w:r><w:t>{label}</w:t></w:r></w:p>
            <w:tbl><w:tr><w:trPr><w:cantSplit w:val="0"/></w:trPr>
            <w:tc><w:p><w:r><w:t>{content}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
            </w:body></w:document>""".encode())

    def test_only_unique_split_and_matching_category(self):
        a,b = "Участок автомобильной", "дороги общего пользования"
        tree = self.document("Отдельное название", a+" "+b)
        hint = dict(kind="audit", page=1, category="split_row", verdict="issue")
        pages = [(a,.9), ("Лист 2 "+b,.5)]
        for wrong in (dict(verdict="ok"),dict(kind="overflow"),dict(page=2),dict(category="other")):
            self.assertIsNone(audit.propose(tree, pages, {**hint,**wrong}))
        self.assertIsNone(audit.propose(tree, [(a,.9),(a+b,.8)], hint))
        self.assertIsNotNone(audit.propose(tree, pages, hint))
        self.assertEqual(c.xp(tree,".//w:cantSplit/@w:val"), ["1"])
        self.assertIsNone(audit.propose(tree, pages, hint))

    def test_repair_rechecks_paginated_output_and_keeps_source_on_failure(self):
        title, header = "Сводные показатели", "Протяжённость"
        tree = self.document(title, header)
        hint = dict(kind="audit", page=1, category="caption", verdict="issue")
        before = [("Текст "+title, .9), ("Лист 2 "+header, .5), ("Финал", .85)]
        after = [("Текст", .7), ("Лист 2 "+title+" "+header, .7), before[-1]]
        with TemporaryDirectory() as d:
            path = Path(d)/"input.docx"
            with ZipFile(path,"w") as z:
                z.writestr(c.MAIN, c.serialize(tree))
                z.writestr(c.STYLES, f'<w:styles xmlns:w="{c.W}"/>')
            for pages, reject in ((before,False),(after[:-1],False),(after[:2]+[("Пропажа",.6)],False),
                                  (after,True),(after,False)):
                item = hint.copy()
                with patch.object(audit.visual,"scan",return_value=pages):
                    out, pdf, fixed = audit.repair(path,"old",before,[item],Path(d),lambda _: "new",
                                                   lambda:None,lambda *_: reject)
                if pages != after or reject:
                    self.assertEqual((out, pdf, fixed), (path,"old",[]))
                    self.assertNotIn("repaired",item)
                else:
                    self.assertEqual((pdf, fixed[0]["to"]), ("new",2))
                    with ZipFile(out) as z:
                        self.assertTrue(c.element_on(c.one(c.read(z,c.MAIN),".//w:keepNext")))
                with ZipFile(path) as z:
                    self.assertFalse(c.xp(c.read(z,c.MAIN),".//w:keepNext"))
