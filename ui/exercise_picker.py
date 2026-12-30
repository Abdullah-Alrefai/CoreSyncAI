"""Reusable exercise picker (search and create tabs) for use inside a dialog.

Used by the workout logger and the template editor. All state keys start with
a prefix, so two pickers never share state.
"""

from __future__ import annotations

from collections.abc import Callable

import streamlit as st

from core import constants as C
from core.db import session_scope
from core.models import Exercise
from core.services import workouts as W

_LIMIT = 30


def reset(prefix: str) -> None:
    """Clear the search and filters (call when opening a picker)."""
    for name in ("q", "muscle", "equipment"):
        st.session_state.pop(f"{prefix}_{name}", None)


def exercise_caption(exercise: Exercise) -> str:
    muscles = [C.MUSCLES[m] for m in (exercise.primary_muscle, *exercise.secondary_muscles)]
    custom = " · Custom" if exercise.is_custom else ""
    return f"{', '.join(muscles)} · {C.EQUIPMENT[exercise.equipment]}{custom}"


def render(user_id: int, prefix: str, used: set[int], on_pick: Callable[[int], None]) -> None:
    """Show the picker. Calls on_pick(exercise_id); exercises in `used` can't be picked."""
    search, create = st.tabs(["Search", "Create"])
    with search:
        _search_tab(user_id, prefix, used, on_pick)
    with create:
        _create_tab(user_id, prefix, on_pick)


def _search_tab(user_id: int, prefix: str, used: set[int],
                on_pick: Callable[[int], None]) -> None:
    query = st.text_input("Search", key=f"{prefix}_q", placeholder="e.g. incline press",
                          icon=":material/search:").strip()
    muscle_col, equipment_col = st.columns(2)
    muscle = muscle_col.selectbox("Muscle", list(C.MUSCLES), index=None, key=f"{prefix}_muscle",
                                  format_func=C.MUSCLES.get, placeholder="Any muscle")
    equipment = equipment_col.selectbox("Equipment", list(C.EQUIPMENT), index=None,
                                        key=f"{prefix}_equipment",
                                        format_func=C.EQUIPMENT.get, placeholder="Any equipment")
    filtered = bool(query or muscle or equipment)
    with session_scope() as s:
        recent = [] if filtered else W.recent_exercises(s, user_id)
        results = recent or W.search_exercises(s, user_id, query, muscle=muscle,
                                               equipment=equipment)
    if not results:
        st.caption("No exercises found. You can add your own in the Create tab.")
        return
    if recent:
        st.caption("Recent exercises. Search or filter to see the rest.")
    for ex in results[:_LIMIT]:
        with st.container(border=True):
            text, button = st.columns([5, 1], vertical_alignment="center")
            text.markdown(f"**{ex.name}**")
            text.caption(exercise_caption(ex))
            if button.button("Added" if ex.id in used else "Add", key=f"{prefix}_pick_{ex.id}",
                             disabled=ex.id in used, width="stretch"):
                on_pick(ex.id)
    if len(results) > _LIMIT:
        st.caption(f"Showing {_LIMIT} of {len(results)}. Search or filter to narrow it down.")


def _create_tab(user_id: int, prefix: str, on_pick: Callable[[int], None]) -> None:
    with st.form(f"{prefix}_create_exercise", border=False):
        name = st.text_input("Name", max_chars=100, placeholder="e.g. Landmine Press")
        primary_col, equipment_col = st.columns(2)
        primary = primary_col.selectbox("Main muscle", list(C.MUSCLES), index=None,
                                        format_func=C.MUSCLES.get)
        equipment = equipment_col.selectbox("Equipment", list(C.EQUIPMENT), index=None,
                                            format_func=C.EQUIPMENT.get)
        secondary = st.multiselect("Other muscles (optional)", list(C.MUSCLES),
                                   format_func=C.MUSCLES.get)
        created = st.form_submit_button("Create and add", type="primary", width="stretch")
    if created:
        if not primary or not equipment:
            st.error("Choose the main muscle and equipment.")
            return
        try:
            with session_scope() as s:
                exercise_id = W.create_custom_exercise(s, user_id, name, primary, equipment,
                                                       secondary).id
        except ValueError as e:
            st.error(f"{e}.")
            return
        on_pick(exercise_id)
