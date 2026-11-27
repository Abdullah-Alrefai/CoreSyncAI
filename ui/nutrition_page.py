"""Nutrition: food diary by meal, with food search, barcode lookup, quick-add,
copying and saved meals. Other tabs: ui/nutrition_analytics.py, ui/my_foods_tab.py.
The food search itself lives in ui/food_picker.py."""

from __future__ import annotations

import datetime as dt

import streamlit as st
from streamlit.navigation.page import StreamlitPage

from core import constants as C
from core.db import session_scope
from core.models import Food, FoodLog
from core.services import nutrition as N
from core.services import profile as P
from ui import food_picker as FP
from ui.components import (entry_row, flash, macro_ring, macro_text, section, show_flash,
                           stat_card)
from ui.my_foods_tab import render_my_foods
from ui.nutrition_analytics import render_analytics

# Session-state keys
_DAY = "nutri_day"            # the diary date shown
_DIALOG = "nutri_dialog"      # open dialog: ("add",), ("quick",) or ("edit", entry_id)
_MEAL = "nutri_meal"          # meal chosen in the add-food / quick-add dialog
_PICKER = "nutri"             # state-key prefix of the add-food dialog's food picker


def _day_label(day: dt.date) -> str:
    offset = (day - dt.date.today()).days
    named = {0: "Today", -1: "Yesterday", 1: "Tomorrow"}.get(offset)
    return f"{named}, {day:%b %d}" if named else f"{day:%A, %b %d}"


# ---------------------------------------------------------------------------
# Dialog state. The open dialog is remembered so it is shown again on every
# full rerun until it is closed (by saving, or by dismissing it).
# ---------------------------------------------------------------------------
def _close_dialog() -> None:
    st.session_state.pop(_DIALOG, None)


def _done(message: str) -> None:
    """Close the dialog and show a toast."""
    _close_dialog()
    flash(message)


def _open_add_food(meal: str) -> None:
    FP.reset(_PICKER)
    st.session_state[_MEAL] = meal
    st.session_state[_DIALOG] = ("add",)


def _open_quick_add(meal: str) -> None:
    st.session_state[_MEAL] = meal
    st.session_state[_DIALOG] = ("quick",)


def _open_edit(entry_id: int) -> None:
    st.session_state[_DIALOG] = ("edit", entry_id)


def _show_open_dialog(user_id: int, day: dt.date) -> None:
    match st.session_state.get(_DIALOG):
        case ("add",):
            _add_food_dialog(user_id, day)
        case ("quick",):
            _quick_add_dialog(user_id, day)
        case ("edit", entry_id):
            _edit_dialog(user_id, entry_id)


# ---------------------------------------------------------------------------
# Add-food dialog
# ---------------------------------------------------------------------------
def _log_picked_food(user_id: int, day: dt.date, food_id: int) -> None:
    with session_scope() as s:
        food = N.get_food(s, user_id, food_id)
    if food is None:
        FP.clear_pick(_PICKER)
        st.warning("That food is no longer available.")
        return

    st.markdown(f"#### {N.food_display_name(food)}")
    st.caption(FP.food_caption(food))
    amount, unit, grams = FP.amount_picker(food, "nutri_add")
    if grams:
        FP.macro_preview(N.macros_for(food, grams), grams)

    back, log = st.columns(2)
    back.button("Back to results", icon=":material/arrow_back:", width="stretch",
                on_click=FP.clear_pick, args=(_PICKER,))
    if log.button("Log food", type="primary", icon=":material/add:", width="stretch",
                  disabled=not grams):
        meal = st.session_state[_MEAL]
        with session_scope() as s:
            N.log_food(s, user_id, day, meal, food.id, grams, N.serving_label(amount, unit))
        _done(f"Logged {food.name} to {C.MEALS[meal]}.")


@st.dialog("Add food", width="large", on_dismiss=_close_dialog)
def _add_food_dialog(user_id: int, day: dt.date) -> None:
    st.selectbox("Meal", list(C.MEALS), format_func=C.MEALS.get, key=_MEAL)
    st.caption(_day_label(day))
    if (food_id := FP.picked(_PICKER)) is not None:
        _log_picked_food(user_id, day, food_id)
        return
    search, barcode, saved = st.tabs(["Search", "Barcode", "Saved meals"])
    with search:
        FP.search_tab(user_id, _PICKER)
    with barcode:
        FP.barcode_tab(_PICKER)
    with saved:
        _saved_meals_tab(user_id, day)


def _saved_meals_tab(user_id: int, day: dt.date) -> None:
    with session_scope() as s:
        meals = N.saved_meal_summaries(s, user_id)
    if not meals:
        st.caption("No saved meals yet. Use More → Save as meal under a meal in your diary, "
                   "or build one in the My foods tab.")
        return
    for m in meals:
        with st.container(border=True):
            text, button = st.columns([5, 1], vertical_alignment="center")
            text.markdown(f"**{m.name}**")
            if not m.items:
                text.caption("No foods yet. Add some in My foods.")
            else:
                t = m.totals
                text.caption(f"{t.kcal:,.0f} kcal · {macro_text(t.protein_g, t.carbs_g, t.fat_g)}")
                text.caption(", ".join(name for name, _, _ in m.items))
            if button.button("Log", key=f"nutri_log_saved_{m.id}", type="primary",
                             width="stretch", disabled=not m.items):
                meal = st.session_state[_MEAL]
                with session_scope() as s:
                    N.log_saved_meal(s, user_id, m.id, day, meal)
                _done(f"Logged {m.name} to {C.MEALS[meal]}.")


# ---------------------------------------------------------------------------
# Quick-add dialog
# ---------------------------------------------------------------------------
@st.dialog("Quick add", on_dismiss=_close_dialog)
def _quick_add_dialog(user_id: int, day: dt.date) -> None:
    st.caption(f"{_day_label(day)} · log calories without looking up a food.")
    with st.form("nutri_quick", border=False):
        meal = st.selectbox("Meal", list(C.MEALS), format_func=C.MEALS.get, key=_MEAL)
        name = st.text_input("Name (optional)", placeholder="e.g. Restaurant burger")
        cols = st.columns(4)
        kcal = cols[0].number_input("Calories", min_value=0.0, value=None, step=10.0,
                                    format="%.0f")
        protein = cols[1].number_input("Protein (g)", min_value=0.0, value=None, step=1.0)
        carbs = cols[2].number_input("Carbs (g)", min_value=0.0, value=None, step=1.0)
        fat = cols[3].number_input("Fat (g)", min_value=0.0, value=None, step=1.0)
        added = st.form_submit_button("Add", type="primary", icon=":material/add:",
                                      width="stretch")
    if added:
        if not kcal:
            st.error("Enter the calories.")
            return
        with session_scope() as s:
            entry = N.quick_add(s, user_id, day, meal, kcal, protein_g=protein or 0,
                                carbs_g=carbs or 0, fat_g=fat or 0, name=name)
            label = entry.name
        _done(f"Added {label} ({kcal:,.0f} kcal) to {C.MEALS[meal]}.")


# ---------------------------------------------------------------------------
# Edit-entry dialog
# ---------------------------------------------------------------------------
def _edit_food_entry(user_id: int, entry: FoodLog, food: Food | None) -> None:
    initial = FP.initial_amount(entry.serving_label, entry.quantity_g, food)
    amount, unit, grams = FP.amount_picker(food, f"nutri_edit_{entry.id}", initial=initial)
    if grams:
        # Scale the values it was logged with (the food may have changed since).
        FP.macro_preview(N.entry_macros(entry).scaled(grams / entry.quantity_g), grams)
    meal_col, date_col = st.columns(2)
    meal = meal_col.selectbox("Meal", list(C.MEALS), index=list(C.MEALS).index(entry.meal),
                              format_func=C.MEALS.get, key=f"nutri_edit_meal_{entry.id}")
    day = date_col.date_input("Date", value=entry.date, key=f"nutri_edit_date_{entry.id}")

    if st.button("Save changes", type="primary", disabled=not grams, width="stretch"):
        with session_scope() as s:
            N.update_entry(s, user_id, entry.id, quantity_g=grams,
                           serving_label=N.serving_label(amount, unit), meal=meal, date=day)
        _done("Entry updated.")


def _edit_quick_add(user_id: int, entry: FoodLog) -> None:
    with st.form(f"nutri_edit_quick_{entry.id}", border=False):
        name = st.text_input("Name", value=entry.name)
        cols = st.columns(4)
        kcal = cols[0].number_input("Calories", min_value=0.0, value=float(entry.kcal), step=10.0)
        protein = cols[1].number_input("Protein (g)", min_value=0.0, value=float(entry.protein_g))
        carbs = cols[2].number_input("Carbs (g)", min_value=0.0, value=float(entry.carbs_g))
        fat = cols[3].number_input("Fat (g)", min_value=0.0, value=float(entry.fat_g))
        meal_col, date_col = st.columns(2)
        meal = meal_col.selectbox("Meal", list(C.MEALS), index=list(C.MEALS).index(entry.meal),
                                  format_func=C.MEALS.get)
        day = date_col.date_input("Date", value=entry.date)
        saved = st.form_submit_button("Save changes", type="primary", width="stretch")
    if saved:
        with session_scope() as s:
            N.update_quick_add(s, user_id, entry.id, kcal=kcal, protein_g=protein,
                               carbs_g=carbs, fat_g=fat, name=name)
            N.update_entry(s, user_id, entry.id, meal=meal, date=day)
        _done("Entry updated.")


@st.dialog("Edit entry", on_dismiss=_close_dialog)
def _edit_dialog(user_id: int, entry_id: int) -> None:
    with session_scope() as s:
        entry = N.get_entry(s, user_id, entry_id)
        food = entry.food if entry else None  # loaded here, while the session is open
    if entry is None:
        _close_dialog()
        st.warning("This entry no longer exists.")
        return
    st.markdown(f"#### {entry.name}")
    if N.is_quick_add(entry):
        _edit_quick_add(user_id, entry)
    else:
        _edit_food_entry(user_id, entry, food)


# ---------------------------------------------------------------------------
# Diary
# ---------------------------------------------------------------------------
def _shift_day(days: int) -> None:
    st.session_state[_DAY] += dt.timedelta(days=days)


def _go_today() -> None:
    st.session_state[_DAY] = dt.date.today()


def _copy_previous_day(user_id: int, day: dt.date, meal: str | None = None) -> None:
    """Copy the previous day's entries (all, or one meal) into `day`."""
    previous = day - dt.timedelta(days=1)
    with session_scope() as s:
        copied = N.copy_day(s, user_id, previous, day, meal)
    what = C.MEALS[meal] if meal else "anything"
    if not copied:
        st.toast(f"Nothing logged for {what} on {previous:%b %d}.", icon=":material/info:")
        return
    flash(f"Copied {copied} item{'s' if copied != 1 else ''} from {previous:%b %d}.")


def _day_picker(user_id: int) -> dt.date:
    if _DAY not in st.session_state:
        st.session_state[_DAY] = dt.date.today()
    prev_col, date_col, next_col, today_col, copy_col = st.columns(
        [1, 4, 1, 2, 2], vertical_alignment="bottom")
    prev_col.button(":material/chevron_left:", help="Previous day", on_click=_shift_day,
                    args=(-1,), width="stretch")
    date_col.date_input("Day", key=_DAY, label_visibility="collapsed", format="MM/DD/YYYY")
    next_col.button(":material/chevron_right:", help="Next day", on_click=_shift_day,
                    args=(1,), width="stretch")
    day = st.session_state[_DAY]
    today_col.button("Today", on_click=_go_today, width="stretch",
                     disabled=day == dt.date.today())
    with copy_col.popover("Copy day", icon=":material/content_copy:", width="stretch"):
        previous = day - dt.timedelta(days=1)
        st.caption(f"Add everything you logged on {previous:%a, %b %d} to this day.")
        with session_scope() as s:
            already = sum(len(e) for e in N.list_day(s, user_id, day).values())
        if already:
            st.warning(f"This day already has {already} item{'s' if already != 1 else ''}. "
                       "Copying adds to them.", icon=":material/warning:")
        if st.button("Copy all meals", key="nutri_copy_day", type="primary", width="stretch"):
            _copy_previous_day(user_id, day)
    return day


def _summary_row(eaten: N.Macros, profile) -> None:
    target = profile.calorie_target
    cols = st.columns(4)
    with cols[0]:
        stat_card("Eaten", f"{eaten.kcal:,.0f}", caption="kcal")
    with cols[1]:
        stat_card("Target", f"{target:,}" if target else "—", caption="kcal / day")
    with cols[2]:
        if target:
            left = target - eaten.kcal
            stat_card("Remaining" if left >= 0 else "Over", f"{abs(left):,.0f}", caption="kcal")
        else:
            stat_card("Remaining", "—", caption="Set a calorie target")
    with cols[3]:
        goal = profile.protein_target_g
        stat_card("Protein", f"{eaten.protein_g:.0f} g",
                  caption=f"of {goal:.0f} g target" if goal else "No target yet")


def _meal_section(user_id: int, day: dt.date, meal: str, entries: list[FoodLog]) -> None:
    subtotal = N.totals(entries)
    caption = (f"{subtotal.kcal:,.0f} kcal · "
               f"{macro_text(subtotal.protein_g, subtotal.carbs_g, subtotal.fat_g)}"
               if entries else None)
    with section(C.MEALS[meal], caption):
        for e in entries:
            amount = e.serving_label or ("Quick add" if N.is_quick_add(e) else f"{e.quantity_g:g} g")
            estimate = " · estimate" if e.is_estimate else ""
            action = entry_row(e.name, key=f"nutri_del_{e.id}", editable=True,
                               subtitle=f"{amount} · {macro_text(e.protein_g, e.carbs_g, e.fat_g)}"
                                        f"{estimate}",
                               value=f"**{e.kcal:,.0f}** kcal")
            if action == "edit":
                _open_edit(e.id)
            elif action == "delete":
                with session_scope() as s:
                    N.delete_entry(s, user_id, e.id)
                flash(f"Removed {e.name}.")
        if not entries:
            st.caption("Nothing logged yet.")
        with st.container(horizontal=True, vertical_alignment="center"):
            st.button("Add food", key=f"nutri_add_{meal}", icon=":material/add:",
                      type="tertiary", on_click=_open_add_food, args=(meal,))
            st.button("Quick add", key=f"nutri_quick_{meal}", icon=":material/bolt:",
                      type="tertiary", on_click=_open_quick_add, args=(meal,))
            with st.popover("More", icon=":material/more_horiz:", type="tertiary"):
                _meal_menu(user_id, day, meal, entries)


def _meal_menu(user_id: int, day: dt.date, meal: str, entries: list[FoodLog]) -> None:
    label = C.MEALS[meal]
    previous = day - dt.timedelta(days=1)
    if st.button(f"Copy {label} from {previous:%b %d}", key=f"nutri_copy_{meal}",
                 icon=":material/content_copy:", width="stretch"):
        _copy_previous_day(user_id, day, meal)
    if not any(e.food_id is not None for e in entries):
        st.caption("Log some foods here to save them as a meal.")
        return
    st.divider()
    name = st.text_input("Save as meal", key=f"nutri_save_name_{meal}",
                         placeholder=f"e.g. My usual {label.lower()}").strip()
    existing = None
    if name:
        with session_scope() as s:
            found = N.find_saved_meal(s, user_id, name)
            existing = found.name if found else None
    if existing:
        st.caption(f"You already have a meal called “{existing}”. Saving replaces its foods "
                   "with these.")
    if st.button(f"Replace “{existing}”" if existing else "Save meal",
                 key=f"nutri_save_{meal}", icon=":material/bookmark_add:", width="stretch"):
        if not name:
            st.warning("Give the meal a name.")
            return
        with session_scope() as s:
            N.save_meal_from_day(s, user_id, day, meal, name, replace=True)
        skipped = sum(N.is_quick_add(e) for e in entries)
        note = f" ({skipped} quick-add item{'s' if skipped != 1 else ''} skipped)" if skipped else ""
        flash(f"{'Updated' if existing else 'Saved'} “{existing or name}”{note}.")


def _progress(label: str, value: float, target: float | None, unit: str) -> None:
    if not target:
        st.caption(f"{label}: {value:,.0f} {unit} (no target)")
        return
    over = value > target
    text = f"{label}: {value:,.0f} / {target:,.0f} {unit}" + (" · over" if over else "")
    st.progress(min(value / target, 1.0), text=text)


def _day_summary(eaten: N.Macros, profile, profile_page: StreamlitPage) -> None:
    with section("Day summary"):
        if eaten.kcal > 0:
            macro_ring(eaten.protein_g, eaten.carbs_g, eaten.fat_g,
                       center_label=f"{eaten.kcal:,.0f}<br>kcal")
        _progress("Calories", eaten.kcal, profile.calorie_target, "kcal")
        _progress("Protein", eaten.protein_g, profile.protein_target_g, "g")
        _progress("Carbs", eaten.carbs_g, profile.carbs_target_g, "g")
        _progress("Fat", eaten.fat_g, profile.fat_target_g, "g")
        if not profile.calorie_target:
            st.page_link(profile_page, label="Set your targets", icon=":material/flag:")


def _diary_tab(user_id: int, profile_page: StreamlitPage) -> None:
    day = _day_picker(user_id)
    with session_scope() as s:
        by_meal = N.list_day(s, user_id, day)
        profile = P.get_profile(s, user_id)
    eaten = N.totals(e for entries in by_meal.values() for e in entries)

    _summary_row(eaten, profile)
    meals_col, summary_col = st.columns([3, 2], gap="large")
    with meals_col:
        for meal, entries in by_meal.items():
            _meal_section(user_id, day, meal, entries)
    with summary_col:
        _day_summary(eaten, profile, profile_page)
    _show_open_dialog(user_id, day)


def render_nutrition_page(profile_page: StreamlitPage) -> None:
    st.title("Nutrition")
    show_flash()
    user_id = st.session_state.user_id

    diary, analytics, my_foods = st.tabs(["Diary", "Analytics", "My foods"])
    with diary:
        _diary_tab(user_id, profile_page)
    with analytics:
        render_analytics(user_id)
    with my_foods:
        render_my_foods(user_id)
