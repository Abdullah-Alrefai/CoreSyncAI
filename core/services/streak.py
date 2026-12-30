"""Logging streak: days in a row with anything logged.

A meal, workout, cardio session or weigh-in all count, so rest days don't
break a streak as long as something is logged.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select, union
from sqlalchemy.orm import Session

from core.models import BodyMetric, CardioEntry, FoodLog, WorkoutSession, WorkoutSet

_DAY = dt.timedelta(days=1)


@dataclass(frozen=True)
class Streak:
    current: int
    best: int
    logged_today: bool


def streak(days: Iterable[dt.date], today: dt.date) -> Streak:
    """Today only counts once something is logged, but doesn't break the streak before that."""
    logged = {d for d in days if d <= today}
    best = run = 0
    for d in sorted(logged):
        run = run + 1 if d - _DAY in logged else 1
        best = max(best, run)

    current = 0
    day = today if today in logged else today - _DAY
    while day in logged:
        current += 1
        day -= _DAY
    return Streak(current=current, best=best, logged_today=today in logged)


def logged_days(session: Session, user_id: int) -> set[dt.date]:
    """Dates with a diary entry, a workout with sets, cardio or a weigh-in."""
    return set(session.scalars(union(
        select(FoodLog.date).where(FoodLog.user_id == user_id),
        select(WorkoutSession.date).join(WorkoutSet, WorkoutSet.session_id == WorkoutSession.id)
        .where(WorkoutSession.user_id == user_id),
        select(CardioEntry.date).where(CardioEntry.user_id == user_id),
        select(BodyMetric.date).where(BodyMetric.user_id == user_id),
    )))


def get_streak(session: Session, user_id: int, today: dt.date) -> Streak:
    return streak(logged_days(session, user_id), today)
