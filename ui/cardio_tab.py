"""Cardio tab: log runs, rides and so on, with this week's totals and history."""

from __future__ import annotations

import datetime as dt

import streamlit as st

from core import constants as C
from core.db import session_scope
from core.models import CardioEntry
from core.services import cardio as K
from ui.components import empty_state, entry_row, flash, section

# Session-state keys
_DIALOG = "cardio_dialog"  # id of the entry being edited
_FORM = "cardio_form"      # goes up after each entry, so the inputs start empty again

_HISTORY_LIMIT = 20
_PACE_ACTIVITIES = ("walk", "run")  # shown as min/mile; the others as mph


def _label(activity: str) -> str:
    return C.CARDIO_ACTIVITIES[activity][0]


def _time_text(minutes: float) -> str:
    hours, rest = divmod(round(minutes), 60)
    return f"{hours} h {rest} min" if hours else f"{rest} min"


def _rate_text(activity: str, duration_min: float, distance_mi: float | None) -> str | None:
    if not distance_mi or not duration_min:
        return None
    if activity in _PACE_ACTIVITIES:
        return K.format_pace(K.pace_min_per_mile(duration_min, distance_mi))
    return f"{K.speed_mph(duration_min, distance_mi):.1f} mph"


def _close_dialog() -> None:
    st.session_state.pop(_DIALOG, None)


def _inputs(user_id: int, key: str, entry: CardioEntry | None = None) -> dict:
    """The entry's inputs. Returns the values as log_cardio/update_cardio arguments."""
    activity_col, date_col = st.columns(2)
    activities = list(C.CARDIO_ACTIVITIES)
    activity = activity_col.selectbox(
        "Activity", activities, format_func=_label, key=f"{key}_activity",
        index=activities.index(entry.activity) if entry else activities.index("run"))
    date = date_col.date_input("Date", value=entry.date if entry else "today",
                               max_value="today", format="MM/DD/YYYY", key=f"{key}_date")
    duration_col, distance_col = st.columns(2)
    duration = duration_col.number_input(
        "Duration (min)", min_value=0.0, value=entry.duration_min if entry else None, step=5.0,
        format="%g", key=f"{key}_duration")
    distance = distance_col.number_input(
        "Distance in miles (optional)", min_value=0.0, value=entry.distance_mi if entry else None,
        step=0.5, format="%g", key=f"{key}_distance")
    hr_col, kcal_col = st.columns(2)
    avg_hr = hr_col.number_input(
        "Average heart rate (optional)", min_value=30, max_value=250,
        value=entry.avg_hr if entry else None, step=1, key=f"{key}_hr")
    entered = entry.calories_burned if entry and not entry.calories_estimated else None
    kcal = kcal_col.number_input(
        "Calories burned (optional)", min_value=0.0, value=entered, step=10.0, format="%g",
        key=f"{key}_kcal", help="Leave empty to estimate them from your weight.")
    notes = st.text_input("Notes (optional)", value=(entry.notes or "") if entry else "",
                          key=f"{key}_notes")

    hints = []
    if duration and date and kcal is None:
        with session_scope() as s:
            weight = K.weight_on(s, user_id, date)
        if weight is None:
            hints.append("Add a weigh-in on the Profile page to get a calorie estimate")
        else:
            hints.append(f"About {K.estimate_calories(activity, duration, weight):,.0f} kcal "
                         f"at {weight:g} lb (rough estimate)")
    if rate := _rate_text(activity, duration or 0, distance):
        hints.insert(0, rate)
    if hints:
        st.caption(" · ".join(hints))
    return {"date": date, "activity": activity, "duration_min": duration,
            "distance_mi": distance, "avg_hr": avg_hr, "calories_burned": kcal, "notes": notes}


def _inputs_ok(values: dict) -> bool:
    if not values["duration_min"] or values["date"] is None:
        st.error("Enter the date and duration.")
        return False
    return True


@st.dialog("Edit cardio", on_dismiss=_close_dialog)
def _edit_dialog(user_id: int, entry_id: int) -> None:
    with session_scope() as s:
        entry = K.get_cardio(s, user_id, entry_id)
    if entry is None:
        st.warning("This entry no longer exists.")
        return
    values = _inputs(user_id, f"cardio_edit_{entry_id}", entry)
    if st.button("Save changes", type="primary", width="stretch", key="cardio_save"):
        if _inputs_ok(values):
            with session_scope() as s:
                K.update_cardio(s, user_id, entry_id, **values)
            _close_dialog()
            flash("Cardio updated.")


def show_cardio_dialog(user_id: int) -> None:
    if (entry_id := st.session_state.get(_DIALOG)) is not None:
        _edit_dialog(user_id, entry_id)


def _week(user_id: int) -> None:
    with session_scope() as s:
        week = K.week_totals(s, user_id, dt.date.today())
    st.subheader("This week")
    with st.container(horizontal=True):  # wraps to two per row on phones
        st.metric("Sessions", week.sessions, border=True)
        st.metric("Time", _time_text(week.minutes), border=True)
        st.metric("Distance", f"{week.miles:,.1f} mi", border=True)
        st.metric("Burned", f"{week.kcal:,.0f} kcal", border=True,
                  help="Includes estimates. Your daily calorie target already covers your "
                       "usual activity, so these aren't added to it.")


def _history(user_id: int) -> None:
    with session_scope() as s:
        entries = K.list_cardio(s, user_id, limit=_HISTORY_LIMIT)
    st.subheader("Recent cardio")
    if not entries:
        empty_state("No cardio yet.", hint="Log a walk, run or ride above.",
                    icon=":material/directions_run:")
    for e in entries:
        parts = [f"{e.date:%a, %b %d, %Y}", _rate_text(e.activity, e.duration_min, e.distance_mi),
                 f"{e.avg_hr} bpm" if e.avg_hr else None, e.notes]
        value = f"**{_time_text(e.duration_min)}**"
        if e.distance_mi:
            value += f" · {e.distance_mi:g} mi"
        if e.calories_burned is not None:
            value += f" · {'about ' if e.calories_estimated else ''}{e.calories_burned:,.0f} kcal"
        action = entry_row(_label(e.activity), key=f"cardio_row_{e.id}", editable=True,
                           subtitle=" · ".join(filter(None, parts)), value=value)
        if action == "edit":
            st.session_state[_DIALOG] = e.id  # shown at the end of the page
        elif action == "delete":
            with session_scope() as s:
                K.delete_cardio(s, user_id, e.id)
            flash(f"Deleted {_label(e.activity).lower()} on {e.date:%b %d}.")


def render_cardio(user_id: int) -> None:
    _week(user_id)
    with section("Log cardio"):
        version = st.session_state.setdefault(_FORM, 0)
        values = _inputs(user_id, f"cardio_new_{version}")
        if st.button("Log cardio", type="primary", icon=":material/add:", key="cardio_log"):
            if _inputs_ok(values):
                with session_scope() as s:
                    K.log_cardio(s, user_id, **values)
                st.session_state[_FORM] += 1
                flash(f"Logged {_time_text(values['duration_min'])} of "
                      f"{_label(values['activity']).lower()}.")
    _history(user_id)
