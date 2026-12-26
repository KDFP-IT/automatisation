"""Offline snapshot of the public FreiCON station directory for Russia."""
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import urllib.request

SOURCE = "https://online.freicon.ru/api/v1/online/reference/"
BUNDLED = Path(__file__).with_name("rail_catalog.json")
# Check individual cargo operations for common hubs, including mixed-use stations.
CHECK_CODES = """932601 205608 216000 510806 850204 870000 871304 850007 851207
890108 874302 874001 860009 864207 190609 525407 032302 840109 030006 237558 060232
198207 195406 831203 060001 060209 180006 181102 181403 181704 181808 191405 191509 191547 193307 193504 194009 194206 194300 195603 196004 196108 198002 199407 230008 230600
780001 780302 800008 800101 800605 850505 850609 851508 860102 860206 870104
873901 890004 890201 930004 970001 970406 970431 980003 520901 790003 790431
797303 799402 828501 830003 830304 831504 832668 873308 891401 892103 913403
940006 100001 018409 210201 210305 220307 234808 237908 250302 260003 260107
262704 270202 270306 270403 290403 300107 300304 520808 524404 532909 543301
611405 620404 620508 630001 630209 645401 654504 657907 760008 761104
014605 034100 191602 198230 260408 523312 767810""".split()


def normalize(stations, operations):
    rows = []
    for item in stations:
        code = item["code"]
        point = item.get("coordinates") or {}
        lat, lon = point.get("lat"), point.get("lon")
        if (item.get("realCountryId") != 2 or item.get("typeId") != 1
                or item.get("isValid") is not True or item.get("isClosed") is not False
                or item.get("isVirtual") is not False or not re.fullmatch(r"[0-9]{6}", code)
                or not item.get("name") or not valid_point(lat, lon)):
            continue
        ops = operations.get(code, [])
        cargo = any(op.startswith("§") for op in ops)
        if "Х" in ops or "X" in ops:
            continue
        if not cargo and (item.get("isFreight") is not True or ops
                          or re.search(r"пассажир|\(эксп|\(перев", item["name"], re.I)):
            continue
        rows.append(dict(code=code, name=item["name"].strip(), lat=lat, lon=lon,
                         freight=True, source="operations" if cargo else "freicon"))
    return sorted(rows, key=lambda row: row["code"])


def valid_point(lat, lon):
    return (isinstance(lat, (int, float)) and isinstance(lon, (int, float))
            and 40 <= lat <= 83 and (18 <= lon <= 180 or -180 <= lon <= -168))


def snapshot(stations, operations):
    return dict(schema=1, updated=datetime.now(timezone.utc).isoformat(),
                source=SOURCE, total=len(stations), stations=normalize(stations, operations))


def validate(data):
    if data["schema"] != 1 or data["source"] != SOURCE:
        raise ValueError("Неверный формат справочника")
    updated = datetime.fromisoformat(data["updated"])
    if updated.tzinfo is None or updated > datetime.now(timezone.utc):
        raise ValueError("Неверная дата справочника")
    rows = data["stations"]
    codes = set()
    for row in rows:
        code = row["code"]
        if (not re.fullmatch(r"[0-9]{6}", code) or code in codes
                or not isinstance(row["name"], str) or not row["name"].strip()
                or row["freight"] is not True or row["source"] not in ("operations", "freicon")
                or not valid_point(row["lat"], row["lon"])):
            raise ValueError("Неверная запись станции")
        codes.add(code)
    if len(codes) < 500 or not {"932601", "870000", "851207"} <= codes:
        raise ValueError("Неполный справочник станций")
    return updated


def read_catalog(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    validate(data)
    return data


def write_catalog(path, data):
    validate(data)
    path.parent.mkdir(exist_ok=True, parents=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temp, path)


def fetch(path):
    with urllib.request.urlopen(SOURCE + path, timeout=30) as response:
        return json.load(response)


async def download():
    records = []
    total = None
    for page in range(1, 401):
        data = await asyncio.to_thread(fetch, f"stations?page={page}&limit=100&countryId=2")
        if total is None:
            total = data["total"]
        if (data["total"] != total or data["offset"] != len(records)
                or len(data["stations"]) != min(100, total - len(records))):
            raise ValueError("Справочник изменился при загрузке")
        records.extend(data["stations"])
        await asyncio.sleep(1)
        if len(records) == total:
            break
    if len(records) != total or len({s["code"] for s in records}) != total:
        raise ValueError("Неполный список либо повторяющиеся коды станций")
    operations = {}
    for code in CHECK_CODES:
        data = await asyncio.to_thread(fetch, f"station-operations?stationId={int(code)}")
        if data["stationId"] != int(code):
            raise ValueError("Код станции не совпадает")
        operations[code] = [op["code"].strip() for op in data["operations"]]
        await asyncio.sleep(1)
    return snapshot(records, operations)
