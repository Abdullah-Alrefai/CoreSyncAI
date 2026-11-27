"""Online food lookup: USDA FoodData Central and Open Food Facts.

Searches return FoodResult objects (per 100 g). A result is saved to the
local `foods` table, which doubles as a cache, only when the user picks it
(see get_or_cache).

Every function takes an optional httpx.Client so tests can pass one with a
mock transport.
"""

from __future__ import annotations

import re
import string
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.config import get_settings
from core.models import Food

USDA_BASE = "https://api.nal.usda.gov/fdc/v1"
OFF_BASE = "https://world.openfoodfacts.org/api/v2"
USER_AGENT = "CoreSyncAI/0.1"
TIMEOUT_S = 10.0

GENERIC_TYPES = ("Foundation", "SR Legacy", "Survey (FNDDS)")
BRANDED_TYPES = ("Branded",)
SEARCH_KINDS = {
    "all": GENERIC_TYPES + BRANDED_TYPES,
    "generic": GENERIC_TYPES,
    "branded": BRANDED_TYPES,
}

# USDA nutrient id -> Food column. Energy: 1008 is kcal; Foundation foods
# often only have the Atwater values 2047/2048 instead.
_USDA_NUTRIENTS = {
    1003: "protein_100g",
    1005: "carbs_100g",
    1004: "fat_100g",
    1079: "fiber_100g",
    2000: "sugar_100g",
    1093: "sodium_mg_100g",
}
_USDA_ENERGY_IDS = (1008, 2047, 2048)
_KJ_PER_KCAL = 4.184
_SKIP_PORTIONS = {"quantity not specified", ""}


class FoodSearchError(Exception):
    """A lookup failed. The message is safe to show the user."""


@dataclass(frozen=True)
class FoodResult:
    """A food from an online database, values per 100 g."""

    source: str  # "usda" or "off"
    external_id: str
    name: str
    kcal_100g: float
    protein_100g: float = 0
    carbs_100g: float = 0
    fat_100g: float = 0
    fiber_100g: float | None = None
    sugar_100g: float | None = None
    sodium_mg_100g: float | None = None
    brand: str | None = None
    barcode: str | None = None
    servings: list[dict[str, Any]] = field(default_factory=list)
    is_branded: bool = False
    data_type: str = ""  # USDA data type, e.g. "Foundation" (used for ranking)

    @property
    def display_name(self) -> str:
        return f"{self.name} ({self.brand})" if self.brand else self.name


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
_default_client: httpx.Client | None = None


def _client(client: httpx.Client | None) -> httpx.Client:
    global _default_client
    if client is not None:
        return client
    if _default_client is None:
        _default_client = httpx.Client(timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT})
    return _default_client


def _request(client: httpx.Client, method: str, url: str, service: str,
             **kwargs) -> httpx.Response:
    """Send a request; turn network/HTTP problems into a FoodSearchError."""
    try:
        response = client.request(method, url, **kwargs)
    except httpx.TimeoutException as e:
        raise FoodSearchError(f"{service} took too long to answer. Try again.") from e
    except httpx.RequestError as e:
        raise FoodSearchError(f"Couldn't reach {service}. Check your internet connection.") from e

    if response.status_code == 429:
        hint = (" The shared DEMO_KEY allows only a few searches per hour; a free personal "
                "key from api.data.gov raises the limit." if service == "USDA" else "")
        raise FoodSearchError(f"{service} search limit reached. Try again later.{hint}")
    if service == "USDA" and response.status_code == 403:
        raise FoodSearchError("The USDA API key was rejected. Check USDA_API_KEY.")
    return response


def _json(response: httpx.Response, service: str) -> dict:
    if response.status_code >= 400:
        raise FoodSearchError(f"{service} returned an error ({response.status_code}). Try again.")
    try:
        data = response.json()
    except ValueError as e:
        raise FoodSearchError(f"{service} sent an unreadable answer. Try again.") from e
    if not isinstance(data, dict):
        raise FoodSearchError(f"{service} sent an unexpected answer. Try again.")
    return data


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _tidy(text: str | None, *, words: bool = False) -> str | None:
    """Trim, and soften ALL-CAPS names ("GREEK YOGURT" -> "Greek yogurt")."""
    text = " ".join((text or "").split())
    if not text:
        return None
    if text.isupper():
        text = string.capwords(text.lower()) if words else text.capitalize()
    return text


# ---------------------------------------------------------------------------
# In-memory cache for repeated searches (keeps us under the API limits)
# ---------------------------------------------------------------------------
class _TTLCache:
    def __init__(self, ttl_s: float = 3600, max_items: int = 200):
        self.ttl_s, self.max_items = ttl_s, max_items
        self._items: dict[Any, tuple[float, Any]] = {}

    def get(self, key):
        hit = self._items.get(key)
        if hit is None or hit[0] < time.monotonic():
            self._items.pop(key, None)
            return None
        return hit[1]

    def set(self, key, value) -> None:
        if len(self._items) >= self.max_items:
            self._items.pop(next(iter(self._items)))  # drop the oldest
        self._items[key] = (time.monotonic() + self.ttl_s, value)

    def clear(self) -> None:
        self._items.clear()


_search_cache = _TTLCache()


def clear_search_cache() -> None:
    _search_cache.clear()


# ---------------------------------------------------------------------------
# USDA FoodData Central
# ---------------------------------------------------------------------------
def _usda_nutrients(items: list[dict]) -> dict[str, float | None]:
    """Parse foodNutrients from either the search or the details endpoint."""
    values: dict[int, float] = {}
    for n in items or []:
        nid = n.get("nutrientId") or (n.get("nutrient") or {}).get("id")
        unit = (n.get("unitName") or (n.get("nutrient") or {}).get("unitName") or "").lower()
        value = _number(n.get("value", n.get("amount")))
        if nid is None or value is None:
            continue
        if nid in _USDA_ENERGY_IDS and unit == "kj":
            value /= _KJ_PER_KCAL
        values.setdefault(int(nid), value)

    out: dict[str, float | None] = {col: values.get(nid) for nid, col in _USDA_NUTRIENTS.items()}
    out["kcal_100g"] = next((values[i] for i in _USDA_ENERGY_IDS if i in values), None)
    return out


def _branded_serving(item: dict) -> list[dict[str, Any]]:
    """Serving from a branded food label, e.g. "1 cup (227 g)".

    Drinks are listed per ml; we treat 1 ml as 1 g, which is close enough
    for most drinks.
    """
    size = _number(item.get("servingSize"))
    unit = (item.get("servingSizeUnit") or "").lower()
    if not size or unit not in ("g", "grm", "ml", "mlt"):
        return []
    unit = "g" if unit in ("g", "grm") else "ml"
    household = _tidy(item.get("householdServingFullText"))
    amount = f"{size:g} {unit}"
    label = f"{household} ({amount})" if household else f"1 serving ({amount})"
    return [{"label": label, "grams": size}]


def _portion_label(p: dict) -> str | None:
    description = (p.get("portionDescription") or p.get("disseminationText") or "").strip()
    if description.lower() not in _SKIP_PORTIONS:
        return description
    amount = _number(p.get("amount")) or 1
    unit = ((p.get("measureUnit") or {}).get("name") or "").strip()
    unit = "" if unit.lower() == "undetermined" else unit
    modifier = (p.get("modifier") or "").strip()
    # SR Legacy often puts the whole label in modifier, e.g. "cup, chopped".
    label = " ".join(x for x in (f"{amount:g}", unit, modifier) if x)
    return label if (unit or modifier) else None


def _generic_servings(portions: list[dict]) -> list[dict[str, Any]]:
    servings, seen = [], set()
    for p in sorted(portions or [], key=lambda p: p.get("rank") or p.get("sequenceNumber") or 0):
        grams = _number(p.get("gramWeight"))
        label = _portion_label(p)
        if not grams or not label or label in seen:
            continue
        seen.add(label)
        servings.append({"label": f"{label} ({grams:g} g)", "grams": grams})
    return servings


def _usda_result(item: dict) -> FoodResult | None:
    """A USDA search hit or details record -> FoodResult (None if it has no calories)."""
    nutrients = _usda_nutrients(item.get("foodNutrients"))
    if nutrients["kcal_100g"] is None or item.get("fdcId") is None:
        return None
    branded = item.get("dataType") in BRANDED_TYPES
    servings = (_branded_serving(item) if branded
                else _generic_servings(item.get("foodPortions") or item.get("foodMeasures")))
    brand = _tidy(item.get("brandName") or item.get("brandOwner"), words=True) if branded else None
    return FoodResult(
        source="usda",
        external_id=str(item["fdcId"]),
        name=_tidy(item.get("description")) or "Unnamed food",
        brand=brand,
        barcode=_safe_barcode(item.get("gtinUpc")) if branded else None,
        servings=servings,
        is_branded=branded,
        data_type=item.get("dataType") or "",
        **{k: (0 if v is None and k in ("protein_100g", "carbs_100g", "fat_100g") else v)
           for k, v in nutrients.items()},
    )


# --- ranking ----------------------------------------------------------------
# USDA's own order often puts processed foods first ("Lunchmeat, chicken
# breast" above plain chicken breast). USDA names lead with the main food
# ("Rice, white, cooked"), so we favor names whose first part matches the
# search, and simpler names over long ones.
_NEUTRAL_WORDS = {"raw", "fresh", "plain", "whole", "and", "or", "with", "of", "the",
                  "a", "ns", "nfs", "as", "to", "in"}
_TYPE_BONUS = {"Foundation": 1.0, "SR Legacy": 1.0}


def _stem(word: str) -> str:
    """Very light plural handling: "eggs" -> "egg", "oats" -> "oat" (not "glass")."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9%]+", text.lower())]


def relevance(query: str, name: str, data_type: str = "") -> float:
    """Higher = better match. Used to re-order USDA results."""
    wanted = set(_words(query))
    if not wanted:
        return 0.0
    head = set(_words(name.split(",")[0]))  # the main food, before the first comma
    words = _words(name)
    score = 0.0
    if head and head <= wanted:
        score += 10  # "Rice, white" for "white rice"; "Milk, whole" for "milk"
    elif head & wanted:
        score += 3   # "Chicken breast tenders" for "chicken breast"
    if words[:len(wanted)] and set(words[:len(wanted)]) == wanted:
        score += 4   # starts with exactly the searched words
    extras = {w for w in words if w not in wanted and w not in _NEUTRAL_WORDS}
    score -= min(len(extras), 12)  # simpler names are usually the plain food
    return score + _TYPE_BONUS.get(data_type, 0.0)


def rank_results(query: str, results: list[FoodResult]) -> list[FoodResult]:
    """Generic foods first, then best match first; ties keep USDA's order."""
    return sorted(results, key=lambda r: (r.is_branded,
                                          -relevance(query, r.name, r.data_type)))


def search_usda(query: str, kind: str = "all", page_size: int = 50, *,
                client: httpx.Client | None = None,
                api_key: str | None = None) -> list[FoodResult]:
    """Search USDA foods, best matches first (generic foods before branded ones)."""
    if kind not in SEARCH_KINDS:
        raise ValueError(f"Invalid search kind: {kind!r}")
    query = " ".join(query.split())
    if not query:
        return []
    key = (query.lower(), kind, page_size)
    if (cached := _search_cache.get(key)) is not None:
        return cached

    response = _request(
        _client(client), "POST", f"{USDA_BASE}/foods/search", "USDA",
        params={"api_key": api_key or get_settings().usda_api_key},
        json={"query": query, "dataType": list(SEARCH_KINDS[kind]), "pageSize": page_size,
              "requireAllWords": True},
    )
    foods = _json(response, "USDA").get("foods") or []
    results = rank_results(query, [r for item in foods if (r := _usda_result(item)) is not None])
    _search_cache.set(key, results)
    return results


def usda_details(fdc_id: str | int, *, client: httpx.Client | None = None,
                 api_key: str | None = None) -> FoodResult | None:
    """Full record for one USDA food, including serving sizes (e.g. "1 cup")."""
    response = _request(
        _client(client), "GET", f"{USDA_BASE}/food/{fdc_id}", "USDA",
        params={"api_key": api_key or get_settings().usda_api_key},
    )
    if response.status_code == 404:
        return None
    return _usda_result(_json(response, "USDA"))


# ---------------------------------------------------------------------------
# Open Food Facts (packaged foods by barcode)
# ---------------------------------------------------------------------------
_OFF_FIELDS = "code,product_name,product_name_en,brands,nutriments,serving_size,serving_quantity"


def normalize_barcode(code: str) -> str:
    """Digits only; 12-digit UPC-A becomes 13-digit EAN (leading 0), like the scanner gives."""
    digits = re.sub(r"[\s-]", "", code or "")
    if not re.fullmatch(r"\d{8,14}", digits):
        raise FoodSearchError("A barcode is 8 to 14 digits.")
    return "0" + digits if len(digits) == 12 else digits


def _safe_barcode(code: str | None) -> str | None:
    try:
        return normalize_barcode(code) if code else None
    except FoodSearchError:
        return None


def _off_result(product: dict, code: str) -> FoodResult:
    n = product.get("nutriments") or {}
    kcal = _number(n.get("energy-kcal_100g"))
    if kcal is None and (kj := _number(n.get("energy_100g"))) is not None:
        kcal = kj / _KJ_PER_KCAL  # energy_100g is in kJ
    name = _tidy(product.get("product_name") or product.get("product_name_en"))
    if kcal is None:
        label = f"“{name}”" if name else "This product"
        raise FoodSearchError(f"{label} is on Open Food Facts but has no calorie info yet. "
                              "Add it as a custom food instead.")
    sodium_g = _number(n.get("sodium_100g"))
    brand = _tidy((product.get("brands") or "").split(",")[0], words=True)

    servings = []
    grams = _number(product.get("serving_quantity"))
    if grams:
        size = _tidy(product.get("serving_size"))
        servings = [{"label": size or f"1 serving ({grams:g} g)", "grams": grams}]

    return FoodResult(
        source="off", external_id=code, barcode=code,
        name=name or "Unnamed product", brand=brand, is_branded=True, servings=servings,
        kcal_100g=kcal,
        protein_100g=_number(n.get("proteins_100g")) or 0,
        carbs_100g=_number(n.get("carbohydrates_100g")) or 0,
        fat_100g=_number(n.get("fat_100g")) or 0,
        fiber_100g=_number(n.get("fiber_100g")),
        sugar_100g=_number(n.get("sugars_100g")),
        sodium_mg_100g=None if sodium_g is None else sodium_g * 1000,
    )


def lookup_barcode(code: str, *, client: httpx.Client | None = None) -> FoodResult | None:
    """Look up a packaged food on Open Food Facts. None if the barcode is unknown."""
    code = normalize_barcode(code)
    response = _request(_client(client), "GET", f"{OFF_BASE}/product/{code}.json",
                        "Open Food Facts", params={"fields": _OFF_FIELDS})
    if response.status_code == 404:
        return None
    data = _json(response, "Open Food Facts")
    if data.get("status") != 1 or not data.get("product"):
        return None
    return _off_result(data["product"], code)


# ---------------------------------------------------------------------------
# Local cache (the foods table)
# ---------------------------------------------------------------------------
def find_by_barcode(session: Session, code: str) -> Food | None:
    """A shared food already saved with this barcode, if any."""
    return session.scalar(
        select(Food).where(Food.barcode == normalize_barcode(code),
                           Food.created_by_user_id.is_(None)).limit(1)
    )


def get_or_cache(session: Session, result: FoodResult) -> Food:
    """Save a picked result to the foods table (or refresh it) and return it.

    Refreshing a cached food is safe: diary entries keep their own copy of
    the values they were logged with.
    """
    values = asdict(result)
    values.pop("is_branded")
    values.pop("data_type")
    food = session.scalar(
        select(Food).where(Food.source == result.source, Food.external_id == result.external_id)
    )
    if food is None:
        food = Food(**values)
        session.add(food)
    else:
        for k, v in values.items():
            setattr(food, k, v)
    session.flush()
    return food
