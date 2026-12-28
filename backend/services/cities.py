"""The city a shopper typed: where the stores are asked, and whose prices are shown.

Blinkit and Zepto sell from local shops, so their price is only true for one city. Amazon and Flipkart prices
are shared by every city. City names come from backend/data/cities_in.tsv, so no location service is called.
"""
import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz, process
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..config import DEFAULT_CITY, settings
from ..models import PriceHistory, User, UserPreference

LOCAL_STORES = ("BlinkIt", "Zepto")
_CITY_FILE = Path(__file__).resolve().parent.parent / "data" / "cities_in.tsv"
_CLOSE_ENOUGH = 72  # how alike a misspelt name must be before a city is suggested


@dataclass(frozen=True)
class City:
    name: str
    state: str
    lat: float
    lon: float
    population: int
    label: str  # what is saved: "Chennai", or "Udaipur, Tripura" when a bigger Udaipur exists


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


@lru_cache(maxsize=1)
def _cities() -> tuple[dict[str, City], dict[str, City]]:
    """(by name or "name state", by other spelling). The file lists bigger cities first, and the first one wins."""
    names: dict[str, City] = {}
    spellings: dict[str, City] = {}
    for line in _CITY_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        name, state, lat, lon, population, others = line.split("\t")
        key = _fold(name)
        label = name if key not in names else f"{name}, {state}"
        city = City(name, state, float(lat), float(lon), int(population), label)
        names.setdefault(key, city)
        names.setdefault(f"{key} {_fold(state)}", city)
        for other in filter(None, others.split("|")):
            spellings.setdefault(other, city)
            spellings.setdefault(f"{other} {_fold(state)}", city)
    return names, spellings


def find_city(text: str | None) -> City | None:
    """The city for "Chennai", "chennai, tamil nadu" or an old name such as "Madras"; None when it isn't known."""
    key = _fold(text or "")
    names, spellings = _cities()
    return names.get(key) or spellings.get(key)


def suggest_cities(text: str, limit: int = 3) -> list[City]:
    """The closest names to a misspelt city, preferring bigger cities between equally close ones."""
    key = _fold(text)
    if len(key) < 3:
        return []
    names, spellings = _cities()
    close: dict[str, tuple[float, City]] = {}
    for known in (names, spellings):
        for match, score, _ in process.extract(key, known.keys(), scorer=fuzz.ratio, score_cutoff=_CLOSE_ENOUGH, limit=30):
            city = known[match]
            rank = score + 3 * math.log10(max(city.population, 1))
            if city.label not in close or close[city.label][0] < rank:
                close[city.label] = (rank, city)
    return [city for _, city in sorted(close.values(), key=lambda item: -item[0])[:limit]]


def unknown_city_message(text: str) -> str:
    near = [city.label for city in suggest_cities(text)]
    hint = f" Did you mean {' or '.join([', '.join(near[:-1]), near[-1]] if len(near) > 1 else near)}?" if near else ""
    return f"We don’t know the city “{text.strip()[:60]}”.{hint} You can also enter the nearest bigger city."


def coordinates(label: str) -> tuple[float, float]:
    """Where to ask the stores. The default city keeps the coordinates set in .env."""
    city = find_city(label)
    if city is None or city.label == DEFAULT_CITY:
        return settings.default_lat, settings.default_lon
    return city.lat, city.lon


def user_city(db: Session, user: User | int | None) -> str:
    """The shopper's saved city; the default city for guests and accounts that never gave one."""
    if user is None:
        return DEFAULT_CITY
    row = db.get(UserPreference, user if isinstance(user, int) else user.id)
    saved = row.data.get("city") if row and isinstance(row.data, dict) else None
    return saved or DEFAULT_CITY


def seen_in(city: str | None):
    """Filter for price_history: prices that hold in this city."""
    return or_(PriceHistory.platform.notin_(LOCAL_STORES), PriceHistory.city == (city or DEFAULT_CITY))
