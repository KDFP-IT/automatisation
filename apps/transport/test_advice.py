import json
import unittest
from unittest.mock import patch, AsyncMock

from address_advice import advice
from workbook_routes import Shipment, address_groups, apply_edits
from route_service import matching_suggestion, YandexRouteService


class AdviceTests(unittest.IsolatedAsyncioTestCase):
    def test_old_district(self):
        with patch("address_advice.request", side_effect=[[], [{"value":"город Н, пгт Лесной, д 3","data":{"city":"Н"}}]]) as lookup:
            resp = advice("Область, Старый район, п. Лесной, д 3")
            self.assertEqual(lookup.call_args.args[1]["query"],"Область, Лесной, д 3")
            self.assertEqual(len(resp["values"]),1)

    def test_exact_and_fallback(self):
        company = {"data": {"inn":"1234567890","kpp":"123456789","address":{"value":"Томск, Мира, 8"}}}
        with patch("address_advice.request",return_value=[company]) as lookup:
            direct = advice(inn="1234567890",kpp="123456789")
            self.assertTrue(direct["legal"])
            self.assertEqual(lookup.call_count,1)
            fallback = advice(inn="1234567890",kpp="123456780")
            self.assertIn("КПП не подтверждён", fallback["message"])
            self.assertEqual(lookup.call_args.args[1]["branch_type"], "MAIN")
            self.assertEqual(lookup.call_count,3)

    def test_confirmation_is_scoped(self):
        rows = [Shipment(n, "Томск", "Омск", "", "", "Склад не подтверждён", str(n)) for n in (2,3)]
        groups = address_groups(rows)
        edits = [dict(index=i, group=g, value="Томск", confirmed=True) for i,g in enumerate(groups) if g["confirm"]]
        self.assertEqual(len(edits),2)
        with self.assertRaisesRegex(ValueError, "строках 3"):
            apply_edits(rows,json.dumps(edits[:1]))
        self.assertEqual(apply_edits(rows,json.dumps(edits)), rows)

    def test_initial_and_region(self):
        addr = "Иркутская обл., г. Иркутск, ул. К. Цеткин, д. 16"
        self.assertEqual(matching_suggestion(addr, ["улица Клары Цеткин, 16 Иркутск"]),0)
        self.assertIsNone(matching_suggestion(addr, ["улица Клары Цеткин, 16 Томск"]))

    async def test_shortlist_needs_matching_screenshot(self):
        service = YandexRouteService()
        auto = {"distance_km": 600, "image_file":"road.png", "yandex_url":"?rtext=52.29,104.28~55.35,86.08"}
        tariff = {"rail_station_from":"a","rail_station_to":"b","rail_distance_km":777,"rail_image_file":None}
        service._build_auto_unlocked = AsyncMock(return_value=auto)
        service._tariff = AsyncMock(return_value=tariff)
        service._build_rail_unlocked = AsyncMock(return_value={**tariff,"rail_image_file":"rail.png"})
        result = await service.build_combined_route("a","b",full_route=True)
        self.assertEqual(result["combined_legs"][1]["image"],"rail.png")
        self.assertEqual(service._build_rail_unlocked.await_count,1)
        service._build_rail_unlocked.return_value = {**tariff, "rail_distance_km":888}
        result = await service.build_combined_route("a","b",full_route=True)
        self.assertIsNone(result["combined_legs"])
        self.assertIn("Километраж",result["rail_error"])
