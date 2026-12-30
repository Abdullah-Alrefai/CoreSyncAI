"""Progress: training totals, strength per exercise, records and sets per muscle."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st
from streamlit.navigation.page import StreamlitPage

from core import constants as C
from core.db import session_scope
from core.services import cardio as K
from core.services import profile as P
from core.services import workouts as W
from ui.components import (LIFT_COLOR, empty_state, muscle_bars, period_bars, section,
                           trend_line)

_RANGES = {"4 weeks": 4, "12 weeks": 12, "1 year": 52, "All": None}
_DEFAULT_RANGE = "12 weeks"
_WEEK = "progress_week"  # Monday of the week shown in the Muscles tab
_SETS_GUIDE = 10         # common minimum of weekly sets for building muscle

_DATE_COLUMN = st.column_config.DateColumn(format="MMM D, YYYY")


def _range_start(key: str, today: dt.date) -> dt.date | None:
    """Range buttons. Returns the first Monday of the range, or None for all time."""
    choice = st.segmented_control("Range", list(_RANGES), default=_DEFAULT_RANGE, key=key,
                                  label_visibility="collapsed") or _DEFAULT_RANGE
    weeks = _RANGES[choice]
    return W.week_start(today) - dt.timedelta(weeks=weeks - 1) if weeks else None


def _table(data: dict, **columns) -> None:
    with st.expander("Show as table", icon=":material/table:"):
        st.dataframe(pd.DataFrame(data), hide_index=True, width="stretch", placeholder="—",
                     column_config=columns)


def _no_workouts(workouts_page: StreamlitPage) -> None:
    empty_state("No workouts here yet.", hint="Log a workout and your progress shows up here.",
                icon=":material/fitness_center:")
    st.page_link(workouts_page, label="Go to Workouts", icon=":material/arrow_forward:")


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
def _overview(user_id: int, today: dt.date, workouts_page: StreamlitPage) -> None:
    start = _range_start("progress_overview_range", today)
    with session_scope() as s:
        weeks = W.weekly_totals(s, user_id, start, today)
        cardio = K.cardio_totals(K.list_cardio(s, user_id, start, today))
        weights = [w for w in P.list_weights(s, user_id) if start is None or w.date >= start]

    hours, minutes = divmod(round(cardio.minutes), 60)
    with st.container(horizontal=True):  # wraps to two per row on phones
        st.metric("Workouts", sum(w.workouts for w in weeks), border=True)
        st.metric("Working sets", f"{sum(w.sets for w in weeks):,}", border=True)
        st.metric("Volume", f"{sum(w.volume_lb for w in weeks):,.0f} lb", border=True,
                  help="Weight × reps, added up over your working sets.")
        st.metric("Cardio", f"{hours} h {minutes} min" if hours else f"{minutes} min", border=True)

    # Someone who only does bodyweight exercises has sets but no volume.
    weighted = any(w.volume_lb for w in weeks) or not any(w.sets for w in weeks)
    title, caption = (("Volume per week", "Total weight lifted, Monday to Sunday.") if weighted
                      else ("Sets per week", "Working sets, Monday to Sunday."))
    with section(title, caption):
        if any(w.sets for w in weeks):
            dates = [w.monday for w in weeks]
            period_bars(dates, [w.volume_lb if weighted else w.sets for w in weeks],
                        color=LIFT_COLOR, unit="lb" if weighted else "sets",
                        step_days=7, hover_prefix="Week of ")
            _table({"Week of": dates[::-1], "Workouts": [w.workouts for w in weeks][::-1],
                    "Sets": [w.sets for w in weeks][::-1],
                    "Volume (lb)": [round(w.volume_lb) for w in weeks][::-1]},
                   **{"Week of": _DATE_COLUMN})
        else:
            _no_workouts(workouts_page)

    with section("Bodyweight"):
        if len(weights) < 2:
            empty_state("Not enough weigh-ins in this range yet.",
                        hint="Your trend appears after two weigh-ins.",
                        icon=":material/monitor_weight:")
        else:
            dates, values = [w.date for w in weights], [w.weight_lb for w in weights]
            st.caption(f"{values[-1] - values[0]:+.1f} lb from {dates[0]:%b %d} "
                       f"to {dates[-1]:%b %d}")
            trend_line(dates, values, color=LIFT_COLOR, unit="lb")
            _table({"Date": dates[::-1], "Weight (lb)": values[::-1]}, Date=_DATE_COLUMN)


# ---------------------------------------------------------------------------
# Strength
# ---------------------------------------------------------------------------
def _strength_metrics(history: list[W.DayPerformance]) -> dict[str, tuple[str, list]]:
    """Metrics that apply to this exercise: label -> (unit, one value per day or None)."""
    metrics = {
        "Est. 1-rep max": ("lb", [d.best_e1rm for d in history]),
        "Heaviest weight": ("lb", [d.top_weight_lb or None for d in history]),
        "Most reps": ("reps", [d.best_reps for d in history]),
    }
    return {k: v for k, v in metrics.items() if any(v[1])}


def _exercise_charts(history: list[W.DayPerformance], exercise_id: int) -> None:
    dates = [d.date for d in history]
    metrics = _strength_metrics(history)
    choice = next(iter(metrics))
    if len(metrics) > 1:
        # Keyed per exercise: which metrics apply depends on the exercise.
        choice = st.segmented_control(
            "Metric", list(metrics), default=choice,
            key=f"progress_metric_{exercise_id}_{len(metrics)}",
            label_visibility="collapsed") or choice
    unit, values = metrics[choice]
    points = [(d, v) for d, v in zip(dates, values) if v is not None]

    left, right = st.columns(2, gap="large")
    with left:
        st.markdown(f"**{choice}** (best set of each day)")
        if len(points) < 2:
            empty_state("Not enough sets for this trend yet.", icon=":material/show_chart:")
        else:
            trend_line([d for d, _ in points], [v for _, v in points], color=LIFT_COLOR,
                       unit=unit)
    with right:
        weighted = any(d.volume_lb for d in history)
        st.markdown("**Volume per day**" if weighted else "**Total reps per day**")
        period_bars(dates, [d.volume_lb if weighted else d.total_reps for d in history],
                    color=LIFT_COLOR, unit="lb" if weighted else "reps", plot_px=480)


def _records(bests: list[W.ExerciseBests]) -> None:
    def column(attr: str, value) -> list:
        return [value(r) if (r := getattr(b, attr)) else None for b in bests]

    with section("Personal records", "Your all-time bests, without warm-ups."):
        st.dataframe(
            pd.DataFrame({
                "Exercise": [b.exercise.name for b in bests],
                "Heaviest (lb)": column("weight", lambda r: r.value),
                "Lifted on": column("weight", lambda r: r.date),
                "Est. 1-rep max (lb)": column("e1rm", lambda r: round(r.value, 1)),
                "Reached on": column("e1rm", lambda r: r.date),
                "Most reps": column("reps", lambda r: int(r.value)),
                "Done on": column("reps", lambda r: r.date),
            }),
            hide_index=True, width="stretch", placeholder="—",
            column_config={
                "Exercise": st.column_config.TextColumn(pinned=True),
                "Heaviest (lb)": st.column_config.NumberColumn(format="%g"),
                "Est. 1-rep max (lb)": st.column_config.NumberColumn(
                    format="%.1f", help="Estimated from sets of 1-12 reps. Not available for "
                                        "bodyweight exercises."),
                "Lifted on": _DATE_COLUMN, "Reached on": _DATE_COLUMN, "Done on": _DATE_COLUMN,
            })


def _strength(user_id: int, today: dt.date, workouts_page: StreamlitPage) -> None:
    with session_scope() as s:
        bests = W.personal_bests(s, user_id)
    if not bests:
        _no_workouts(workouts_page)
        return
    names = {b.exercise.id: b.exercise.name for b in bests}
    with section("Exercise progress"):
        exercise_id = st.selectbox("Exercise", list(names), format_func=names.get,
                                   key="progress_exercise")
        start = _range_start("progress_strength_range", today)
        with session_scope() as s:
            history = W.exercise_history(s, user_id, exercise_id, start)
        if len(history) < 2:
            empty_state("Not enough workouts in this range yet.",
                        hint="Charts appear once you've done this exercise on two days.",
                        icon=":material/show_chart:")
        else:
            _exercise_charts(history, exercise_id)
            recent = history[::-1]
            _table({"Date": [d.date for d in recent], "Sets": [d.sets for d in recent],
                    "Heaviest (lb)": [d.top_weight_lb for d in recent],
                    "Most reps": [d.best_reps for d in recent],
                    "Est. 1-rep max (lb)": [d.best_e1rm and round(d.best_e1rm, 1)
                                            for d in recent],
                    "Volume (lb)": [round(d.volume_lb) for d in recent]}, Date=_DATE_COLUMN)
    _records(bests)


# ---------------------------------------------------------------------------
# Muscles
# ---------------------------------------------------------------------------
def _shift_week(weeks: int) -> None:
    st.session_state[_WEEK] += dt.timedelta(weeks=weeks)


def _muscles(user_id: int, today: dt.date) -> None:
    this_week = W.week_start(today)
    monday = st.session_state.setdefault(_WEEK, this_week)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.button(":material/chevron_left:", key="progress_week_prev", help="Previous week",
                  on_click=_shift_week, args=(-1,))
        st.button(":material/chevron_right:", key="progress_week_next", help="Next week",
                  on_click=_shift_week, args=(1,), disabled=monday >= this_week)
        prefix = "This week: " if monday == this_week else ""
        st.markdown(f"**{prefix}{monday:%b %d} - {monday + dt.timedelta(days=6):%b %d, %Y}**")

    with session_scope() as s:
        sets = W.weekly_muscle_sets(s, user_id, monday)
    with section("Sets per muscle",
                 "Working sets. A muscle that only assists in an exercise gets half a set."):
        if not any(sets.values()):
            empty_state("No sets logged this week.", icon=":material/fitness_center:")
            return
        muscle_bars({C.MUSCLES[m]: n for m, n in sets.items()}, color=LIFT_COLOR,
                    guide=_SETS_GUIDE)
        st.caption(f"The dotted line marks {_SETS_GUIDE} sets a week, a common minimum for "
                   "building muscle.")


def render_progress_page(workouts_page: StreamlitPage) -> None:
    st.title("Progress")
    user_id, today = st.session_state.user_id, dt.date.today()
    overview, strength, muscles = st.tabs(["Overview", "Strength", "Muscles"])
    with overview:
        _overview(user_id, today, workouts_page)
    with strength:
        _strength(user_id, today, workouts_page)
    with muscles:
        _muscles(user_id, today)
