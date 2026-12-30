"""Cardio log, with estimated calories when the user doesn't enter them.

Estimates use MET values: kcal = MET x body weight (kg) x hours. They are
rough, because they assume a typical moderate effort for each activity.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from core import constants as C
from core.models import BodyMetric, CardioEntry
from core.services.profile import KG_PER_LB
from core.services.workouts import week_start


# ---------------------------------------------------------------------------
# Pure calculations
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CardioTotals:
    sessions: int
    minutes: float
    miles: float
    kcal: float


def estimate_calories(activity: str, duration_min: float, weight_lb: float) -> float:
    if activity not in C.CARDIO_ACTIVITIES:
        raise ValueError(f"Invalid cardio activity: {activity!r}")
    met = C.CARDIO_ACTIVITIES[activity][1]
    return met * weight_lb * KG_PER_LB * duration_min / 60


def pace_min_per_mile(duration_min: float, distance_mi: float | None) -> float | None:
    return duration_min / distance_mi if distance_mi else None


def speed_mph(duration_min: float, distance_mi: float | None) -> float | None:
    return distance_mi / (duration_min / 60) if distance_mi and duration_min else None


def format_pace(minutes: float) -> str:
    """Pace as minutes and seconds, e.g. 8.5 -> "8:30 /mi"."""
    whole, seconds = divmod(round(minutes * 60), 60)
    return f"{whole}:{seconds:02d} /mi"


def cardio_totals(entries: Iterable[CardioEntry]) -> CardioTotals:
    entries = list(entries)
    return CardioTotals(
        sessions=len(entries),
        minutes=sum(e.duration_min for e in entries),
        miles=sum(e.distance_mi or 0 for e in entries),
        kcal=sum(e.calories_burned or 0 for e in entries),
    )


# ---------------------------------------------------------------------------
# Database operations (the caller commits, e.g. via core.db.session_scope)
# ---------------------------------------------------------------------------
def weight_on(session: Session, user_id: int, date: dt.date) -> float | None:
    """Body weight on a date: the last weigh-in up to then, or else the first one after."""
    weights = select(BodyMetric.weight_lb).where(BodyMetric.user_id == user_id)
    before = session.scalar(
        weights.where(BodyMetric.date <= date).order_by(BodyMetric.date.desc()).limit(1))
    if before is not None:
        return before
    return session.scalar(weights.order_by(BodyMetric.date).limit(1))


def _apply(session: Session, entry: CardioEntry, *, date: dt.date, activity: str,
           duration_min: float, distance_mi: float | None, avg_hr: int | None,
           calories_burned: float | None, notes: str | None) -> None:
    if duration_min <= 0:
        raise ValueError("Duration must be more than 0 minutes")
    entry.date, entry.activity, entry.duration_min = date, activity, duration_min
    entry.distance_mi = distance_mi or None
    entry.avg_hr = avg_hr or None
    entry.notes = (notes or "").strip() or None
    entry.calories_estimated = False
    if calories_burned is None:
        weight = weight_on(session, entry.user_id, date)
        if weight is not None:
            calories_burned = estimate_calories(activity, duration_min, weight)
            entry.calories_estimated = True
    entry.calories_burned = calories_burned


def log_cardio(session: Session, user_id: int, date: dt.date, activity: str,
               duration_min: float, *, distance_mi: float | None = None,
               avg_hr: int | None = None, calories_burned: float | None = None,
               notes: str | None = None) -> CardioEntry:
    """Log a cardio session.

    Without calories they are estimated from body weight, or left empty if the
    user has no weigh-ins.
    """
    entry = CardioEntry(user_id=user_id)
    _apply(session, entry, date=date, activity=activity, duration_min=duration_min,
           distance_mi=distance_mi, avg_hr=avg_hr, calories_burned=calories_burned, notes=notes)
    session.add(entry)
    session.flush()
    return entry


def get_cardio(session: Session, user_id: int, entry_id: int) -> CardioEntry | None:
    return session.scalar(
        select(CardioEntry).where(CardioEntry.id == entry_id, CardioEntry.user_id == user_id)
    )


def update_cardio(session: Session, user_id: int, entry_id: int, *, date: dt.date,
                  activity: str, duration_min: float, distance_mi: float | None = None,
                  avg_hr: int | None = None, calories_burned: float | None = None,
                  notes: str | None = None) -> CardioEntry | None:
    """Replace an entry's values; without calories they are estimated again.

    Returns None if not found.
    """
    entry = get_cardio(session, user_id, entry_id)
    if entry is None:
        return None
    _apply(session, entry, date=date, activity=activity, duration_min=duration_min,
           distance_mi=distance_mi, avg_hr=avg_hr, calories_burned=calories_burned, notes=notes)
    session.flush()
    return entry


def delete_cardio(session: Session, user_id: int, entry_id: int) -> bool:
    entry = get_cardio(session, user_id, entry_id)
    if entry is None:
        return False
    session.delete(entry)
    session.flush()
    return True


def list_cardio(session: Session, user_id: int, start: dt.date | None = None,
                end: dt.date | None = None, limit: int | None = None) -> list[CardioEntry]:
    """Cardio entries, newest first. `start` and `end` are inclusive."""
    stmt = select(CardioEntry).where(CardioEntry.user_id == user_id)
    if start is not None:
        stmt = stmt.where(CardioEntry.date >= start)
    if end is not None:
        stmt = stmt.where(CardioEntry.date <= end)
    return list(session.scalars(
        stmt.order_by(CardioEntry.date.desc(), CardioEntry.id.desc()).limit(limit)
    ))


def week_totals(session: Session, user_id: int, date: dt.date) -> CardioTotals:
    """Totals for the Monday-Sunday week containing `date`."""
    monday = week_start(date)
    return cardio_totals(
        list_cardio(session, user_id, monday, monday + dt.timedelta(days=6)))
