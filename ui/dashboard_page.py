"""Dashboard: today's food against the targets, this week's training and the weight trend."""

from __future__ import annotations

import datetime as dt

import streamlit as st
from streamlit.navigation.page import StreamlitPage

from core.db import session_scope
from core.services import cardio as K
from core.services import nutrition as N
from core.services import profile as P
from core.services import workouts as W
from core.services.streak import Streak, get_streak
from ui.components import (CALORIE_COLOR, LIFT_COLOR, MACRO_COLORS, Ring, empty_state, macro_ring,
                           plural, section, target_bar, target_rings, trend_line)

# Is a weight drop good news? Depends on the goal.
_DELTA_COLOR = {"cut": "inverse", "bulk": "normal", "maintain": "off"}
_RANGES = {"30 days": 30, "90 days": 90, "All": None}
_SPARKLINE_WEIGH_INS = 14


def _today_food(eaten: N.Macros, profile, nutrition_page: StreamlitPage,
                profile_page: StreamlitPage) -> None:
    with section("Today's food"):
        rings, macros = st.columns([3, 2], gap="large", vertical_alignment="center")
        with rings:
            target_rings([
                Ring("Calories", eaten.kcal, profile.calorie_target, "kcal", CALORIE_COLOR),
                Ring("Protein", eaten.protein_g, profile.protein_target_g, "g",
                     MACRO_COLORS["Protein"]),
            ])
        with macros:
            if eaten.protein_g or eaten.carbs_g or eaten.fat_g:
                macro_ring(eaten.protein_g, eaten.carbs_g, eaten.fat_g,
                           center_label="Calories<br>by macro", height=170)
            elif not eaten.kcal:
                st.markdown(":material/restaurant: **Nothing logged yet today.**")
            target_bar("Carbs", eaten.carbs_g, profile.carbs_target_g, "g")
            target_bar("Fat", eaten.fat_g, profile.fat_target_g, "g")
        with st.container(horizontal=True):
            st.page_link(nutrition_page, label="Log food", icon=":material/add:")
            if not profile.calorie_target:
                st.page_link(profile_page, label="Set your targets", icon=":material/flag:")


def _tiles(profile, weights, week: W.WeekTotals, cardio: K.CardioTotals, streak: Streak,
           today: dt.date) -> None:
    with st.container(horizontal=True):  # wraps on phones
        st.metric("Workouts this week", week.workouts, border=True, height="stretch",
                  delta=plural(week.sets, "working set"), delta_color="off", delta_arrow="off")
        st.metric("Cardio this week", f"{cardio.minutes:.0f} min", border=True, height="stretch",
                  delta=f"{cardio.miles:.1f} mi", delta_color="off", delta_arrow="off")
        hint = f"Best: {plural(streak.best, 'day')}"
        if streak.current and not streak.logged_today:
            hint = "Log something today to keep it"
        st.metric("Streak", plural(streak.current, "day"), border=True, height="stretch",
                  delta=hint, delta_color="off", delta_arrow="off",
                  help="Days in a row with a meal, workout, cardio or weigh-in logged.")
        change = P.weight_change(weights, 30, today)
        recent = [w.weight_lb for w in weights[-_SPARKLINE_WEIGH_INS:]]
        st.metric("Weight", f"{recent[-1]:.1f} lb" if recent else "—", border=True,
                  height="stretch",
                  delta=f"{change:+.1f} lb in 30 days" if change is not None else None,
                  delta_color=_DELTA_COLOR.get(profile.goal, "off"),
                  chart_data=recent if len(recent) > 1 else None, chart_type="line")


def _weight_trend(weights, today: dt.date, profile_page: StreamlitPage) -> None:
    with section("Weight trend"):
        if not weights:
            empty_state("No weigh-ins yet.", hint="Log your weight to start your trend.",
                        icon=":material/monitor_weight:")
        else:
            choice = st.segmented_control("Range", list(_RANGES), default="30 days",
                                          label_visibility="collapsed") or "30 days"
            days = _RANGES[choice]
            shown = [w for w in weights
                     if days is None or w.date >= today - dt.timedelta(days=days)]
            if len(shown) < 2:
                empty_state("Not enough weigh-ins in this range yet.",
                            hint="Your trend line appears after two weigh-ins.",
                            icon=":material/show_chart:")
            else:
                trend_line([w.date for w in shown], [w.weight_lb for w in shown],
                           color=LIFT_COLOR, unit="lb", height=280)
        st.page_link(profile_page, label="Log a weigh-in", icon=":material/add:")


def _training(active, recent, workouts_page: StreamlitPage,
              progress_page: StreamlitPage) -> None:
    with section("Training"):
        if active is not None:
            st.info(f"**{active.name}** is in progress "
                    f"({plural(len(active.sets), 'set')} so far).",
                    icon=":material/fitness_center:")
        elif not recent:
            empty_state("No workouts yet.", hint="Start one and it shows up here.",
                        icon=":material/fitness_center:")
        for w in recent:
            sets, total = W.working_sets(w.sets), W.volume(w.sets)
            names = ", ".join(ex.name for ex, _ in W.group_by_exercise(w.sets))
            st.markdown(f"**{w.name}** · {w.date:%a, %b %d}  \n:gray[{plural(len(sets), 'set')}"
                        + (f" · {total:,.0f} lb" if total else "") + f" · {names}]")
        with st.container(horizontal=True):
            st.page_link(workouts_page, icon=":material/play_arrow:",
                         label="Continue workout" if active is not None else "Start a workout")
            if recent:
                st.page_link(progress_page, label="See progress", icon=":material/trending_up:")


def render_dashboard(profile_page: StreamlitPage, nutrition_page: StreamlitPage,
                     workouts_page: StreamlitPage, progress_page: StreamlitPage) -> None:
    today = dt.date.today()
    user_id = st.session_state.user_id
    st.title("Dashboard")
    st.caption(f"Welcome back, {st.session_state.username}. {today:%A, %B %d}")

    with session_scope() as s:
        profile = P.get_profile(s, user_id)
        weights = P.list_weights(s, user_id)
        eaten = N.day_totals(s, user_id, today)
        week = W.weekly_totals(s, user_id, today, today)[-1]
        cardio = K.week_totals(s, user_id, today)
        streak = get_streak(s, user_id, today)
        active = W.active_workout(s, user_id)
        recent = W.list_workouts(s, user_id, limit=3)

    _today_food(eaten, profile, nutrition_page, profile_page)
    _tiles(profile, weights, week, cardio, streak, today)
    left, right = st.columns([3, 2], gap="large")
    with left:
        _weight_trend(weights, today, profile_page)
    with right:
        _training(active, recent, workouts_page, progress_page)
