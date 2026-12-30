import datetime as dt

import pytest

from core.models import User
from core.services import cardio as K
from core.services.profile import log_weight

DAY = dt.date(2026, 6, 17)  # a Wednesday


def _user(session, name):
    user = User(username=name, password_hash="x")
    session.add(user)
    session.flush()
    return user.id


@pytest.fixture
def uid(session):
    return _user(session, "tester")


@pytest.fixture
def other(session):
    return _user(session, "someone")


def test_estimate_calories():
    # Running is 9.8 MET; 220.462 lb is 100 kg.
    assert K.estimate_calories("run", 30, 220.462) == pytest.approx(490, abs=0.1)
    with pytest.raises(ValueError, match="activity"):
        K.estimate_calories("nap", 30, 180)


def test_pace_and_speed():
    assert K.pace_min_per_mile(25.5, 3) == 8.5
    assert K.speed_mph(30, 7.5) == 15
    assert K.pace_min_per_mile(30, None) is None and K.speed_mph(30, 0) is None
    assert K.format_pace(8.5) == "8:30 /mi"
    assert K.format_pace(8.999) == "9:00 /mi"  # never "8:60"


def test_weight_on_uses_the_weigh_in_of_the_time(session, uid, other):
    log_weight(session, other, DAY, 250)
    assert K.weight_on(session, uid, DAY) is None
    log_weight(session, uid, DAY - dt.timedelta(days=10), 200)
    log_weight(session, uid, DAY, 190)
    assert K.weight_on(session, uid, DAY - dt.timedelta(days=1)) == 200
    assert K.weight_on(session, uid, DAY + dt.timedelta(days=5)) == 190
    assert K.weight_on(session, uid, DAY - dt.timedelta(days=30)) == 200


def test_log_estimates_only_missing_calories(session, uid):
    unknown = K.log_cardio(session, uid, DAY, "run", 30)
    assert unknown.calories_burned is None and unknown.calories_estimated is False

    log_weight(session, uid, DAY, 180)
    estimated = K.log_cardio(session, uid, DAY, "run", 30, distance_mi=0, avg_hr=0, notes=" ")
    assert estimated.calories_burned == pytest.approx(K.estimate_calories("run", 30, 180))
    assert estimated.calories_estimated is True
    assert (estimated.distance_mi, estimated.avg_hr, estimated.notes) == (None, None, None)

    entered = K.log_cardio(session, uid, DAY, "run", 30, calories_burned=350)
    assert entered.calories_burned == 350 and entered.calories_estimated is False


def test_validation(session, uid):
    with pytest.raises(ValueError, match="Duration"):
        K.log_cardio(session, uid, DAY, "run", 0)
    with pytest.raises(ValueError, match="activity"):
        K.log_cardio(session, uid, DAY, "nap", 30)
    with pytest.raises(ValueError, match="negative"):
        K.log_cardio(session, uid, DAY, "run", 30, distance_mi=-1)
    assert K.list_cardio(session, uid) == []


def test_update(session, uid, other):
    log_weight(session, uid, DAY, 180)
    entry = K.log_cardio(session, uid, DAY, "run", 30, distance_mi=3, calories_burned=350)
    changes = {"date": DAY, "activity": "walk", "duration_min": 60}
    assert K.update_cardio(session, other, entry.id, **changes) is None
    K.update_cardio(session, uid, entry.id, **changes)
    assert entry.activity == "walk" and entry.distance_mi is None
    assert entry.calories_estimated is True
    assert entry.calories_burned == pytest.approx(K.estimate_calories("walk", 60, 180))


def test_delete(session, uid, other):
    entry = K.log_cardio(session, uid, DAY, "run", 30)
    assert K.delete_cardio(session, other, entry.id) is False
    assert K.delete_cardio(session, uid, entry.id) is True
    assert K.list_cardio(session, uid) == []


def test_list_and_week_totals(session, uid, other):
    monday = dt.date(2026, 6, 15)
    first = K.log_cardio(session, uid, monday, "run", 30, distance_mi=3, calories_burned=300)
    last = K.log_cardio(session, uid, monday + dt.timedelta(days=6), "row", 20)
    before = K.log_cardio(session, uid, monday - dt.timedelta(days=1), "run", 60)
    K.log_cardio(session, uid, monday + dt.timedelta(days=7), "run", 60)
    K.log_cardio(session, other, DAY, "run", 60)
    assert K.list_cardio(session, uid, end=last.date) == [last, first, before]
    assert K.list_cardio(session, uid, start=monday, end=last.date, limit=1) == [last]
    assert K.week_totals(session, uid, DAY) == K.CardioTotals(2, 50, 3, 300)
