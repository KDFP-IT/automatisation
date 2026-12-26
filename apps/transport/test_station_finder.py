from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import rail_catalog
import station_finder as stations


class RegionalStationsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "stations.json"
        swap = patch.object(stations, "STATIONS_FILE", self.file)
        swap.start()
        self.addCleanup(swap.stop)

    async def test_no_network_when_no_match_or_many_matches(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            finder = stations.StationFinder()
            self.assertEqual(await finder.regional_candidates(0, 0), [])
            for lat, lon in [(52.29, 104.28), (55.35, 86.08), (55.76, 37.62), (55.02, 82.92)]:
                results = await finder.regional_candidates(lat, lon)
                self.assertTrue(results)
                self.assertTrue(all(r["distance_to_point_km"] <= 80 for r in results))
            self.assertFalse(any(s["code"] in ("237558", "060232") for s in finder._stations))

    def test_bad_cache_does_not_break_startup(self):
        self.file.write_text("[]", encoding="utf-8")
        self.assertGreater(len(stations.StationFinder()._stations), 500)

    async def test_monthly_refresh_and_failure(self):
        finder = stations.StationFinder()
        original = finder._stations
        finder.updated = datetime.now(timezone.utc) - timedelta(days=31)
        data = rail_catalog.read_catalog(rail_catalog.BUNDLED)
        data["updated"] = datetime.now(timezone.utc).isoformat()
        with patch.object(rail_catalog, "download", new=AsyncMock(return_value=data)) as download:
            await finder.refresh_if_due()
            await finder.refresh_if_due()
            download.assert_awaited_once()
        self.assertEqual(stations.StationFinder().updated, finder.updated)
        saved = self.file.read_bytes()
        finder.updated -= timedelta(days=31)
        with patch.object(rail_catalog, "download", new=AsyncMock(return_value={**data, "stations": []})):
            with self.assertRaises(ValueError):
                await finder.refresh_if_due()
        self.assertEqual(saved, self.file.read_bytes())
        self.assertEqual(original, finder._stations)

    def test_station_eligibility(self):
        row = dict(code="001200", name="А", realCountryId=2, typeId=1, isValid=True,
                   isVirtual=False, isClosed=False, isFreight=False, coordinates=dict(lat=56, lon=85))
        self.assertEqual(rail_catalog.normalize([row], {}), [])
        ops = {"001200": ["Б", "§ 3"]}
        self.assertEqual(rail_catalog.normalize([row], ops)[0]["code"], "001200")
        for change in (dict(isClosed=True), dict(isVirtual=True), dict(coordinates=None),
                       dict(isValid=False), dict(realCountryId=7)):
            self.assertEqual(rail_catalog.normalize([{**row, **change}], ops), [])

    def test_yandex_coords(self):
        parse = stations.extract_coords_from_yandex_url
        self.assertEqual(parse("https://yandex.ru/maps/?rtext=52.29%2C104.28~55.35%2C86.08"),
                         ((52.29, 104.28), (55.35, 86.08)))
        self.assertEqual(parse("?rtext=~55.35,86.08"), (None, (55.35, 86.08)))
        self.assertEqual(parse("?rtext=91,20~nan,72"), (None, None))
