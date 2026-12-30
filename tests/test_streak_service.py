import datetime as dt

from core.models import Exercise, User
from core.services import nutrition as N
from core.services import workouts as W
from core.services.cardio import log_cardio
from core.services.profile import log_weight
from core.services.streak import Streak, get_streak, logged_days, streak

TODAY = dt.date(2026, 6, 17)


def ago(*days):
    return [TODAY - dt.timedelta(days=n) for n in days]


def test_streak():
    assert streak([], TODAY) == Streak(0, 0, False)
    assert streak(ago(0), TODAY) == Streak(1, 1, True)
    assert streak(ago(0, 1, 2, 4), TODAY) == Streak(3, 3, True)
    assert streak(ago(1, 1, 2), TODAY) == Streak(2, 2, False)  # today can still be logged
    assert streak(ago(2, 3, 4), TODAY) == Streak(0, 3, False)
    assert streak(ago(0, 5, 6, 7), TODAY) == Streak(1, 3, True)


def test_future_days_are_ignored():
    assert streak(ago(-1, -2, 0), TODAY) == Streak(1, 1, True)


def test_every_kind_of_log_counts(session):
    user, other = User(username="a", password_hash="x"), User(username="b", password_hash="x")
    squat = Exercise(name="Squat", primary_muscle="quads", equipment="barbell")
    session.add_all([user, other, squat])
    session.flush()
    food, lift, cardio, weight, empty, others = ago(0, 1, 2, 3, 4, 5)
    N.quick_add(session, user.id, food, "lunch", 500)
    workout = W.start_workout(session, user.id, lift, timed=False)
    W.add_set(session, user.id, workout.id, squat.id, 5, 200)
    W.finish_workout(session, user.id, workout.id)
    log_cardio(session, user.id, cardio, "run", 30)
    log_weight(session, user.id, weight, 180)
    W.start_workout(session, user.id, empty, timed=False)  # no sets, so it doesn't count
    log_weight(session, other.id, others, 180)
    assert logged_days(session, user.id) == {food, lift, cardio, weight}
    assert get_streak(session, user.id, TODAY) == Streak(4, 4, True)
