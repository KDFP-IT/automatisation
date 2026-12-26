import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import station_finder
from route_service import open_provider, matching_suggestion, map_query
from workbook_routes import Shipment, address_groups, apply_edits


class AddressChecks(unittest.IsolatedAsyncioTestCase):
    def test_tariff_ignores_footer(self):
        from route_service import displayed_tariff
        footer = "Расстояния между станциями равны соответственно 54 км и 25 км."
        self.assertIsNone(displayed_tariff(footer))
        with self.assertRaises(RuntimeError):
            displayed_tariff("Ошибка: Маршрут не найден...\n" + footer)
        self.assertEqual(displayed_tariff("Тарифное расстояние: 1259 км.\n" + footer), 1259)

    def test_building_suffix(self):
        self.assertEqual(matching_suggestion("Москва, Звездный бульвар, д. 19, стр. 1",
                                            ["Москва, Звёздный бульвар, 19к1", "Москва, Звёздный бульвар, 19с1"]), 1)
        self.assertEqual(matching_suggestion("г. Санкт-Петербург, вн.тер.г. муниципальный округ Невская застава, ул. Профессора Качалова, д.17 литера А",
                                            ["Санкт-Петербург, Профессора Качалова, 17", "Санкт-Петербург, Профессора Качалова, 17А"]), 1)

    def test_edit_matching_destinations_only(self):
        title = "Мост через реку по ул. Мира"
        rows = [Shipment(2, "А", title, "", ""), Shipment(3, title, "Б", "", ""),
                Shipment(4, "В", f"«{title}»", "", "комментарий")]
        groups = address_groups(rows)
        index = next(i for i, g in enumerate(groups) if g["field"] == "address_to" and 2 in g["rows"])
        self.assertEqual(groups[index]["rows"], [2, 4])
        self.assertTrue(groups[index]["hint"])
        self.assertEqual(apply_edits(rows, "[]"), rows)
        raw = json.dumps([dict(index=index, group=groups[index], value="Город, Мира, 2")])
        edited = apply_edits(rows, raw)
        self.assertEqual([r.address_to for r in edited], ["Город, Мира, 2", "Б", "Город, Мира, 2"])
        self.assertEqual(edited[1], rows[1])
        self.assertEqual(edited[2].note, rows[2].note)
        with self.assertRaises(ValueError):
            apply_edits(rows[:2], raw)

    async def test_irkutsk(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(station_finder, "STATIONS_FILE", Path(directory) / "stations.json"):
                stations = await station_finder.StationFinder().regional_candidates(52.29, 104.28, limit=3)
                self.assertIn("932601", [s["code"] for s in stations])

    def test_map_labels(self):
        query = "650021, г. Кемерово, ул. Мира, д. 6, этаж 2, офис 1"
        self.assertEqual(map_query(query), "г. Кемерово, ул. Мира, д. 6")
        self.assertEqual(matching_suggestion(query, ["Томск, Мира, 6", "улица Мира, 6\nКемерово"]), 1)
        self.assertIsNone(matching_suggestion(query, ["Кемерово, Мира, 66"]))
        self.assertIsNone(matching_suggestion("Мира, 6", ["Томск, Мира, 6", "Омск, Мира, 6"]))
        self.assertIsNone(matching_suggestion("Томск, Мира, 2, строение 4", ["Томск, Мира, 4, строение 2"]))
        with self.assertRaises(ValueError):
            map_query("95.11, 86.22")

    async def test_retry_saved_rows(self):
        import app
        done = Shipment(2, "А", "Б", "", "")
        failed = Shipment(3, "А", "В", "", "")
        previous = [(done, [("Авто", [])], ""), (failed, [], "Ошибка")]
        job = {"warnings": [], "done": 0}
        with patch.object(app.service, "build_combined_route", new=AsyncMock(return_value={"mode":"error"})) as call, patch.object(app, "approval_report", return_value="result.docx"):
            await app.run_batch(job, [done, failed], "", "", previous)
            self.assertEqual(call.await_count, 1)
            self.assertEqual(call.await_args.args, ("А", "В"))
            self.assertEqual(job["results"][0], previous[0])
            self.assertEqual(job["done"], 2)

    async def test_http_failure_identifies_provider(self):
        for provider in ("Яндекс Карты", "FreiCON"):
            page = Mock(goto=AsyncMock(return_value=Mock(status=500)))
            with self.assertRaisesRegex(RuntimeError, provider + " — HTTP 500"):
                await open_provider(page, provider, "https://example.invalid", 1000)
