import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import station_finder as stations


class RegionalStationsTest(unittest.IsolatedAsyncioTestCase):
    async def test_new_region_fallback_and_persistent_cache(self):
        payload = {"elements": [
            {"tags": {"ref:esr": "123456", "name": "Freight", "railway:traffic_mode": "mixed"},
             "center": {"lat": 61.0, "lon": 60.0}},
            {"tags": {"esr:user": "123457", "name": "Passenger", "freight": "no"},
             "lat": 61.0, "lon": 60.0},
            {"tags": {"esr:user": "123458", "name": "Unknown"}, "lat": 61.0, "lon": 60.0},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(stations, "STATIONS_FILE", Path(directory) / "cache" / "stations.json"):
                finder = stations.StationFinder()
                response = io.BytesIO(json.dumps(payload).encode())
                with patch.object(stations.urllib.request, "urlopen", side_effect=[TimeoutError(), response]) as request:
                    result = await finder.regional_candidates(61.0, 60.0)
                    self.assertEqual([station["code"] for station in result], ["123456"])
                    self.assertEqual((await finder.regional_candidates(61.0, 60.0))[0]["code"], "123456")
                    self.assertEqual(request.call_count, 2)
                self.assertEqual(stations.StationFinder().find_candidates(61.0, 60.0)[0]["source"], "OSM")

    async def test_timeout_not_reported_as_empty_region(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(stations, "STATIONS_FILE", Path(directory) / "stations.json"):
                finder = stations.StationFinder()
                with patch.object(stations.urllib.request, "urlopen", side_effect=TimeoutError()):
                    with self.assertRaises(stations.StationLookupError):
                        await finder.regional_candidates(61.0, 60.0)


if __name__ == "__main__":
    unittest.main()
