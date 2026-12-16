import asyncio
import json
import math
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
STATIONS_FILE = BASE_DIR / "stations_ru.json"

# Стартовый справочник проверенных станций (автоматически пополняется через OSM при новых регионах)
STARTER_STATIONS = [
    {"code": "870000", "name": "Кемерово-Сортировочное", "lat": 55.32352, "lon": 86.03967, "freight": True},
    {"code": "871304", "name": "Предкомбинат (Кемерово)", "lat": 55.36028, "lon": 86.03016, "freight": True},
    {"code": "850007", "name": "Инская (Новосибирск)", "lat": 54.96436, "lon": 83.11963, "freight": True},
    {"code": "890108", "name": "Красноярск-Северный", "lat": 56.07316, "lon": 92.93315, "freight": True},
    {"code": "874302", "name": "Томск-Грузовой", "lat": 56.52373, "lon": 84.95336, "freight": True},
    {"code": "874001", "name": "Томск II", "lat": 56.50674, "lon": 84.99835, "freight": True},
    {"code": "860009", "name": "Новокузнецк-Сортировочный", "lat": 53.74396, "lon": 87.05936, "freight": True},
    {"code": "864207", "name": "Новокузнецк-Северный", "lat": 53.89293, "lon": 87.24904, "freight": True},
]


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
    points = [p.strip() for p in raw.split("~") if "," in p]
    if len(points) < 2:
        return None, None

    def _parse_pair(s: str) -> Optional[tuple[float, float]]:
        parts = s.split(",")
        try:
            return float(parts[0]), float(parts[1])
        except Exception:
            return None

    return _parse_pair(points[0]), _parse_pair(points[-1])


def _nominatim_geocode_sync(address: str) -> Optional[tuple[float, float]]:
    url = (
        "https://nominatim.openstreetmap.org/search?"
        + urllib.parse.urlencode({"q": address, "format": "json", "limit": "1"})
    )
    req = urllib.request.Request(url, headers={"User-Agent": "ymaps-route-mvp/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data:
                return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception:
        pass
    return None


def _overpass_fetch_stations_sync(lat: float, lon: float, radius_m: int = 80000) -> list[dict]:
    query = (
        f'[out:json][timeout:15];'
        f'node["railway"="station"]["esr:user"~"^[0-9]{{6}}$"](around:{radius_m},{lat},{lon});'
        f'out body;'
    )
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    req = urllib.request.Request(
        "https://overpass-api.de/api/interpreter",
        data=data,
        headers={"User-Agent": "ymaps-route-mvp/1.0"},
    )
    found = []
    try:
        with urllib.request.urlopen(req, timeout=18) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            for el in payload.get("elements", []):
                tags = el.get("tags", {})
                code = str(tags.get("esr:user", "")).strip()
                name = str(tags.get("name", "")).strip()
                if len(code) == 6 and name and "lat" in el and "lon" in el:
                    found.append({
                        "code": code,
                        "name": name,
                        "lat": float(el["lat"]),
                        "lon": float(el["lon"]),
                        "freight": True,
                    })
    except Exception as e:
        print(f"[StationFinder] Overpass fallback недоступен: {e}")
    return found


class StationFinder:
    def __init__(self) -> None:
        self._stations: list[dict] = []
        self._load_or_init()

    def _load_or_init(self) -> None:
        if STATIONS_FILE.exists():
            try:
                self._stations = json.loads(STATIONS_FILE.read_text(encoding="utf-8"))
                return
            except Exception:
                pass
        self._stations = list(STARTER_STATIONS)
        self._save()

    def _save(self) -> None:
        STATIONS_FILE.write_text(
            json.dumps(self._stations, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _find_nearest_in_cache(self, lat: float, lon: float) -> Optional[dict]:
        best = None
        best_dist = float("inf")
        for st in self._stations:
            d = haversine_km(lat, lon, float(st["lat"]), float(st["lon"]))
            if d < best_dist:
                best_dist = d
                best = {**st, "distance_to_point_km": d}
        return best

    async def geocode_fallback(self, address: str) -> Optional[tuple[float, float]]:
        return await asyncio.to_thread(_nominatim_geocode_sync, address)

    async def find_nearest_station(self, lat: float, lon: float) -> Optional[dict]:
        best = self._find_nearest_in_cache(lat, lon)
        if best and best["distance_to_point_km"] <= 60.0:
            return best

        # Если рядом в локальном файле нет станции — добираем из OSM и кэшируем в stations_ru.json
        new_stations = await asyncio.to_thread(_overpass_fetch_stations_sync, lat, lon, 80000)
        if new_stations:
            existing_codes = {s["code"] for s in self._stations}
            added = 0
            for ns in new_stations:
                if ns["code"] not in existing_codes:
                    self._stations.append(ns)
                    existing_codes.add(ns["code"])
                    added += 1
            if added:
                self._save()
                print(f"[StationFinder] В базу stations_ru.json добавлено новых станций: {added}")

        return self._find_nearest_in_cache(lat, lon)