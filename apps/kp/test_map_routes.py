from io import BytesIO
import unittest

from openpyxl import load_workbook
from openwebui import map_routes, routes_excel, export_routes


class MapExportTest(unittest.TestCase):
    def test_address_cleanup_and_override(self):
        rows = [["650021, Кемерово, Мира, 6, стр. 2, этаж 1, офис 3", "Мост через реку", "Склад не подтверждён"]]
        self.assertEqual(map_routes(rows)[0][1], "Мост через реку")
        result = map_routes(rows, "Томск, Мира, 2")
        workbook = load_workbook(BytesIO(routes_excel(result)))
        origin, target, note = list(workbook["Маршруты"].values)[1]
        self.assertEqual(origin, "Кемерово, Мира, 6, стр. 2")
        self.assertEqual(target, "Томск, Мира, 2")
        for value in rows[0]:
            self.assertIn(value, note)

    def test_missing_address(self):
        row = [[None, None, "На проверке: адрес отправления, адрес объекта."]]
        self.assertIn("На проверке: адрес отправления.", map_routes(row, "Томск")[0][2])
        self.assertEqual(map_routes(row)[0][:2], [None, None])

    def test_supplier_ids_only_when_unambiguous(self):
        doc = {"routes":[["Томск","Кемерово","Адрес объекта не указан"]], "approval":[{"inn":"0123456789","kpp":"012345678"}]}
        result=export_routes(doc)
        self.assertIn("Склад не подтверждён",result[0][2])
        book=load_workbook(BytesIO(routes_excel(result)))
        self.assertEqual(list(book.active.values)[1][3:],("0123456789","012345678"))
        doc["approval"].append({"inn":"1234567890"})
        self.assertEqual(len(export_routes(doc)[0]),3)
