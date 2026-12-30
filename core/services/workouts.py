"""Exercise library, workout logging and strength analytics.

Warm-up sets are saved but never count toward records, volume or weekly sets.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from core import constants as C
from core.models import (Exercise, TemplateExercise, WorkoutSession, WorkoutSet,
                         WorkoutTemplate, utcnow)

# Rep-based max estimates get unreliable for long sets, so those have none.
MAX_E1RM_REPS = 12
SECONDARY_SET_SHARE = 0.5

PR_WEIGHT = "weight"
PR_E1RM = "e1rm"
PR_REPS = "reps"

WORKOUT_FIELDS = ("name", "notes", "date", "duration_min")
SET_FIELDS = ("reps", "weight_lb", "rpe", "is_warmup")


# ---------------------------------------------------------------------------
# Pure calculations
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PersonalRecord:
    kind: str  # PR_WEIGHT, PR_E1RM or PR_REPS
    value: float
    previous: float


@dataclass(frozen=True)
class DayPerformance:
    """One day's working sets of a single exercise."""

    date: dt.date
    sets: int
    volume_lb: float
    top_weight_lb: float
    best_reps: int
    total_reps: int
    best_e1rm: float | None


@dataclass(frozen=True)
class Best:
    value: float
    date: dt.date


@dataclass(frozen=True)
class ExerciseBests:
    """All-time bests of one exercise. None where a record doesn't apply."""

    exercise: Exercise
    weight: Best | None
    e1rm: Best | None
    reps: Best


@dataclass(frozen=True)
class WeekTotals:
    monday: dt.date
    workouts: int
    sets: int
    volume_lb: float


def e1rm(weight_lb: float, reps: int) -> float | None:
    """Estimated one-rep max (Epley). None without weight or for long sets."""
    if weight_lb <= 0 or not 1 <= reps <= MAX_E1RM_REPS:
        return None
    return weight_lb if reps == 1 else weight_lb * (1 + reps / 30)


def set_e1rm(s: WorkoutSet) -> float | None:
    """A set's e1RM. None for bodyweight exercises, where only added weight is logged."""
    return None if s.exercise.equipment == "bodyweight" else e1rm(s.weight_lb, s.reps)


def working_sets(sets: Iterable[WorkoutSet]) -> list[WorkoutSet]:
    return [s for s in sets if not s.is_warmup]


def volume(sets: Iterable[WorkoutSet]) -> float:
    """Total weight lifted (reps x lb) over the working sets."""
    return sum(s.reps * s.weight_lb for s in working_sets(sets))


def _best_e1rm(sets: Iterable[WorkoutSet]) -> float | None:
    return max((v for s in sets if (v := set_e1rm(s)) is not None), default=None)


def new_records(new: WorkoutSet, previous: Iterable[WorkoutSet]) -> list[PersonalRecord]:
    """Records `new` sets against earlier sets of the same exercise.

    The first time an exercise is done sets no records: there is nothing to beat.
    """
    earlier = working_sets(previous)
    if new.is_warmup or not earlier:
        return []
    records = []
    if new.weight_lb > 0:
        best_weight = max(s.weight_lb for s in earlier)
        if new.weight_lb > best_weight:
            records.append(PersonalRecord(PR_WEIGHT, new.weight_lb, best_weight))
        estimate, best_estimate = set_e1rm(new), _best_e1rm(earlier)
        if estimate is not None and best_estimate is not None and estimate > best_estimate:
            records.append(PersonalRecord(PR_E1RM, estimate, best_estimate))
    else:
        best_reps = max(s.reps for s in earlier)
        if new.reps > best_reps:
            records.append(PersonalRecord(PR_REPS, new.reps, best_reps))
    return records


def muscle_sets(sets: Iterable[WorkoutSet]) -> dict[str, float]:
    """Working sets per muscle (every muscle present). Secondary muscles count half."""
    result = {m: 0.0 for m in C.MUSCLES}
    for s in working_sets(sets):
        result[s.exercise.primary_muscle] += 1
        for m in set(s.exercise.secondary_muscles) - {s.exercise.primary_muscle}:
            result[m] += SECONDARY_SET_SHARE
    return result


def week_start(date: dt.date) -> dt.date:
    """The Monday of the date's week."""
    return date - dt.timedelta(days=date.weekday())


def group_by_exercise(sets: Iterable[WorkoutSet]) -> list[tuple[Exercise, list[WorkoutSet]]]:
    """A workout's sets grouped by exercise, in the order they were done."""
    groups: dict[int, list[WorkoutSet]] = {}
    for s in sorted(sets, key=lambda s: (s.exercise_order, s.set_index)):
        groups.setdefault(s.exercise_id, []).append(s)
    return [(group[0].exercise, group) for group in groups.values()]


def target_text(item: TemplateExercise) -> str | None:
    """A template exercise's targets, e.g. "3 sets × 8-12 reps". None if it has none."""
    parts = []
    if item.target_sets:
        parts.append(f"{item.target_sets} set{'' if item.target_sets == 1 else 's'}")
    if item.target_reps:
        parts.append(f"{item.target_reps} reps")
    return " × ".join(parts) or None


# ---------------------------------------------------------------------------
# Database operations (the caller commits, e.g. via core.db.session_scope)
# ---------------------------------------------------------------------------
def _visible_to(user_id: int):
    return or_(Exercise.created_by_user_id.is_(None), Exercise.created_by_user_id == user_id)


# --- exercises --------------------------------------------------------------
def get_exercise(session: Session, user_id: int, exercise_id: int) -> Exercise | None:
    """A built-in exercise or one of the user's own; None otherwise."""
    return session.scalar(
        select(Exercise).where(Exercise.id == exercise_id, _visible_to(user_id))
    )


def search_exercises(session: Session, user_id: int, query: str = "", *,
                     muscle: str | None = None, equipment: str | None = None) -> list[Exercise]:
    """Exercises whose name has every word of the query, by name.

    `muscle` matches the primary muscle only.
    """
    stmt = select(Exercise).where(
        _visible_to(user_id),
        *[func.lower(Exercise.name).contains(w, autoescape=True) for w in query.lower().split()],
    )
    if muscle is not None:
        stmt = stmt.where(Exercise.primary_muscle == muscle)
    if equipment is not None:
        stmt = stmt.where(Exercise.equipment == equipment)
    return list(session.scalars(stmt.order_by(func.lower(Exercise.name))))


def recent_exercises(session: Session, user_id: int, limit: int = 10) -> list[Exercise]:
    """Exercises the user logged most recently, newest first, without repeats."""
    return list(session.scalars(
        select(Exercise).join(WorkoutSet, WorkoutSet.exercise_id == Exercise.id)
        .join(WorkoutSession, WorkoutSet.session_id == WorkoutSession.id)
        .where(WorkoutSession.user_id == user_id)
        .group_by(Exercise.id)
        .order_by(func.max(WorkoutSession.date).desc(), func.max(WorkoutSet.id).desc())
        .limit(limit)
    ))


def create_custom_exercise(session: Session, user_id: int, name: str, primary_muscle: str,
                           equipment: str,
                           secondary_muscles: list[str] | None = None) -> Exercise:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("Give the exercise a name")
    taken = session.scalar(
        select(Exercise.id)
        .where(_visible_to(user_id), func.lower(Exercise.name) == name.lower()).limit(1)
    )
    if taken is not None:
        raise ValueError(f'There is already an exercise called "{name}"')
    exercise = Exercise(name=name, primary_muscle=primary_muscle, equipment=equipment,
                        secondary_muscles=[m for m in secondary_muscles or []
                                           if m != primary_muscle],
                        created_by_user_id=user_id)
    session.add(exercise)
    session.flush()
    return exercise


def delete_custom_exercise(session: Session, user_id: int, exercise_id: int) -> bool:
    """Delete one of the user's own exercises. Returns False if not found."""
    exercise = get_exercise(session, user_id, exercise_id)
    if exercise is None or not exercise.is_custom:
        return False
    used = session.scalar(
        select(WorkoutSet.id).where(WorkoutSet.exercise_id == exercise_id).limit(1)
    )
    if used is not None:
        raise ValueError("This exercise has logged sets, so it can't be deleted")
    session.delete(exercise)
    session.flush()
    return True


# --- workouts ---------------------------------------------------------------
def _workouts(user_id: int):
    """The user's workouts, with sets and exercises loaded."""
    return (select(WorkoutSession).where(WorkoutSession.user_id == user_id)
            .options(selectinload(WorkoutSession.sets).selectinload(WorkoutSet.exercise)))


def get_workout(session: Session, user_id: int, workout_id: int) -> WorkoutSession | None:
    return session.scalar(_workouts(user_id).where(WorkoutSession.id == workout_id))


def _require_workout(session: Session, user_id: int, workout_id: int) -> WorkoutSession:
    workout = get_workout(session, user_id, workout_id)
    if workout is None:
        raise ValueError(f"Workout {workout_id} not found")
    return workout


def active_workout(session: Session, user_id: int) -> WorkoutSession | None:
    """The workout still being logged, if any."""
    return session.scalar(
        _workouts(user_id).where(WorkoutSession.ended_at.is_(None))
        .order_by(WorkoutSession.id.desc()).limit(1)
    )


def start_workout(session: Session, user_id: int, date: dt.date, name: str | None = None, *,
                  template_id: int | None = None, timed: bool = True) -> WorkoutSession:
    """Start logging a workout, blank or from a template.

    Use timed=False for a past workout, so its duration isn't measured.
    """
    if active_workout(session, user_id) is not None:
        raise ValueError("Finish or discard your current workout first")
    name = (name or "").strip()
    if template_id is not None:
        name = name or _require_template(session, user_id, template_id).name
    workout = WorkoutSession(user_id=user_id, date=date, name=name or "Workout",
                             template_id=template_id, started_at=utcnow() if timed else None)
    session.add(workout)
    session.flush()
    return workout


def _minutes_between(start: dt.datetime, end: dt.datetime) -> int:
    # SQLite returns datetimes without a timezone; they are always UTC.
    if start.tzinfo is None:
        start = start.replace(tzinfo=dt.timezone.utc)
    return max(round((end - start).total_seconds() / 60), 0)


def elapsed_minutes(workout: WorkoutSession) -> int | None:
    """Saved duration, or minutes so far for a timed workout still in progress."""
    if workout.duration_min is not None:
        return workout.duration_min
    if workout.started_at is None or workout.ended_at is not None:
        return None
    return _minutes_between(workout.started_at, utcnow())


def finish_workout(session: Session, user_id: int, workout_id: int) -> WorkoutSession:
    """Mark a workout as done and, if it was timed, save its duration."""
    workout = _require_workout(session, user_id, workout_id)
    if not workout.sets:
        raise ValueError("Log at least one set before finishing")
    if workout.ended_at is None:
        workout.ended_at = utcnow()
        if workout.started_at is not None and workout.duration_min is None:
            workout.duration_min = _minutes_between(workout.started_at, workout.ended_at)
        session.flush()
    return workout


def update_workout(session: Session, user_id: int, workout_id: int, **values) -> WorkoutSession:
    unknown = set(values) - set(WORKOUT_FIELDS)
    if unknown:
        raise ValueError(f"Unknown workout fields: {', '.join(sorted(unknown))}")
    workout = _require_workout(session, user_id, workout_id)
    if "name" in values:
        values["name"] = (values["name"] or "").strip() or "Workout"
    if "notes" in values:
        values["notes"] = (values["notes"] or "").strip() or None
    if (values.get("duration_min") or 0) < 0:
        raise ValueError("Duration cannot be negative")
    for k, v in values.items():
        setattr(workout, k, v)
    session.flush()
    return workout


def delete_workout(session: Session, user_id: int, workout_id: int) -> bool:
    """Delete a workout and its sets. Returns False if not found."""
    workout = get_workout(session, user_id, workout_id)
    if workout is None:
        return False
    session.delete(workout)
    session.flush()
    return True


def list_workouts(session: Session, user_id: int, start: dt.date | None = None,
                  end: dt.date | None = None, limit: int | None = None) -> list[WorkoutSession]:
    """Finished workouts, newest first. `start` and `end` are inclusive."""
    stmt = _workouts(user_id).where(WorkoutSession.ended_at.is_not(None))
    if start is not None:
        stmt = stmt.where(WorkoutSession.date >= start)
    if end is not None:
        stmt = stmt.where(WorkoutSession.date <= end)
    return list(session.scalars(
        stmt.order_by(WorkoutSession.date.desc(), WorkoutSession.id.desc()).limit(limit)
    ))


# --- sets -------------------------------------------------------------------
def get_set(session: Session, user_id: int, set_id: int) -> WorkoutSet | None:
    return session.scalar(
        select(WorkoutSet).join(WorkoutSet.session)
        .where(WorkoutSet.id == set_id, WorkoutSession.user_id == user_id)
    )


def add_set(session: Session, user_id: int, workout_id: int, exercise_id: int, reps: int,
            weight_lb: float = 0, rpe: float | None = None,
            is_warmup: bool = False) -> WorkoutSet:
    """Log a set. A new exercise goes after the ones already in the workout."""
    if reps < 1:
        raise ValueError("Reps must be at least 1")
    workout = _require_workout(session, user_id, workout_id)
    exercise = get_exercise(session, user_id, exercise_id)
    if exercise is None:
        raise ValueError(f"Exercise {exercise_id} not found")
    same = [s for s in workout.sets if s.exercise_id == exercise_id]
    if same:
        order = same[0].exercise_order
    else:
        order = max((s.exercise_order for s in workout.sets), default=-1) + 1
    new = WorkoutSet(exercise=exercise, exercise_id=exercise_id, exercise_order=order,
                     set_index=max((s.set_index for s in same), default=-1) + 1,
                     reps=reps, weight_lb=weight_lb, rpe=rpe, is_warmup=is_warmup,
                     completed_at=utcnow())
    workout.sets.append(new)
    session.flush()
    return new


def update_set(session: Session, user_id: int, set_id: int, **values) -> WorkoutSet | None:
    """Change a set's numbers. Returns None if not found."""
    unknown = set(values) - set(SET_FIELDS)
    if unknown:
        raise ValueError(f"Unknown set fields: {', '.join(sorted(unknown))}")
    if "reps" in values and values["reps"] < 1:
        raise ValueError("Reps must be at least 1")
    entry = get_set(session, user_id, set_id)
    if entry is None:
        return None
    for k, v in values.items():
        setattr(entry, k, v)
    session.flush()
    return entry


def delete_set(session: Session, user_id: int, set_id: int) -> bool:
    """Delete a set and renumber the exercise's remaining sets."""
    entry = get_set(session, user_id, set_id)
    if entry is None:
        return False
    workout = entry.session
    workout.sets.remove(entry)  # delete-orphan removes the row
    same = sorted((s for s in workout.sets if s.exercise_id == entry.exercise_id),
                  key=lambda s: s.set_index)
    for i, s in enumerate(same):
        s.set_index = i
    session.flush()
    return True


# --- templates --------------------------------------------------------------
def _templates(user_id: int):
    """The user's templates, with exercises loaded."""
    return (select(WorkoutTemplate).where(WorkoutTemplate.user_id == user_id)
            .options(selectinload(WorkoutTemplate.exercises)
                     .selectinload(TemplateExercise.exercise)))


def list_templates(session: Session, user_id: int) -> list[WorkoutTemplate]:
    return list(session.scalars(
        _templates(user_id).order_by(func.lower(WorkoutTemplate.name), WorkoutTemplate.id)))


def get_template(session: Session, user_id: int, template_id: int) -> WorkoutTemplate | None:
    return session.scalar(_templates(user_id).where(WorkoutTemplate.id == template_id))


def _require_template(session: Session, user_id: int, template_id: int) -> WorkoutTemplate:
    template = get_template(session, user_id, template_id)
    if template is None:
        raise ValueError(f"Template {template_id} not found")
    return template


def _clean_name(name: str | None) -> str:
    return " ".join((name or "").split())


def find_template(session: Session, user_id: int, name: str) -> WorkoutTemplate | None:
    """The user's template with this name, ignoring case."""
    return session.scalar(
        _templates(user_id)
        .where(func.lower(WorkoutTemplate.name) == _clean_name(name).lower()).limit(1)
    )


def _free_template_name(session: Session, user_id: int, name: str,
                        own_id: int | None = None) -> str:
    name = _clean_name(name)
    if not name:
        raise ValueError("Give the template a name")
    existing = find_template(session, user_id, name)
    if existing is not None and existing.id != own_id:
        raise ValueError(f'You already have a template called "{existing.name}"')
    return name


def create_template(session: Session, user_id: int, name: str) -> WorkoutTemplate:
    template = WorkoutTemplate(user_id=user_id, name=_free_template_name(session, user_id, name))
    session.add(template)
    session.flush()
    return template


def rename_template(session: Session, user_id: int, template_id: int,
                    name: str) -> WorkoutTemplate:
    template = _require_template(session, user_id, template_id)
    template.name = _free_template_name(session, user_id, name, own_id=template_id)
    session.flush()
    return template


def delete_template(session: Session, user_id: int, template_id: int) -> bool:
    """Delete a template. Workouts started from it are kept."""
    template = get_template(session, user_id, template_id)
    if template is None:
        return False
    session.delete(template)
    session.flush()
    return True


def get_template_exercise(session: Session, user_id: int,
                          item_id: int) -> TemplateExercise | None:
    return session.scalar(
        select(TemplateExercise).join(TemplateExercise.template)
        .where(TemplateExercise.id == item_id, WorkoutTemplate.user_id == user_id)
        .options(selectinload(TemplateExercise.exercise))
    )


def _set_targets(item: TemplateExercise, target_sets: int | None,
                 target_reps: str | None) -> None:
    if target_sets is not None and target_sets < 1:
        raise ValueError("Target sets must be at least 1")
    target_reps = (target_reps or "").strip() or None
    if target_reps and len(target_reps) > 20:
        raise ValueError("Target reps can be at most 20 characters")
    item.target_sets, item.target_reps = target_sets, target_reps


def add_template_exercise(session: Session, user_id: int, template_id: int, exercise_id: int,
                          target_sets: int | None = None,
                          target_reps: str | None = None) -> TemplateExercise:
    """Add an exercise at the end of a template. Each exercise can be in it once."""
    template = _require_template(session, user_id, template_id)
    exercise = get_exercise(session, user_id, exercise_id)
    if exercise is None:
        raise ValueError(f"Exercise {exercise_id} not found")
    if any(x.exercise_id == exercise_id for x in template.exercises):
        raise ValueError(f"{exercise.name} is already in this template")
    item = TemplateExercise(
        exercise=exercise, exercise_id=exercise_id,
        position=max((x.position for x in template.exercises), default=-1) + 1)
    _set_targets(item, target_sets, target_reps)
    template.exercises.append(item)
    session.flush()
    return item


def update_template_exercise(session: Session, user_id: int, item_id: int, *,
                             target_sets: int | None,
                             target_reps: str | None) -> TemplateExercise | None:
    """Set an exercise's targets (None clears them). Returns None if not found."""
    item = get_template_exercise(session, user_id, item_id)
    if item is None:
        return None
    _set_targets(item, target_sets, target_reps)
    session.flush()
    return item


def remove_template_exercise(session: Session, user_id: int, item_id: int) -> bool:
    item = get_template_exercise(session, user_id, item_id)
    if item is None:
        return False
    item.template.exercises.remove(item)  # delete-orphan removes the row
    session.flush()
    return True


def move_template_exercise(session: Session, user_id: int, item_id: int, step: int) -> bool:
    """Move an exercise up (-1) or down (+1). Returns False if it can't move."""
    item = get_template_exercise(session, user_id, item_id)
    if item is None:
        return False
    template = item.template
    items = sorted(template.exercises, key=lambda x: x.position)
    old = items.index(item)
    new = old + step
    if not 0 <= new < len(items):
        return False
    items.insert(new, items.pop(old))
    for position, x in enumerate(items):
        x.position = position
    session.flush()
    session.expire(template, ["exercises"])  # reload in the new order
    return True


def save_template_from_workout(session: Session, user_id: int, workout_id: int, name: str,
                               replace: bool = False) -> WorkoutTemplate:
    """Save a workout's exercises as a template, with its working sets as the targets.

    With replace=True, a template with the same name gets these exercises instead.
    """
    workout = _require_workout(session, user_id, workout_id)
    groups = group_by_exercise(working_sets(workout.sets))
    if not groups:
        raise ValueError("Log at least one working set first")
    template = find_template(session, user_id, name) if replace else None
    if template is None:
        template = create_template(session, user_id, name)
    template.exercises.clear()
    for position, (exercise, sets) in enumerate(groups):
        low, high = min(s.reps for s in sets), max(s.reps for s in sets)
        template.exercises.append(TemplateExercise(
            exercise=exercise, exercise_id=exercise.id, position=position,
            target_sets=len(sets), target_reps=str(low) if low == high else f"{low}-{high}"))
    session.flush()
    return template


# --- history and records ----------------------------------------------------
def _exercise_sets(user_id: int, exercise_id: int):
    return (select(WorkoutSet).join(WorkoutSet.session)
            .where(WorkoutSession.user_id == user_id, WorkoutSet.exercise_id == exercise_id)
            .options(selectinload(WorkoutSet.exercise), selectinload(WorkoutSet.session)))


def last_performance(session: Session, user_id: int, exercise_id: int,
                     workout: WorkoutSession) -> list[WorkoutSet]:
    """The exercise's sets from the last workout before `workout` that included it."""
    previous_id = session.scalar(
        select(WorkoutSession.id).join(WorkoutSession.sets)
        .where(WorkoutSession.user_id == user_id, WorkoutSet.exercise_id == exercise_id,
               or_(WorkoutSession.date < workout.date,
                   and_(WorkoutSession.date == workout.date, WorkoutSession.id < workout.id)))
        .order_by(WorkoutSession.date.desc(), WorkoutSession.id.desc()).limit(1)
    )
    if previous_id is None:
        return []
    return list(session.scalars(
        _exercise_sets(user_id, exercise_id).where(WorkoutSet.session_id == previous_id)
        .order_by(WorkoutSet.set_index)
    ))


def records_for_set(session: Session, user_id: int, set_id: int) -> list[PersonalRecord]:
    """Records a logged set achieved at the time, compared with everything before it."""
    entry = get_set(session, user_id, set_id)
    if entry is None:
        return []
    date = entry.session.date
    previous = session.scalars(_exercise_sets(user_id, entry.exercise_id).where(
        or_(WorkoutSession.date < date,
            and_(WorkoutSession.date == date, WorkoutSet.id < entry.id))
    ))
    return new_records(entry, previous)


def exercise_history(session: Session, user_id: int, exercise_id: int,
                     start: dt.date | None = None) -> list[DayPerformance]:
    """Daily bests and volume for one exercise, oldest first (for progress charts)."""
    stmt = _exercise_sets(user_id, exercise_id).where(WorkoutSet.is_warmup.is_(False))
    if start is not None:
        stmt = stmt.where(WorkoutSession.date >= start)
    by_day: dict[dt.date, list[WorkoutSet]] = {}
    for s in session.scalars(stmt.order_by(WorkoutSession.date, WorkoutSet.id)):
        by_day.setdefault(s.session.date, []).append(s)
    return [
        DayPerformance(date=date, sets=len(sets), volume_lb=volume(sets),
                       top_weight_lb=max(s.weight_lb for s in sets),
                       best_reps=max(s.reps for s in sets),
                       total_reps=sum(s.reps for s in sets), best_e1rm=_best_e1rm(sets))
        for date, sets in by_day.items()
    ]


def _user_working_sets(user_id: int):
    """The user's working sets, oldest first, with exercise and session loaded."""
    return (select(WorkoutSet).join(WorkoutSet.session)
            .where(WorkoutSession.user_id == user_id, WorkoutSet.is_warmup.is_(False))
            .options(selectinload(WorkoutSet.exercise), selectinload(WorkoutSet.session))
            .order_by(WorkoutSession.date, WorkoutSet.id))


def personal_bests(session: Session, user_id: int) -> list[ExerciseBests]:
    """All-time bests per exercise, most recently trained first.

    Each best has the date it was first reached.
    """
    by_exercise: dict[int, list[WorkoutSet]] = {}
    for s in session.scalars(_user_working_sets(user_id)):
        # Re-inserted each time, so the exercise trained last ends up last.
        by_exercise[s.exercise_id] = [*by_exercise.pop(s.exercise_id, []), s]

    def best(sets: list[WorkoutSet], value) -> Best | None:
        found = [(v, s.session.date) for s in sets if (v := value(s))]
        return Best(*max(found, key=lambda x: x[0])) if found else None  # first one on a tie

    return [
        ExerciseBests(exercise=sets[0].exercise, weight=best(sets, lambda s: s.weight_lb),
                      e1rm=best(sets, set_e1rm), reps=best(sets, lambda s: s.reps))
        for sets in reversed(by_exercise.values())
    ]


def weekly_totals(session: Session, user_id: int, start: dt.date | None,
                  end: dt.date) -> list[WeekTotals]:
    """Totals per Monday-Sunday week, oldest first, including weeks without workouts.

    Covers the weeks containing `start` to `end`. Without a start it begins at the
    first workout, but always covers at least four weeks.
    """
    last = week_start(end)
    stmt = _user_working_sets(user_id).where(
        WorkoutSession.date < last + dt.timedelta(weeks=1))
    if start is not None:
        stmt = stmt.where(WorkoutSession.date >= week_start(start))
    by_week: dict[dt.date, list[WorkoutSet]] = {}
    for s in session.scalars(stmt):
        by_week.setdefault(week_start(s.session.date), []).append(s)
    if start is not None:
        monday = week_start(start)
    else:
        monday = min([last - dt.timedelta(weeks=3), *by_week])
    weeks = []
    while monday <= last:
        sets = by_week.get(monday, [])
        weeks.append(WeekTotals(monday=monday, workouts=len({s.session_id for s in sets}),
                                sets=len(sets), volume_lb=volume(sets)))
        monday += dt.timedelta(weeks=1)
    return weeks


def weekly_muscle_sets(session: Session, user_id: int, date: dt.date) -> dict[str, float]:
    """Working sets per muscle for the Monday-Sunday week containing `date`."""
    monday = week_start(date)
    return muscle_sets(session.scalars(
        select(WorkoutSet).join(WorkoutSet.session)
        .where(WorkoutSession.user_id == user_id,
               WorkoutSession.date.between(monday, monday + dt.timedelta(days=6)))
        .options(selectinload(WorkoutSet.exercise))
    ))
