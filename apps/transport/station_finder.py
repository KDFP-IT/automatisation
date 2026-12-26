import asyncio
from datetime import datetime, timezone, timedelta
import logging
import math
import os
import urllib.parse
from pathlib import Path
from typing import Optional

import rail_catalog

log = logging.getLogger(__name__)
STATIONS_FILE = Path(os.getenv("TRANSPORT_STATIONS_FILE", "/app/stations/freicon-ru-v1.json"))
MAX_STATION_DISTANCE_KM = 80.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 1)


def extract_coords_from_yandex_url(url: str) -> tuple[Optional[tuple[float, float]], Optional[tuple[float, float]]]:
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    rtext_list = qs.get("rtext")
    if not rtext_list:
        return None, None
    raw = urllib.parse.unquote(rtext_list[0])
    points = [p.strip() for p in raw.split("~")]
    if len(points) != 2:
        return None, None

    def _parse_pair(s: str) -> Optional[tuple[float, float]]:
        parts = s.split(",")
        try:
            lat, lon = map(float, parts)
            if abs(lat) <= 90 and abs(lon) <= 180:
                return lat, lon
            return None
        except ValueError:
            return None

    return _parse_pair(points[0]), _parse_pair(points[-1])


class StationFinder:
    def __init__(self):
        # The image always carries a complete snapshot for first start / offline recovery.
        baseline = rail_catalog.read_catalog(rail_catalog.BUNDLED)
        if STATIONS_FILE.exists():
            try:
                cached = rail_catalog.read_catalog(STATIONS_FILE)
                if (rail_catalog.validate(cached) > rail_catalog.validate(baseline)
                        and len(cached["stations"]) >= .9 * len(baseline["stations"])):
                    baseline = cached
            except (OSError, ValueError, TypeError, KeyError):
                log.warning("Повреждён локальный справочник. Используется версия из образа.")
        self.install(baseline)

    def install(self, data):
        self.updated = rail_catalog.validate(data)
        self._stations = data["stations"]

    async def refresh_if_due(self):
        if datetime.now(timezone.utc) - self.updated < timedelta(days=30):
            return
        data = await rail_catalog.download()
        if len(data["stations"]) < .9 * len(self._stations):
            raise ValueError("Слишком много станций исчезло из выгрузки")
        await asyncio.to_thread(rail_catalog.write_catalog, STATIONS_FILE, data)
        self.install(data)
        log.info("Обновлён справочник FreiCON — %s станций", len(self._stations))

    async def periodic_update(self):
        while True:
            try:
                await self.refresh_if_due()
            except Exception:
                log.exception("Сохранён предыдущий справочник FreiCON. Повтор через сутки.")
            await asyncio.sleep(86400)

    def find_candidates(self, lat, lon, *, limit=3, max_distance_km=MAX_STATION_DISTANCE_KM):
        scored = []
        for station in self._stations:
            d = haversine_km(lat, lon, station["lat"], station["lon"])
            if d <= max_distance_km:
                scored.append({**station, "distance_to_point_km": d})
        scored.sort(key=lambda station: station["distance_to_point_km"])
        return scored[:limit]

    async def regional_candidates(self, lat, lon, *, limit=3):
        return self.find_candidates(lat, lon, limit=limit)
