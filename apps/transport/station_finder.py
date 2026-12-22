import asyncio
import json
import math
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
STATIONS_FILE = Path(os.getenv("TRANSPORT_STATIONS_FILE", str(BASE_DIR / "stations_ru.json")))

# Стартовый справочник проверенных станций (автоматически пополняется через OSM при новых регионах)
MAX_STATION_DISTANCE_KM = 80.0

STARTER_STATIONS = [
    # Regional offline coverage; ESR and commercial operations: https://tr4.info/station/205608
    # Coordinates and operations: https://www.alta.ru/railway/station/20560/
    {"code": "205608", "name": "Лужки-Орловские", "lat": 52.931679, "lon": 36.095706, "freight": True, "source": "directory"},
    # ESR: https://tr4.info/station/216000; coordinates and operations: https://www.alta.ru/railway/station/21600/
    {"code": "216000", "name": "Орёл", "lat": 52.979401, "lon": 36.112363, "freight": True, "source": "directory"},
    # Azov: https://railwayz.info/photolines/station/10123
    {"code": "510806", "name": "Азов", "lat": 47.0985113, "lon": 39.4173838, "freight": True},
    # Kleshchikha: https://online.freicon.ru/info/stations/850204
    {"code": "850204", "name": "Клещиха", "lat": 54.96605301, "lon": 82.81941986, "freight": True},
    {"code": "870000", "name": "Кемерово-Сортировочное", "lat": 55.32352, "lon": 86.03967, "freight": True},
    {"code": "871304", "name": "Предкомбинат (Кемерово)", "lat": 55.36028, "lon": 86.03016, "freight": True},
    {"code": "850007", "name": "Инская (Новосибирск)", "lat": 54.96436, "lon": 83.11963, "freight": True},
    {"code": "851207", "name": "Новосибирск-Западный", "lat": 54.9954, "lon": 82.8546, "freight": True},
    {"code": "890108", "name": "Красноярск-Северный", "lat": 56.07316, "lon": 92.93315, "freight": True},
    {"code": "874302", "name": "Томск-Грузовой", "lat": 56.52373, "lon": 84.95336, "freight": True},
    {"code": "874001", "name": "Томск II", "lat": 56.50674, "lon": 84.99835, "freight": True},
    {"code": "860009", "name": "Новокузнецк-Сортировочный", "lat": 53.74396, "lon": 87.05936, "freight": True},
    {"code": "864207", "name": "Новокузнецк-Северный", "lat": 53.89293, "lon": 87.24904, "freight": True},
    {"code": "190609", "name": "Столбовая", "lat": 55.2484, "lon": 37.4932, "freight": True},
    {"code": "525407", "name": "Краснодар-Сортировочный", "lat": 45.0367, "lon": 39.0417, "freight": True},
    {"code": "032302", "name": "Новолисино", "lat": 59.5744, "lon": 30.5474, "freight": True},
    {"code": "840109", "name": "Барнаул", "lat": 53.3513, "lon": 83.7568, "freight": True},
    {"code": "030006", "name": "Санкт-Петербург-Сортировочный-Московский", "lat": 59.8755, "lon": 30.4159, "freight": True},
    {"code": "237558", "name": "Санино", "lat": 55.584, "lon": 37.1382, "freight": True},
    # 060232 Москва-Товарная: 55°48′12″ с.ш. 37°37′28″ в.д. (~55.8033, 37.6244); грузовые операции закрыты с 03.2016 (знак «X»), поэтому по умолчанию не выбирается как грузовая
    {"code": "060232", "name": "Москва-Товарная-Октябрьская", "lat": 55.8033, "lon": 37.6244, "freight": False},
    {"code": "198207", "name": "Москва-Товарная-Смоленская", "lat": 55.7722, "lon": 37.5565, "freight": True},
    {"code": "195406", "name": "Москва-Лосиноостровская", "lat": 55.8626, "lon": 37.6833, "freight": True},
    {"code": "831203", "name": "Омск-Восточный", "lat": 54.9467, "lon": 73.4417, "freight": True},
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
    req = urllib.request.Request(url, headers={"User-Agent": "kdfp-route-planner/1.0 (transport schemes)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data:
                return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception:
        pass
    return None


class StationLookupError(RuntimeError):
    pass


def _overpass_fetch_stations_sync(lat: float, lon: float, radius_m: int = 80000) -> list[dict]:
    area = f"(around:{radius_m},{lat},{lon})"
    query = (
        '[out:json][timeout:20];('
        + ''.join(f'nwr["railway"~"^(station|yard)$"]["{key}"~"^[0-9]{{6}}$"]{area};'
                  for key in ('esr:user', 'ref:esr'))
        + ');out center;'
    )
    data = urllib.parse.urlencode({"data": query}).encode("utf-8")
    errors = []
    for endpoint in ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter"):
        req = urllib.request.Request(
            endpoint, data=data,
            headers={"User-Agent": "kdfp-route-planner/1.0 (transport schemes)",
                     "Accept": "application/json",
                     "Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("remark") or not isinstance(payload.get("elements"), list):
                raise ValueError("неполный ответ справочника")
            break
        except (OSError, ValueError) as error:
            errors.append(str(error))
    else:
        raise StationLookupError("Справочник станций OpenStreetMap недоступен: " + "; ".join(errors))

    found = []
    for element in payload["elements"]:
        tags = element.get("tags", {})
        code = str(tags.get("esr:user") or tags.get("ref:esr") or "").strip()
        name = str(tags.get("name", "")).strip()
        coords = element.get("center", element)
        # An ESR code alone does not establish that a station accepts freight.
        freight = (tags.get("freight") == "yes" or tags.get("railway:freight") == "yes"
                   or tags.get("railway:traffic_mode") in ("freight", "mixed")
                   or tags.get("station") == "freight")
        if tags.get("freight") == "no" or tags.get("railway:freight") == "no":
            freight = False
        if len(code) == 6 and code.isascii() and code.isdigit() and name and freight:
            if "lat" in coords and "lon" in coords:
                found.append({"code": code, "name": name, "lat": float(coords["lat"]),
                              "lon": float(coords["lon"]), "freight": True, "source": "OSM"})
    return found


class StationFinder:
    def __init__(self) -> None:
        self._stations: list[dict] = []
        self._load_or_init()

    def _load_or_init(self) -> None:
        if STATIONS_FILE.exists():
            try:
                cached = json.loads(STATIONS_FILE.read_text(encoding="utf-8"))
                # The bundled stations augment previously collected cache entries.
                stations = {station["code"]: station for station in cached}
                stations.update({station["code"]: station for station in STARTER_STATIONS})
                self._stations = list(stations.values())
                return
            except Exception:
                pass
        self._stations = list(STARTER_STATIONS)
        self._save()

    def _save(self) -> None:
        STATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary = STATIONS_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._stations, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(STATIONS_FILE)

    def _find_nearest_in_cache(self, lat: float, lon: float) -> Optional[dict]:
        best = None
        best_dist = float("inf")
        for st in self._stations:
            d = haversine_km(lat, lon, float(st["lat"]), float(st["lon"]))
            if d < best_dist:
                best_dist = d
                best = {**st, "distance_to_point_km": d}
        return best

    def find_candidates(self, lat: float, lon: float, *, limit: int = 3, max_distance_km: float = MAX_STATION_DISTANCE_KM) -> list[dict]:
        scored = []
        for st in self._stations:
            if not st.get("freight"):
                continue
            d = haversine_km(lat, lon, float(st["lat"]), float(st["lon"]))
            if d <= max_distance_km:
                scored.append({**st, "distance_to_point_km": d})
        scored.sort(key=lambda s: s["distance_to_point_km"])
        return scored[:limit]

    async def geocode_fallback(self, address: str) -> Optional[tuple[float, float]]:
        return await asyncio.to_thread(_nominatim_geocode_sync, address)

    async def regional_candidates(self, lat: float, lon: float, *, limit: int = 3) -> list[dict]:
        candidates = self.find_candidates(lat, lon, limit=limit)
        if candidates:
            return candidates
        new_stations = await asyncio.to_thread(
            _overpass_fetch_stations_sync, lat, lon, int(MAX_STATION_DISTANCE_KM * 1000)
        )
        existing_codes = {station["code"] for station in self._stations}
        added = 0
        for station in new_stations:
            if station["code"] not in existing_codes:
                self._stations.append(station)
                existing_codes.add(station["code"])
                added += 1
        if added:
            self._save()
        return self.find_candidates(lat, lon, limit=limit)

    async def find_nearest_station(self, lat: float, lon: float) -> Optional[dict]:
        candidates = await self.regional_candidates(lat, lon, limit=1)
        return candidates[0] if candidates else None
