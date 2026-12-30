from types import SimpleNamespace
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pd_geometry as g


def glyph(x, y, letter="А"):
    return dict(text=letter, top=y, bottom=y+10, x0=x, x1=x+6, upright=True)


def page(xs=(50, 300, 550), chars=None, bottom=430, label=""):
    def rule(y, colour=0):
        return dict(x0=50, x1=550, width=500, top=y, stroking_color=colour)
    return SimpleNamespace(
        chars=[glyph(65+i*7,60,c) for i,c in enumerate(label)] + (chars or []),
        width=600, height=800,
        vertical_edges=[dict(x0=x, top=80, bottom=bottom, height=bottom-80) for x in xs],
        horizontal_edges=[rule(45,(.9,.5,.1)),rule(745,(.9,.5,.1)),rule(80),rule(120),rule(bottom)])


def issues(*pages):
    return g.catalogue([None,None,*pages],lambda:None)


class GeometryTests(unittest.TestCase):
    def test_header_and_continuation(self):
        self.assertFalse(issues(page(bottom=730), page(label="Продолжение таблицы 2.1")))
        self.assertEqual(issues(page(bottom=730),page())[0]["kind"], "break")
        self.assertFalse(issues(page(bottom=730),page(label="Таблица 2.2")))

    def test_width_tolerance_and_grouping(self):
        self.assertFalse(issues(page(xs=(50,300,555))))
        wide = page(xs=(50,300,585))
        result = issues(wide,wide,wide,page(),wide)
        self.assertEqual([(i["page"],i.get("last")) for i in result],[(3,5),(7,None)])
        self.assertEqual(issues(page(bottom=750))[0]["kind"],"overflow")

    def test_overlapping_text(self):
        normal = [glyph(65+i*7,96) for i in range(5)]
        self.assertFalse(issues(page(chars=normal)))
        result = issues(page(chars=normal+[glyph(66+i*7,99) for i in range(5)]))
        self.assertEqual(result[0]["kind"],"overlap")

    def test_crossed_lines_and_merged_cells(self):
        self.assertEqual(issues(page(chars=[glyph(297,99)]))[0]["kind"], "cell")
        merged = page(chars=[glyph(297,99)])
        merged.vertical_edges[1]["top"] = 120
        self.assertFalse(issues(merged))
        self.assertEqual(issues(page(chars=[glyph(100,115),glyph(107,115)]))[0]["kind"], "row")
        self.assertEqual(issues(page(chars=[glyph(57,739)]))[0]["kind"], "clipped")

    def test_header_footer_and_rotated_text(self):
        chars = [glyph(297,20), glyph(297,750)] + [dict(glyph(80,90),upright=False)]*5
        self.assertFalse(issues(page(chars=chars)))
