"""Food diary, custom foods, saved meals and nutrition analytics.

Food values are per 100 g and logged amounts are in grams. Each diary entry
keeps its own copy of the name and macros, so correcting a food later never
rewrites past days.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, fields
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from core import constants as C
from core.models import Food, FoodLog, SavedMeal, SavedMealItem

GRAMS_PER_OZ = 28.349523125
UNIT_G = "g"
UNIT_OZ = "oz"

# Food column (per 100 g) -> diary column (per entry)
_NUTRIENTS = {
    "kcal_100g": "kcal",
    "protein_100g": "protein_g",
    "carbs_100g": "carbs_g",
    "fat_100g": "fat_g",
    "fiber_100g": "fiber_g",
    "sugar_100g": "sugar_g",
    "sodium_mg_100g": "sodium_mg",
}
CUSTOM_FOOD_FIELDS = ("name", "brand", "servings", *_NUTRIENTS)


# ---------------------------------------------------------------------------
# Pure calculations
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Macros:
    """Nutrition for an amount of food. Optional nutrients are None when unknown."""

    kcal: float = 0
    protein_g: float = 0
    carbs_g: float = 0
    fat_g: float = 0
    fiber_g: float | None = None
    sugar_g: float | None = None
    sodium_mg: float | None = None

    def __add__(self, other: Macros) -> Macros:
        def add(a, b):
            return None if a is None and b is None else (a or 0) + (b or 0)
        return Macros(**{f.name: add(getattr(self, f.name), getattr(other, f.name))
                         for f in fields(self)})

    def scaled(self, factor: float) -> Macros:
        return Macros(**{f.name: None if (v := getattr(self, f.name)) is None else v * factor
                         for f in fields(self)})


def macros_for(food: Food, grams: float) -> Macros:
    factor = grams / 100
    return Macros(**{
        out: None if (v := getattr(food, col)) is None else v * factor
        for col, out in _NUTRIENTS.items()
    })


def entry_macros(entry: FoodLog) -> Macros:
    return Macros(**{out: getattr(entry, out) for out in _NUTRIENTS.values()})


def sum_macros(items) -> Macros:
    result = Macros()
    for m in items:
        result += m
    return result


def totals(entries) -> Macros:
    """Summed macros of diary entries."""
    return sum_macros(entry_macros(e) for e in entries)


def per_serving_to_per_100g(serving_g: float, *, kcal: float, protein_g: float = 0,
                            carbs_g: float = 0, fat_g: float = 0,
                            fiber_g: float | None = None, sugar_g: float | None = None,
                            sodium_mg: float | None = None) -> dict[str, float | None]:
    """Convert nutrition-label values (per serving) to Food columns (per 100 g)."""
    if serving_g <= 0:
        raise ValueError("Serving size must be more than 0 g")
    per_serving = Macros(kcal, protein_g, carbs_g, fat_g, fiber_g, sugar_g, sodium_mg)
    per_100 = per_serving.scaled(100 / serving_g)
    return {col: getattr(per_100, out) for col, out in _NUTRIENTS.items()}


def unit_options(food: Food) -> list[str]:
    """Units the amount can be entered in: the food's servings, then g and oz."""
    return [s["label"] for s in food.servings or []] + [UNIT_G, UNIT_OZ]


def grams_from(amount: float, unit: str, servings: list[dict[str, Any]] | None = None) -> float:
    """Amount in a unit ("g", "oz" or a serving label) -> grams."""
    if amount <= 0:
        raise ValueError("Amount must be more than 0")
    if unit == UNIT_G:
        return amount
    if unit == UNIT_OZ:
        return amount * GRAMS_PER_OZ
    for s in servings or []:
        if s["label"] == unit:
            return amount * s["grams"]
    raise ValueError(f"Unknown unit: {unit!r}")


def serving_label(amount: float, unit: str) -> str:
    """Readable amount for the diary, e.g. "150 g", "6 oz", "2 x 1 large egg".

    A single serving is just the serving's name ("1 large egg").
    """
    text = f"{amount:g}"
    if unit in (UNIT_G, UNIT_OZ):
        return f"{text} {unit}"
    return unit if amount == 1 else f"{text} x {unit}"


def parse_serving_label(label: str | None, units: list[str]) -> tuple[float, str] | None:
    """Reverse of serving_label: "2 x 1 large egg" -> (2, "1 large egg").

    Returns None if the label can't be read or its unit isn't in `units`.
    """
    if not label:
        return None
    if label in units and label not in (UNIT_G, UNIT_OZ):
        return 1.0, label
    if " x " in label:
        amount, unit = label.split(" x ", 1)
    else:
        amount, _, unit = label.partition(" ")
    try:
        number = float(amount)
    except ValueError:
        return None
    return (number, unit) if unit in units and number > 0 else None


def custom_serving_label(name: str, grams: float) -> str:
    """Serving label for a custom food: "1 bar" + 40 -> "1 bar (40 g)"."""
    name = " ".join((name or "").split()) or "1 serving"
    return name if name == f"{grams:g} g" else f"{name} ({grams:g} g)"


def split_serving_label(label: str) -> str:
    """Reverse of custom_serving_label: "1 bar (40 g)" -> "1 bar"."""
    return re.sub(r"\s*\([\d.]+ g\)$", "", label)


def clean_servings(servings: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Validate serving sizes: each needs a label and grams > 0."""
    cleaned = []
    for s in servings or []:
        label = str(s.get("label", "")).strip()
        grams = float(s.get("grams") or 0)
        if not label or grams <= 0:
            raise ValueError("Each serving needs a name and a weight above 0 g")
        cleaned.append({"label": label, "grams": grams})
    return cleaned


def food_display_name(food: Food) -> str:
    return f"{food.name} ({food.brand})" if food.brand else food.name


# ---------------------------------------------------------------------------
# Database operations (the caller commits, e.g. via core.db.session_scope)
# ---------------------------------------------------------------------------
def get_food(session: Session, user_id: int, food_id: int) -> Food | None:
    """A shared food or one of the user's custom foods; None otherwise."""
    food = session.get(Food, food_id)
    if food is None or food.created_by_user_id not in (None, user_id):
        return None
    return food


def _require_food(session: Session, user_id: int, food_id: int) -> Food:
    food = get_food(session, user_id, food_id)
    if food is None:
        raise ValueError(f"Food {food_id} not found")
    return food


def _set_macros(entry: FoodLog, macros: Macros) -> None:
    for name in _NUTRIENTS.values():
        setattr(entry, name, getattr(macros, name))


# --- diary ------------------------------------------------------------------
def log_food(session: Session, user_id: int, date: dt.date, meal: str, food_id: int,
             quantity_g: float, serving_label: str | None = None) -> FoodLog:
    if quantity_g <= 0:
        raise ValueError("Amount must be more than 0 g")
    food = _require_food(session, user_id, food_id)
    entry = FoodLog(user_id=user_id, date=date, meal=meal, food_id=food.id,
                    name=food_display_name(food), quantity_g=quantity_g,
                    serving_label=serving_label, is_estimate=food.source == "ai")
    _set_macros(entry, macros_for(food, quantity_g))
    session.add(entry)
    session.flush()
    return entry


def quick_add(session: Session, user_id: int, date: dt.date, meal: str, kcal: float, *,
              protein_g: float = 0, carbs_g: float = 0, fat_g: float = 0,
              name: str | None = None) -> FoodLog:
    """Log calories (and optional macros) without picking a food."""
    entry = FoodLog(user_id=user_id, date=date, meal=meal, food_id=None,
                    name=(name or "").strip() or "Quick add", quantity_g=0,
                    kcal=kcal, protein_g=protein_g, carbs_g=carbs_g, fat_g=fat_g)
    session.add(entry)
    session.flush()
    return entry


def is_quick_add(entry: FoodLog) -> bool:
    return entry.quantity_g == 0


def get_entry(session: Session, user_id: int, entry_id: int) -> FoodLog | None:
    return session.scalar(
        select(FoodLog).where(FoodLog.id == entry_id, FoodLog.user_id == user_id)
    )


def update_entry(session: Session, user_id: int, entry_id: int, *,
                 quantity_g: float | None = None, serving_label: str | None = None,
                 meal: str | None = None, date: dt.date | None = None) -> FoodLog | None:
    """Change an entry's amount, meal or date. Returns None if not found.

    A new amount scales the entry's saved macros, so it stays consistent with
    the values it was logged with even if the food has changed since.
    """
    entry = get_entry(session, user_id, entry_id)
    if entry is None:
        return None
    if quantity_g is not None:
        if is_quick_add(entry):
            raise ValueError("Quick-add entries have no amount; edit the calories instead")
        if quantity_g <= 0:
            raise ValueError("Amount must be more than 0 g")
        _set_macros(entry, entry_macros(entry).scaled(quantity_g / entry.quantity_g))
        entry.quantity_g = quantity_g
        entry.serving_label = serving_label
    if meal is not None:
        entry.meal = meal
    if date is not None:
        entry.date = date
    session.flush()
    return entry


def update_quick_add(session: Session, user_id: int, entry_id: int, *, kcal: float,
                     protein_g: float = 0, carbs_g: float = 0, fat_g: float = 0,
                     name: str | None = None) -> FoodLog | None:
    entry = get_entry(session, user_id, entry_id)
    if entry is None:
        return None
    if not is_quick_add(entry):
        raise ValueError("Only quick-add entries can have their calories edited directly")
    entry.kcal, entry.protein_g, entry.carbs_g, entry.fat_g = kcal, protein_g, carbs_g, fat_g
    if name is not None:
        entry.name = name.strip() or "Quick add"
    session.flush()
    return entry


def delete_entry(session: Session, user_id: int, entry_id: int) -> bool:
    entry = get_entry(session, user_id, entry_id)
    if entry is None:
        return False
    session.delete(entry)
    session.flush()
    return True


def list_day(session: Session, user_id: int, date: dt.date) -> dict[str, list[FoodLog]]:
    """The day's entries by meal, in meal order (every meal present, maybe empty)."""
    by_meal: dict[str, list[FoodLog]] = {meal: [] for meal in C.MEALS}
    entries = session.scalars(
        select(FoodLog).where(FoodLog.user_id == user_id, FoodLog.date == date)
        .order_by(FoodLog.id)
    )
    for e in entries:
        by_meal[e.meal].append(e)
    return by_meal


def day_totals(session: Session, user_id: int, date: dt.date) -> Macros:
    return totals(e for meal in list_day(session, user_id, date).values() for e in meal)


def copy_day(session: Session, user_id: int, from_date: dt.date, to_date: dt.date,
             meal: str | None = None) -> int:
    """Copy entries (the whole day, or one meal) to another day. Returns how many."""
    if meal is not None and meal not in C.MEALS:
        raise ValueError(f"Invalid meal: {meal!r}")
    days = list_day(session, user_id, from_date)
    sources = days[meal] if meal else [e for m in days.values() for e in m]
    copy_cols = ("meal", "food_id", "name", "quantity_g", "serving_label", "is_estimate",
                 *_NUTRIENTS.values())
    for e in sources:
        session.add(FoodLog(user_id=user_id, date=to_date,
                            **{c: getattr(e, c) for c in copy_cols}))
    session.flush()
    return len(sources)


def recent_foods(session: Session, user_id: int, limit: int = 15) -> list[Food]:
    """Foods the user logged most recently, newest first, without repeats."""
    last_used = func.max(FoodLog.id).label("last_used")
    rows = session.execute(
        select(FoodLog.food_id, last_used)
        .where(FoodLog.user_id == user_id, FoodLog.food_id.is_not(None))
        .group_by(FoodLog.food_id).order_by(last_used.desc()).limit(limit)
    ).all()
    ids = [r.food_id for r in rows]
    foods = {f.id: f for f in session.scalars(select(Food).where(Food.id.in_(ids)))}
    return [foods[i] for i in ids if i in foods]


# --- custom foods -----------------------------------------------------------
def create_custom_food(session: Session, user_id: int, name: str, *, kcal_100g: float,
                       protein_100g: float = 0, carbs_100g: float = 0, fat_100g: float = 0,
                       fiber_100g: float | None = None, sugar_100g: float | None = None,
                       sodium_mg_100g: float | None = None, brand: str | None = None,
                       servings: list[dict[str, Any]] | None = None) -> Food:
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the food a name")
    food = Food(name=name, brand=(brand or "").strip() or None, source="custom",
                created_by_user_id=user_id, kcal_100g=kcal_100g, protein_100g=protein_100g,
                carbs_100g=carbs_100g, fat_100g=fat_100g, fiber_100g=fiber_100g,
                sugar_100g=sugar_100g, sodium_mg_100g=sodium_mg_100g,
                servings=clean_servings(servings))
    session.add(food)
    session.flush()
    return food


def _own_custom_food(session: Session, user_id: int, food_id: int) -> Food | None:
    return session.scalar(
        select(Food).where(Food.id == food_id, Food.created_by_user_id == user_id)
    )


def update_custom_food(session: Session, user_id: int, food_id: int, **values) -> Food | None:
    """Edit a custom food. Past diary entries keep the values they were logged with."""
    unknown = set(values) - set(CUSTOM_FOOD_FIELDS)
    if unknown:
        raise ValueError(f"Unknown food fields: {', '.join(sorted(unknown))}")
    food = _own_custom_food(session, user_id, food_id)
    if food is None:
        return None
    if "name" in values:
        values["name"] = (values["name"] or "").strip()
        if not values["name"]:
            raise ValueError("Give the food a name")
    if "brand" in values:
        values["brand"] = (values["brand"] or "").strip() or None
    if "servings" in values:
        values["servings"] = clean_servings(values["servings"])
    for k, v in values.items():
        setattr(food, k, v)
    session.flush()
    return food


def delete_custom_food(session: Session, user_id: int, food_id: int) -> bool:
    """Delete a custom food. Diary entries stay; it is removed from saved meals."""
    food = _own_custom_food(session, user_id, food_id)
    if food is None:
        return False
    session.delete(food)
    session.flush()
    return True


def list_custom_foods(session: Session, user_id: int) -> list[Food]:
    return list(session.scalars(
        select(Food).where(Food.created_by_user_id == user_id).order_by(func.lower(Food.name))
    ))


def search_saved_foods(session: Session, user_id: int, query: str,
                       limit: int = 20) -> list[Food]:
    """Name search over the user's custom foods and foods already in the local cache."""
    words = query.strip().lower().split()
    if not words:
        return []
    # Shared database foods plus the user's own custom foods.
    stmt = select(Food).where(
        or_(Food.created_by_user_id.is_(None), Food.created_by_user_id == user_id),
        *[func.lower(Food.name).contains(w, autoescape=True) for w in words],
    )
    # Custom foods first, then shorter (more generic) names.
    stmt = stmt.order_by(Food.created_by_user_id.is_(None), func.length(Food.name))
    return list(session.scalars(stmt.limit(limit)))


# --- saved meals ------------------------------------------------------------
def _new_items(session: Session, user_id: int,
               items: list[tuple[int, float, str | None]]) -> list[SavedMealItem]:
    new = []
    for position, (food_id, quantity_g, label) in enumerate(items):
        if quantity_g <= 0:
            raise ValueError("Amount must be more than 0 g")
        food = _require_food(session, user_id, food_id)
        new.append(SavedMealItem(food_id=food.id, position=position,
                                 quantity_g=quantity_g, serving_label=label))
    return new


def create_saved_meal(session: Session, user_id: int, name: str,
                      items: list[tuple[int, float, str | None]] | None = None) -> SavedMeal:
    """items: (food_id, quantity_g, serving_label) in order. May start empty."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the meal a name")
    meal = SavedMeal(user_id=user_id, name=name)
    meal.items.extend(_new_items(session, user_id, items or []))
    session.add(meal)
    session.flush()
    return meal


def find_saved_meal(session: Session, user_id: int, name: str) -> SavedMeal | None:
    """The user's saved meal with this name (ignoring case and outer spaces)."""
    return session.scalar(
        select(SavedMeal).where(SavedMeal.user_id == user_id,
                                func.lower(SavedMeal.name) == (name or "").strip().lower())
        .limit(1)
    )


def replace_saved_meal_items(session: Session, user_id: int, saved_meal_id: int,
                             items: list[tuple[int, float, str | None]]) -> SavedMeal:
    meal = get_saved_meal(session, user_id, saved_meal_id)
    if meal is None:
        raise ValueError(f"Saved meal {saved_meal_id} not found")
    new = _new_items(session, user_id, items)  # validate before removing anything
    meal.items.clear()
    session.flush()
    meal.items.extend(new)
    session.flush()
    return meal


def save_meal_from_day(session: Session, user_id: int, date: dt.date, meal: str,
                       name: str, *, replace: bool = False) -> SavedMeal | None:
    """Save one meal of a day for reuse. Quick-add entries are skipped (they have no food).

    With replace=True, a saved meal with the same name gets these foods instead
    of a second meal being created. Returns None if there is nothing to save.
    """
    if meal not in C.MEALS:
        raise ValueError(f"Invalid meal: {meal!r}")
    items = [(e.food_id, e.quantity_g, e.serving_label)
             for e in list_day(session, user_id, date)[meal] if e.food_id is not None]
    if not items:
        return None
    existing = find_saved_meal(session, user_id, name) if replace else None
    if existing is not None:
        return replace_saved_meal_items(session, user_id, existing.id, items)
    return create_saved_meal(session, user_id, name, items)


def _own_item(session: Session, user_id: int, item_id: int) -> SavedMealItem | None:
    return session.scalar(
        select(SavedMealItem).join(SavedMeal)
        .where(SavedMealItem.id == item_id, SavedMeal.user_id == user_id)
    )


def add_saved_meal_item(session: Session, user_id: int, saved_meal_id: int, food_id: int,
                        quantity_g: float, serving_label: str | None = None) -> SavedMealItem:
    """Add a food to the end of a saved meal."""
    meal = get_saved_meal(session, user_id, saved_meal_id)
    if meal is None:
        raise ValueError(f"Saved meal {saved_meal_id} not found")
    [item] = _new_items(session, user_id, [(food_id, quantity_g, serving_label)])
    item.position = max((i.position for i in meal.items), default=-1) + 1
    meal.items.append(item)
    session.flush()
    return item


def update_saved_meal_item(session: Session, user_id: int, item_id: int, quantity_g: float,
                           serving_label: str | None = None) -> SavedMealItem | None:
    item = _own_item(session, user_id, item_id)
    if item is None:
        return None
    if quantity_g <= 0:
        raise ValueError("Amount must be more than 0 g")
    item.quantity_g, item.serving_label = quantity_g, serving_label
    session.flush()
    return item


def remove_saved_meal_item(session: Session, user_id: int, item_id: int) -> bool:
    item = _own_item(session, user_id, item_id)
    if item is None:
        return False
    item.saved_meal.items.remove(item)  # delete-orphan removes the row
    session.flush()
    return True


def get_saved_meal(session: Session, user_id: int, saved_meal_id: int) -> SavedMeal | None:
    return session.scalar(
        select(SavedMeal).where(SavedMeal.id == saved_meal_id, SavedMeal.user_id == user_id)
    )


def list_saved_meals(session: Session, user_id: int) -> list[SavedMeal]:
    return list(session.scalars(
        select(SavedMeal).where(SavedMeal.user_id == user_id)
        .order_by(func.lower(SavedMeal.name))
    ))


def saved_meal_totals(meal: SavedMeal) -> Macros:
    return sum_macros(macros_for(item.food, item.quantity_g) for item in meal.items)


@dataclass(frozen=True)
class SavedMealSummary:
    """A saved meal as plain data: (food name, amount, kcal) per item, plus totals."""

    id: int
    name: str
    items: list[tuple[str, str, float]]
    totals: Macros


def saved_meal_summaries(session: Session, user_id: int) -> list[SavedMealSummary]:
    summaries = []
    for meal in list_saved_meals(session, user_id):
        items = [(food_display_name(i.food), i.serving_label or f"{i.quantity_g:g} g",
                  macros_for(i.food, i.quantity_g).kcal) for i in meal.items]
        summaries.append(SavedMealSummary(meal.id, meal.name, items, saved_meal_totals(meal)))
    return summaries


def rename_saved_meal(session: Session, user_id: int, saved_meal_id: int,
                      name: str) -> SavedMeal | None:
    meal = get_saved_meal(session, user_id, saved_meal_id)
    if meal is None:
        return None
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the meal a name")
    meal.name = name
    session.flush()
    return meal


def delete_saved_meal(session: Session, user_id: int, saved_meal_id: int) -> bool:
    meal = get_saved_meal(session, user_id, saved_meal_id)
    if meal is None:
        return False
    session.delete(meal)
    session.flush()
    return True


def log_saved_meal(session: Session, user_id: int, saved_meal_id: int, date: dt.date,
                   meal: str) -> list[FoodLog]:
    """Log every food of a saved meal (with the foods' current values)."""
    saved = get_saved_meal(session, user_id, saved_meal_id)
    if saved is None:
        raise ValueError(f"Saved meal {saved_meal_id} not found")
    return [log_food(session, user_id, date, meal, item.food_id, item.quantity_g,
                     item.serving_label) for item in saved.items]


# --- analytics --------------------------------------------------------------
@dataclass(frozen=True)
class DayTotals:
    date: dt.date
    macros: Macros
    entries: int

    @property
    def logged(self) -> bool:
        return self.entries > 0


def daily_series(session: Session, user_id: int, start: dt.date,
                 end: dt.date) -> list[DayTotals]:
    """One row per day from start to end (inclusive): the day's summed totals.

    Days with nothing logged are included with entries=0 so charts show gaps.
    """
    if end < start:
        raise ValueError("End date is before start date")
    cols = list(_NUTRIENTS.values())
    rows = session.execute(
        select(FoodLog.date, func.count(FoodLog.id),
               *[func.sum(getattr(FoodLog, c)) for c in cols])
        .where(FoodLog.user_id == user_id, FoodLog.date.between(start, end))
        .group_by(FoodLog.date)
    ).all()
    by_date = {r[0]: (r[1], Macros(**dict(zip(cols, r[2:])))) for r in rows}
    series = []
    for i in range((end - start).days + 1):
        day = start + dt.timedelta(days=i)
        count, macros = by_date.get(day, (0, Macros()))
        series.append(DayTotals(day, macros, count))
    return series


def averages(series: list[DayTotals]) -> Macros | None:
    """Average per logged day (days with nothing logged are left out)."""
    logged = [d for d in series if d.logged]
    if not logged:
        return None
    return sum_macros(d.macros for d in logged).scaled(1 / len(logged))


def protein_hit_rate(series: list[DayTotals], target_g: float | None) -> float | None:
    """Share of logged days (0-1) that reached the protein target."""
    logged = [d for d in series if d.logged]
    if not logged or not target_g:
        return None
    return sum(d.macros.protein_g >= target_g for d in logged) / len(logged)
