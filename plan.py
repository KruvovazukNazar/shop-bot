"""Розбір файлу плану, який користувач завантажив на сайті (кнопка «Завантажити план»)."""
import json
from config import PRICES

MAX_SIZE = 1_000_000  # 1 МБ


def parse_plan(raw: bytes) -> dict:
    if len(raw) > MAX_SIZE:
        raise ValueError("Файл завеликий (макс. 1 МБ)")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ValueError("Це не JSON-файл")
    if not isinstance(data, dict) or not isinstance(data.get("devices"), list) or not isinstance(data.get("rooms", []), list):
        raise ValueError("Файл не схожий на план із сайту SmartHome")
    return data


def counts(plan: dict) -> dict:
    devs = [d for d in plan.get("devices", []) if isinstance(d, dict)]
    t = lambda d: d.get("type")
    return {
        "rooms": len(plan.get("rooms", [])),
        "lamps": sum(1 for d in devs if t(d) == "lamp"),
        "switches": sum(1 for d in devs if t(d) == "switch"),
        "others": sum(1 for d in devs if t(d) not in ("lamp", "switch")),
    }


def estimate(c: dict) -> int:
    return (PRICES["hub"] + c["rooms"] * PRICES["room"] + c["lamps"] * PRICES["lamp"]
            + c["switches"] * PRICES["switch"] + c["others"] * PRICES["device"])


def summary(c: dict) -> str:
    return f'{c["rooms"]} кімн. · {c["lamps"]} ламп · {c["switches"]} вимик. · {c["others"]} інших пристроїв'
