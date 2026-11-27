"""Analytics tab (on the Nutrition page): calories and macros over time."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from core.db import session_scope
from core.services import nutrition as N
from core.services import profile as P
from ui.components import (CALORIE_COLOR, MACRO_COLORS, daily_bars, empty_state, macro_kcal_stack,
                           macro_ring, section, stat_card)

_RANGES = {"7 days": 7, "30 days": 30, "90 days": 90}


def _stat_row(series: list[N.DayTotals], profile) -> None:
    logged = [d for d in series if d.logged]
    avg = N.averages(series)
    hit = N.protein_hit_rate(series, profile.protein_target_g)
    kcal_target, protein_target = profile.calorie_target, profile.protein_target_g

    cols = st.columns(4)
    with cols[0]:
        delta = (f"{avg.kcal - kcal_target:+,.0f} vs target" if kcal_target else None)
        stat_card("Avg calories", f"{avg.kcal:,.0f}", delta=delta, delta_color="off",
                  caption="kcal per logged day")
    with cols[1]:
        stat_card("Avg protein", f"{avg.protein_g:.0f} g",
                  caption=f"of {protein_target:.0f} g target" if protein_target
                  else "No protein target")
    with cols[2]:
        stat_card("Protein target hit", "—" if hit is None else f"{hit:.0%}",
                  caption=(f"{round(hit * len(logged))} of {len(logged)} logged days"
                           if hit is not None else "Set a protein target"))
    with cols[3]:
        stat_card("Days logged", f"{len(logged)} / {len(series)}",
                  caption="Averages skip days with nothing logged")


def _average_macros(series: list[N.DayTotals], profile) -> None:
    avg = N.averages(series)
    with section("Average macros", "Per logged day, vs your targets"):
        macro_ring(avg.protein_g, avg.carbs_g, avg.fat_g,
                   center_label=f"{avg.kcal:,.0f}<br>kcal", height=200)
        for name, value, target in (("Protein", avg.protein_g, profile.protein_target_g),
                                    ("Carbs", avg.carbs_g, profile.carbs_target_g),
                                    ("Fat", avg.fat_g, profile.fat_target_g)):
            goal = f" / {target:.0f} g" if target else ""
            # The colored dot carries identity; the text stays in normal ink.
            dot = f'<span style="color:{MACRO_COLORS[name]}">●</span>'
            st.markdown(f"{dot} **{name}** {value:.0f} g{goal}", unsafe_allow_html=True)


def _table(series: list[N.DayTotals]) -> None:
    def val(d: N.DayTotals, attr: str):
        return round(getattr(d.macros, attr)) if d.logged else None

    df = pd.DataFrame({
        "Date": [d.date for d in reversed(series)],
        "Calories": [val(d, "kcal") for d in reversed(series)],
        "Protein (g)": [val(d, "protein_g") for d in reversed(series)],
        "Carbs (g)": [val(d, "carbs_g") for d in reversed(series)],
        "Fat (g)": [val(d, "fat_g") for d in reversed(series)],
        "Entries": [d.entries for d in reversed(series)],
    })
    with st.expander("Show as table", icon=":material/table:"):
        st.dataframe(df, hide_index=True, width="stretch",
                     column_config={"Date": st.column_config.DateColumn(format="ddd, MMM D")})


def render_analytics(user_id: int) -> None:
    choice = st.segmented_control("Range", list(_RANGES), default="30 days",
                                  key="nutri_range", label_visibility="collapsed") or "30 days"
    days = _RANGES[choice]
    today = dt.date.today()
    with session_scope() as s:
        series = N.daily_series(s, user_id, today - dt.timedelta(days=days - 1), today)
        profile = P.get_profile(s, user_id)

    if not any(d.logged for d in series):
        empty_state(f"Nothing logged in the last {days} days.",
                    hint="Log some meals in the Diary tab and your trends show up here.",
                    icon=":material/insights:")
        return

    _stat_row(series, profile)
    dates = [d.date for d in series]

    def per_day(attr: str) -> list:
        return [getattr(d.macros, attr) if d.logged else None for d in series]

    with section("Calories per day", "Days with nothing logged are left empty."):
        daily_bars(dates, per_day("kcal"), color=CALORIE_COLOR, unit="kcal",
                   target=profile.calorie_target, height=320)

    left, right = st.columns([3, 2], gap="large")
    with left:
        with section("Calories by macro", "Where each day's calories came from."):
            macro_kcal_stack(dates, per_day("protein_g"), per_day("carbs_g"), per_day("fat_g"),
                             height=300, plot_px=550)
        with section("Protein per day"):
            daily_bars(dates, per_day("protein_g"), color=MACRO_COLORS["Protein"], unit="g",
                       target=profile.protein_target_g, height=260, plot_px=550)
    with right:
        _average_macros(series, profile)
    _table(series)
