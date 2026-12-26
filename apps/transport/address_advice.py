"""Suggestions only. Never replace a shipping address without user input."""
import json
import os
import re
import urllib.request

BASE = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, payload):
    token = os.environ.get("DADATA_API_KEY", "").strip()
    if not token:
        raise ValueError("DaData не настроена. Проверьте адрес вручную.")
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(),
        headers={"Authorization": "Token " + token, "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=6) as response:
            items = json.load(response)["suggestions"]
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise ValueError("Invalid suggestions")
            return items
    except (OSError, KeyError, ValueError, TypeError) as error:
        raise ValueError("DaData сейчас недоступна. Адрес можно уточнить вручную.") from error


def simplified_query(address):
    # A fallback for old district names and initials, never an automatic substitution.
    query = re.sub(r"\b(?:ул(?:ица)?\.?)\s+[а-я]\.\s*(?=[а-я]{3,})", "ул ", address, flags=re.I)
    parts = [part.strip() for part in query.split(",")]
    if len(parts) >= 4:
        parts = [part for part in parts if not re.search(
            r"\b(?:район|р-н|с\.п\.|муниципальный округ|вн\.тер\.)", part, re.I)]
    return ", ".join(re.sub(r"^п\.\s+", "", part, flags=re.I) for part in parts)


def advice(address="", inn="", kpp=""):
    address, inn, kpp = address.strip(), inn.strip(), kpp.strip().upper()
    if inn:
        if not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", inn) or (kpp and not re.fullmatch(r"[0-9]{4}[0-9A-Z]{2}[0-9]{3}", kpp)):
            raise ValueError("Проверьте ИНН (10 или 12 цифр) и КПП (9 знаков).")
        for branch in ([kpp, ""] if kpp else [""]):
            payload = dict(query=inn, **({"kpp": branch} if branch else {"branch_type": "MAIN"}))
            choices = set()
            for item in request("findById/party", payload):
                data = item.get("data") or {}
                if data.get("inn") != inn or data.get("invalid") or (branch and data.get("kpp") != branch):
                    continue
                addr = data.get("address") or {}
                details = addr.get("data") or {}
                if addr.get("value") and not details.get("invalidity") and str(details.get("qc")) not in ("1", "3"):
                    choices.add(addr["value"])
            if len(choices) == 1:
                reason = "КПП не подтверждён. Адрес головной организации по ИНН. " if kpp and not branch else ""
                return {"values": sorted(choices), "legal": True,
                        "message": reason + "Юридический адрес. Подтвердите, что отгрузка идёт именно отсюда."}
            if choices:
                raise ValueError("Найдено несколько адресов организации. Уточните склад вручную.")
        raise ValueError("Не найден однозначный адрес по реквизитам. Укажите склад вручную.")
    if not address:
        raise ValueError("Укажите адрес или ИНН.")
    values = []
    items = request("suggest/address", {"query": address, "count": 3})
    shorter = simplified_query(address)
    if not items and shorter and shorter != address:
        items = request("suggest/address", {"query": shorter, "count": 3})
    for item in items:
        data = item.get("data") or {}
        if any(data.get(k) for k in ("flat", "room")):
            continue
        if item.get("value") and (data.get("city") or data.get("settlement")):
            values.append(item["value"])
    return {"values": list(dict.fromkeys(values)), "legal": False,
            "message": "Сверьте город, улицу и номер дома перед выбором." if values else "Совпадений нет. Уточните адрес вручную."}
