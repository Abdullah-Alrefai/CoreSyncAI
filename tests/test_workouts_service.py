import datetime as dt

import pytest
from sqlalchemy import func, select

from core.models import Exercise, User, WorkoutSet, WorkoutTemplate
from core.services import workouts as W

DAY = dt.date(2026, 6, 17)  # a Wednesday
LAST_WEEK = DAY - dt.timedelta(days=7)


def _add(session, obj):
    session.add(obj)
    session.flush()
    return obj


# Users are created directly: hashing passwords is slow and not needed here.
@pytest.fixture
def user(session):
    return _add(session, User(username="tester", password_hash="x"))


@pytest.fixture
def other_user(session):
    return _add(session, User(username="someone", password_hash="x"))


@pytest.fixture
def bench(session):
    return _add(session, Exercise(name="Barbell Bench Press", primary_muscle="chest",
                                  secondary_muscles=["triceps", "front_delts"],
                                  equipment="barbell"))


@pytest.fixture
def pullup(session):
    return _add(session, Exercise(name="Pull-Up", primary_muscle="lats",
                                  secondary_muscles=["biceps"], equipment="bodyweight"))


def log(session, user, date, exercise, *sets, **kwargs):
    """A finished workout with (reps, lb) sets of one exercise."""
    workout = W.start_workout(session, user.id, date, timed=False)
    added = [W.add_set(session, user.id, workout.id, exercise.id, r, w, **kwargs)
             for r, w in sets]
    W.finish_workout(session, user.id, workout.id)
    return workout, added


# --- pure calculations ------------------------------------------------------
def test_e1rm():
    assert W.e1rm(200, 1) == 200
    assert W.e1rm(150, 10) == pytest.approx(200)
    assert W.e1rm(0, 10) is None
    assert W.e1rm(100, 12) == pytest.approx(140)
    assert W.e1rm(100, 13) is None


def test_week_start_is_monday():
    assert W.week_start(DAY) == dt.date(2026, 6, 15)
    assert W.week_start(dt.date(2026, 6, 15)) == dt.date(2026, 6, 15)
    assert W.week_start(dt.date(2026, 6, 21)) == dt.date(2026, 6, 15)


# --- exercises --------------------------------------------------------------
def test_search_exercises(session, user, bench, pullup):
    assert W.search_exercises(session, user.id, "PRESS bench") == [bench]
    assert W.search_exercises(session, user.id, "%") == []
    assert W.search_exercises(session, user.id, muscle="lats") == [pullup]
    assert W.search_exercises(session, user.id, equipment="barbell") == [bench]
    assert W.search_exercises(session, user.id) == [bench, pullup]


def test_custom_exercise_is_private(session, user, other_user):
    ex = W.create_custom_exercise(session, user.id, "  My  Curl ", "biceps", "cable",
                                  ["biceps", "forearms"])
    assert ex.name == "My Curl" and ex.secondary_muscles == ["forearms"]
    assert W.search_exercises(session, other_user.id, "curl") == []
    assert W.get_exercise(session, other_user.id, ex.id) is None
    assert W.delete_custom_exercise(session, other_user.id, ex.id) is False
    assert W.delete_custom_exercise(session, user.id, ex.id) is True


def test_custom_exercise_validation(session, user, bench):
    with pytest.raises(ValueError, match="name"):
        W.create_custom_exercise(session, user.id, " ", "chest", "barbell")
    with pytest.raises(ValueError, match="already"):
        W.create_custom_exercise(session, user.id, "barbell bench press", "chest", "barbell")
    with pytest.raises(ValueError, match="muscle"):
        W.create_custom_exercise(session, user.id, "New", "nose", "barbell")


def test_delete_exercise_limits(session, user, bench):
    assert W.delete_custom_exercise(session, user.id, bench.id) is False  # built-in
    ex = W.create_custom_exercise(session, user.id, "My Curl", "biceps", "cable")
    log(session, user, DAY, ex, (10, 50))
    with pytest.raises(ValueError, match="logged sets"):
        W.delete_custom_exercise(session, user.id, ex.id)


def test_recent_exercises(session, user, other_user, bench, pullup):
    log(session, user, DAY, bench, (5, 135), (5, 135))
    log(session, user, LAST_WEEK, pullup, (8, 0))  # logged later, but an older workout
    assert W.recent_exercises(session, user.id) == [bench, pullup]
    assert W.recent_exercises(session, user.id, limit=1) == [bench]
    assert W.recent_exercises(session, other_user.id) == []


# --- workouts ---------------------------------------------------------------
def test_only_one_active_workout(session, user, other_user, bench):
    workout = W.start_workout(session, user.id, DAY)
    assert workout.name == "Workout"
    assert W.active_workout(session, user.id) is workout
    assert W.active_workout(session, other_user.id) is None
    with pytest.raises(ValueError, match="current workout"):
        W.start_workout(session, user.id, DAY)
    assert W.list_workouts(session, user.id) == []  # only finished ones

    W.add_set(session, user.id, workout.id, bench.id, 5, 135)
    W.finish_workout(session, user.id, workout.id)
    assert W.active_workout(session, user.id) is None
    assert W.list_workouts(session, user.id) == [workout]


def test_finish_measures_duration(session, user, bench):
    workout = W.start_workout(session, user.id, DAY)
    with pytest.raises(ValueError, match="at least one set"):
        W.finish_workout(session, user.id, workout.id)
    W.add_set(session, user.id, workout.id, bench.id, 5, 135)
    workout.started_at = W.utcnow() - dt.timedelta(minutes=45)
    session.flush()
    session.expire_all()  # reload, so the start time comes back without a timezone
    assert W.elapsed_minutes(workout) == 45
    assert W.finish_workout(session, user.id, workout.id).duration_min == 45
    assert W.elapsed_minutes(workout) == 45


def test_untimed_workout_has_no_duration(session, user, bench):
    workout, _ = log(session, user, LAST_WEEK, bench, (5, 135))
    assert workout.started_at is None and workout.duration_min is None
    assert W.elapsed_minutes(workout) is None


def test_start_from_template(session, user, other_user):
    template = _add(session, WorkoutTemplate(user_id=user.id, name="Push Day"))
    with pytest.raises(ValueError, match="not found"):
        W.start_workout(session, other_user.id, DAY, template_id=template.id)
    workout = W.start_workout(session, user.id, DAY, template_id=template.id)
    assert workout.name == "Push Day" and workout.template_id == template.id


def test_update_workout(session, user):
    workout = W.start_workout(session, user.id, DAY)
    W.update_workout(session, user.id, workout.id, name=" Legs ", notes=" ", duration_min=50)
    assert (workout.name, workout.notes, workout.duration_min) == ("Legs", None, 50)
    with pytest.raises(ValueError, match="Unknown"):
        W.update_workout(session, user.id, workout.id, template_id=2)
    with pytest.raises(ValueError, match="negative"):
        W.update_workout(session, user.id, workout.id, duration_min=-1)


def test_list_workouts_range(session, user, bench):
    old, _ = log(session, user, LAST_WEEK, bench, (5, 135))
    new, _ = log(session, user, DAY, bench, (5, 135))
    assert W.list_workouts(session, user.id) == [new, old]
    assert W.list_workouts(session, user.id, limit=1) == [new]
    assert W.list_workouts(session, user.id, end=LAST_WEEK) == [old]
    assert W.list_workouts(session, user.id, start=DAY) == [new]


def test_other_users_cannot_touch_a_workout(session, user, other_user, bench):
    workout, (s,) = log(session, user, DAY, bench, (5, 135))
    assert W.get_workout(session, other_user.id, workout.id) is None
    assert W.delete_workout(session, other_user.id, workout.id) is False
    assert W.update_set(session, other_user.id, s.id, reps=1) is None
    assert W.delete_set(session, other_user.id, s.id) is False
    assert W.records_for_set(session, other_user.id, s.id) == []
    with pytest.raises(ValueError, match="not found"):
        W.add_set(session, other_user.id, workout.id, bench.id, 5, 135)


def test_delete_workout_removes_sets(session, user, bench):
    workout, _ = log(session, user, DAY, bench, (5, 135), (5, 135))
    assert W.delete_workout(session, user.id, workout.id) is True
    assert session.scalar(select(func.count(WorkoutSet.id))) == 0


# --- sets -------------------------------------------------------------------
def test_sets_are_ordered_and_renumbered(session, user, bench, pullup):
    workout = W.start_workout(session, user.id, DAY)
    first = W.add_set(session, user.id, workout.id, bench.id, 5, 135)
    W.add_set(session, user.id, workout.id, pullup.id, 8)
    second = W.add_set(session, user.id, workout.id, bench.id, 6, 135)
    third = W.add_set(session, user.id, workout.id, bench.id, 7, 135)
    groups = W.group_by_exercise(workout.sets)
    assert [ex for ex, _ in groups] == [bench, pullup]
    assert groups[0][1] == [first, second, third]

    assert W.delete_set(session, user.id, first.id) is True
    session.expire_all()
    remaining = W.group_by_exercise(W.get_workout(session, user.id, workout.id).sets)[0][1]
    assert [(s.reps, s.set_index) for s in remaining] == [(6, 0), (7, 1)]


def test_set_validation(session, user, bench):
    workout = W.start_workout(session, user.id, DAY)
    with pytest.raises(ValueError, match="Reps"):
        W.add_set(session, user.id, workout.id, bench.id, 0, 135)
    with pytest.raises(ValueError, match="negative"):
        W.add_set(session, user.id, workout.id, bench.id, 5, -10)
    with pytest.raises(ValueError, match="RPE"):
        W.add_set(session, user.id, workout.id, bench.id, 5, 135, rpe=11)
    assert workout.sets == []


def test_update_set(session, user, bench):
    _, (s,) = log(session, user, DAY, bench, (5, 135))
    W.update_set(session, user.id, s.id, reps=6, weight_lb=140, rpe=8.5)
    assert (s.reps, s.weight_lb, s.rpe) == (6, 140, 8.5)
    with pytest.raises(ValueError, match="Reps"):
        W.update_set(session, user.id, s.id, reps=0)


# --- templates --------------------------------------------------------------
def names(template):
    return [x.exercise.name for x in template.exercises]


def test_template_names(session, user, other_user):
    push = W.create_template(session, user.id, "  Push  Day ")
    legs = W.create_template(session, user.id, "legs")
    assert push.name == "Push Day"
    assert W.list_templates(session, user.id) == [legs, push]
    assert W.find_template(session, user.id, "push day") is push
    with pytest.raises(ValueError, match="already"):
        W.create_template(session, user.id, "PUSH DAY")
    with pytest.raises(ValueError, match="already"):
        W.rename_template(session, user.id, legs.id, "push day")
    with pytest.raises(ValueError, match="name"):
        W.create_template(session, user.id, " ")
    assert W.rename_template(session, user.id, push.id, "PUSH day").name == "PUSH day"
    W.create_template(session, other_user.id, "Push Day")  # names are per user


def test_template_exercises(session, user, bench, pullup):
    t = W.create_template(session, user.id, "Upper")
    first = W.add_template_exercise(session, user.id, t.id, bench.id, 3, " 8-12 ")
    second = W.add_template_exercise(session, user.id, t.id, pullup.id)
    assert W.target_text(first) == "3 sets × 8-12 reps" and W.target_text(second) is None
    with pytest.raises(ValueError, match="already in"):
        W.add_template_exercise(session, user.id, t.id, bench.id)
    with pytest.raises(ValueError, match="at least 1"):
        W.update_template_exercise(session, user.id, first.id, target_sets=0, target_reps=None)
    W.update_template_exercise(session, user.id, first.id, target_sets=1, target_reps="")
    assert W.target_text(first) == "1 set"

    assert W.move_template_exercise(session, user.id, second.id, 1) is False  # already last
    assert W.move_template_exercise(session, user.id, second.id, -1) is True
    assert names(W.get_template(session, user.id, t.id)) == ["Pull-Up", "Barbell Bench Press"]
    assert W.remove_template_exercise(session, user.id, second.id) is True
    session.expire_all()
    assert names(W.get_template(session, user.id, t.id)) == ["Barbell Bench Press"]


def test_other_users_cannot_touch_a_template(session, user, other_user, bench):
    t = W.create_template(session, user.id, "Upper")
    item = W.add_template_exercise(session, user.id, t.id, bench.id)
    other = other_user.id
    assert W.get_template(session, other, t.id) is None
    assert W.list_templates(session, other) == []
    assert W.delete_template(session, other, t.id) is False
    assert W.remove_template_exercise(session, other, item.id) is False
    assert W.move_template_exercise(session, other, item.id, 1) is False
    assert W.update_template_exercise(session, other, item.id, target_sets=1,
                                      target_reps=None) is None
    with pytest.raises(ValueError, match="not found"):
        W.add_template_exercise(session, other, t.id, bench.id)


def test_deleting_a_template_keeps_its_workouts(session, user, bench):
    t = W.create_template(session, user.id, "Upper")
    W.add_template_exercise(session, user.id, t.id, bench.id)
    workout = W.start_workout(session, user.id, DAY, template_id=t.id)
    assert W.delete_template(session, user.id, t.id) is True
    session.expire_all()
    workout = W.get_workout(session, user.id, workout.id)
    assert workout.name == "Upper" and workout.template_id is None


def test_save_template_from_workout(session, user, bench, pullup):
    workout, _ = log(session, user, DAY, bench, (8, 135), (6, 135))
    W.add_set(session, user.id, workout.id, pullup.id, 10)
    W.add_set(session, user.id, workout.id, bench.id, 15, 45, is_warmup=True)
    t = W.save_template_from_workout(session, user.id, workout.id, "Upper")
    assert [W.target_text(x) for x in t.exercises] == ["2 sets × 6-8 reps", "1 set × 10 reps"]
    with pytest.raises(ValueError, match="already"):
        W.save_template_from_workout(session, user.id, workout.id, "upper")

    other, _ = log(session, user, DAY, pullup, (5, 0))
    replaced = W.save_template_from_workout(session, user.id, other.id, "upper", replace=True)
    assert replaced is t
    session.expire_all()
    assert names(W.get_template(session, user.id, t.id)) == ["Pull-Up"]


def test_save_template_needs_working_sets(session, user, bench):
    workout, _ = log(session, user, DAY, bench, (10, 45), is_warmup=True)
    with pytest.raises(ValueError, match="working set"):
        W.save_template_from_workout(session, user.id, workout.id, "Upper")


# --- history and records ----------------------------------------------------
def test_last_performance(session, user, other_user, bench):
    log(session, user, LAST_WEEK - dt.timedelta(days=7), bench, (5, 125))
    _, expected = log(session, user, LAST_WEEK, bench, (5, 135), (4, 135))
    log(session, other_user, DAY - dt.timedelta(days=1), bench, (5, 300))
    log(session, user, DAY + dt.timedelta(days=1), bench, (5, 145))  # after this workout
    workout = W.start_workout(session, user.id, DAY)
    W.add_set(session, user.id, workout.id, bench.id, 5, 140)
    assert W.last_performance(session, user.id, bench.id, workout) == expected


def test_last_performance_never_done(session, user, bench):
    workout = W.start_workout(session, user.id, DAY)
    assert W.last_performance(session, user.id, bench.id, workout) == []


def test_records(session, user, bench):
    _, first = log(session, user, LAST_WEEK, bench, (5, 135))
    assert W.records_for_set(session, user.id, first[0].id) == []  # nothing to beat yet

    _, (more_reps, heavier, repeat) = log(
        session, user, DAY, bench, (8, 135), (1, 155), (1, 155))
    records = W.records_for_set(session, user.id, more_reps.id)
    assert [r.kind for r in records] == [W.PR_E1RM]
    assert records[0].value == pytest.approx(171)
    assert records[0].previous == pytest.approx(157.5)
    assert W.records_for_set(session, user.id, heavier.id) == [
        W.PersonalRecord(W.PR_WEIGHT, 155, 135)]
    assert W.records_for_set(session, user.id, repeat.id) == []


def test_backdated_set_only_compares_with_earlier_days(session, user, bench):
    log(session, user, DAY, bench, (5, 200))
    log(session, user, LAST_WEEK - dt.timedelta(days=1), bench, (5, 100))
    _, (s,) = log(session, user, LAST_WEEK, bench, (5, 150))
    assert {r.kind for r in W.records_for_set(session, user.id, s.id)} == {W.PR_WEIGHT, W.PR_E1RM}


def test_warmups_do_not_count_for_records(session, user, bench):
    log(session, user, LAST_WEEK, bench, (5, 200), is_warmup=True)
    _, (s,) = log(session, user, DAY, bench, (5, 135))
    assert W.records_for_set(session, user.id, s.id) == []  # only a warm-up came before
    _, (warmup,) = log(session, user, DAY, bench, (5, 300), is_warmup=True)
    assert W.records_for_set(session, user.id, warmup.id) == []


def test_bodyweight_records(session, user, pullup):
    log(session, user, LAST_WEEK, pullup, (8, 0))
    _, (reps, weighted) = log(session, user, DAY, pullup, (10, 0), (5, 25))
    assert W.records_for_set(session, user.id, reps.id) == [W.PersonalRecord(W.PR_REPS, 10, 8)]
    # Added weight counts as a weight record, but has no meaningful e1RM.
    assert W.records_for_set(session, user.id, weighted.id) == [
        W.PersonalRecord(W.PR_WEIGHT, 25, 0)]


def test_exercise_history(session, user, bench):
    log(session, user, DAY, bench, (5, 150), (15, 100))
    log(session, user, LAST_WEEK, bench, (10, 120))
    log(session, user, DAY, bench, (5, 300), is_warmup=True)
    old, new = W.exercise_history(session, user.id, bench.id)
    assert (old.date, old.best_e1rm) == (LAST_WEEK, pytest.approx(160))
    assert (new.sets, new.volume_lb, new.top_weight_lb, new.best_reps) == (2, 2250, 150, 15)
    assert new.best_e1rm == pytest.approx(175) and new.total_reps == 20
    assert W.exercise_history(session, user.id, bench.id, start=DAY) == [new]


def test_weekly_muscle_sets(session, user, other_user, bench, pullup):
    monday = W.week_start(DAY)
    log(session, user, monday, bench, (5, 135), (5, 135))
    log(session, user, monday + dt.timedelta(days=6), pullup, (8, 0))
    log(session, user, DAY, bench, (10, 45), is_warmup=True)
    log(session, user, monday - dt.timedelta(days=1), bench, (5, 135))
    log(session, user, monday + dt.timedelta(days=7), bench, (5, 135))
    log(session, other_user, DAY, bench, (5, 135))
    sets = W.weekly_muscle_sets(session, user.id, DAY)
    assert {m: n for m, n in sets.items() if n} == {
        "chest": 2, "triceps": 1, "front_delts": 1, "lats": 1, "biceps": 0.5}


def test_personal_bests(session, user, other_user, bench, pullup):
    assert W.personal_bests(session, user.id) == []
    log(session, user, LAST_WEEK, bench, (5, 150), (15, 100))
    log(session, user, LAST_WEEK, pullup, (8, 0))
    log(session, user, DAY, bench, (3, 150), (10, 135))
    log(session, user, DAY, bench, (20, 300), is_warmup=True)
    log(session, other_user, DAY, pullup, (30, 0))
    first, second = W.personal_bests(session, user.id)
    assert first.exercise is bench  # trained most recently
    assert first.weight == W.Best(150, LAST_WEEK)  # the first time it was reached
    assert first.e1rm == W.Best(pytest.approx(180), DAY)
    assert first.reps == W.Best(15, LAST_WEEK)
    assert second.exercise is pullup
    assert second.weight is None and second.e1rm is None
    assert second.reps == W.Best(8, LAST_WEEK)


def test_weekly_totals(session, user, other_user, bench):
    monday = W.week_start(DAY)
    two_weeks_ago = DAY - dt.timedelta(weeks=2)
    log(session, user, DAY, bench, (5, 100), (5, 100))
    log(session, user, monday + dt.timedelta(days=6), bench, (10, 10))
    log(session, user, two_weeks_ago, bench, (1, 200))
    log(session, user, DAY, bench, (10, 45), is_warmup=True)
    log(session, other_user, DAY, bench, (5, 500))
    weeks = W.weekly_totals(session, user.id, two_weeks_ago, DAY)
    assert weeks == [
        W.WeekTotals(monday - dt.timedelta(weeks=2), 1, 1, 200),
        W.WeekTotals(monday - dt.timedelta(weeks=1), 0, 0, 0),
        W.WeekTotals(monday, 2, 3, 1100),
    ]
    assert len(W.weekly_totals(session, user.id, None, DAY)) == 4  # at least four weeks
    log(session, user, DAY - dt.timedelta(weeks=9), bench, (5, 100))
    assert len(W.weekly_totals(session, user.id, None, DAY)) == 10
    assert len(W.weekly_totals(session, user.id, two_weeks_ago, DAY)) == 3
