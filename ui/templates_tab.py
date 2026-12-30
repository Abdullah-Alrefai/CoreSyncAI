"""Templates tab: build and edit reusable routines, e.g. "Push Day"."""

from __future__ import annotations

import streamlit as st

from core.db import session_scope
from core.models import TemplateExercise
from core.services import workouts as W
from ui import exercise_picker as EP
from ui.components import empty_state, entry_row, flash, plural

# Session-state keys
_DIALOG = "template_dialog"  # open dialog: ("pick", template_id), ("targets", item_id), ("delete", template_id)
_OPEN = "template_open"      # id of the template being edited
_PICKER = "template"         # state-key prefix of the exercise picker


def _open_dialog(kind: str, item_id: int) -> None:
    st.session_state[_DIALOG] = (kind, item_id)


def _close_dialog() -> None:
    st.session_state.pop(_DIALOG, None)


def _open_picker(template_id: int) -> None:
    EP.reset(_PICKER)
    _open_dialog("pick", template_id)


def _close_template() -> None:
    st.session_state.pop(_OPEN, None)


def _move(user_id: int, item_id: int, step: int) -> None:
    with session_scope() as s:
        W.move_template_exercise(s, user_id, item_id, step)


def show_template_dialog(user_id: int) -> None:
    match st.session_state.get(_DIALOG):
        case ("pick", template_id):
            _pick_dialog(user_id, template_id)
        case ("targets", item_id):
            _targets_dialog(user_id, item_id)
        case ("delete", template_id):
            _delete_dialog(user_id, template_id)


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------
@st.dialog("Add exercise", width="large", on_dismiss=_close_dialog)
def _pick_dialog(user_id: int, template_id: int) -> None:
    with session_scope() as s:
        template = W.get_template(s, user_id, template_id)
    if template is None:
        st.warning("This template no longer exists.")
        return

    def add(exercise_id: int) -> None:
        with session_scope() as s:
            W.add_template_exercise(s, user_id, template_id, exercise_id, target_sets=3)
        _close_dialog()
        st.rerun()

    EP.render(user_id, _PICKER, {x.exercise_id for x in template.exercises}, add)


@st.dialog("Edit targets", on_dismiss=_close_dialog)
def _targets_dialog(user_id: int, item_id: int) -> None:
    with session_scope() as s:
        item = W.get_template_exercise(s, user_id, item_id)
    if item is None:
        st.warning("This exercise is no longer in the template.")
        return
    st.markdown(f"#### {item.exercise.name}")
    with st.form(f"template_targets_{item_id}", border=False):
        sets_col, reps_col = st.columns(2)
        sets = sets_col.number_input("Sets", min_value=1, value=item.target_sets, step=1)
        reps = reps_col.text_input("Reps", value=item.target_reps or "", max_chars=20,
                                   placeholder="e.g. 8-12")
        saved = st.form_submit_button("Save changes", type="primary", width="stretch")
    if saved:
        with session_scope() as s:
            W.update_template_exercise(s, user_id, item_id, target_sets=sets, target_reps=reps)
        _close_dialog()
        flash("Targets updated.")


@st.dialog("Delete template?", on_dismiss=_close_dialog)
def _delete_dialog(user_id: int, template_id: int) -> None:
    with session_scope() as s:
        template = W.get_template(s, user_id, template_id)
    if template is None:
        st.warning("This template no longer exists.")
        return
    st.write(f"**{template.name}** will be deleted. Workouts you logged with it are kept.")
    cancel, delete = st.columns(2)
    if cancel.button("Cancel", width="stretch"):
        _close_dialog()
        st.rerun()
    if delete.button("Delete", type="primary", icon=":material/delete:", width="stretch",
                     key="template_confirm_delete"):
        with session_scope() as s:
            W.delete_template(s, user_id, template_id)
        _close_template()
        _close_dialog()
        flash(f"Deleted {template.name}.")


# ---------------------------------------------------------------------------
# Tab content
# ---------------------------------------------------------------------------
def _item_row(user_id: int, item: TemplateExercise, first: bool, last: bool) -> None:
    with st.container(border=True, horizontal=True, vertical_alignment="center"):
        target = W.target_text(item) or "No targets"
        st.markdown(f"**{item.exercise.name}**  \n:gray[{target}]", width="stretch")
        st.button(":material/arrow_upward:", key=f"template_up_{item.id}", help="Move up",
                  type="tertiary", disabled=first, on_click=_move, args=(user_id, item.id, -1))
        st.button(":material/arrow_downward:", key=f"template_down_{item.id}", help="Move down",
                  type="tertiary", disabled=last, on_click=_move, args=(user_id, item.id, 1))
        st.button(":material/edit:", key=f"template_edit_{item.id}", help="Edit targets",
                  type="tertiary", on_click=_open_dialog, args=("targets", item.id))
        if st.button(":material/delete:", key=f"template_remove_{item.id}", help="Remove",
                     type="tertiary"):
            with session_scope() as s:
                W.remove_template_exercise(s, user_id, item.id)
            flash(f"Removed {item.exercise.name}.")


def _editor(user_id: int, template) -> None:
    st.button("All templates", icon=":material/arrow_back:", type="tertiary",
              on_click=_close_template)
    with st.form(f"template_rename_{template.id}", border=False):
        name_col, save_col = st.columns([4, 1], vertical_alignment="bottom")
        name = name_col.text_input("Template name", value=template.name, max_chars=100)
        renamed = save_col.form_submit_button("Rename", width="stretch")
    if renamed:
        try:
            with session_scope() as s:
                W.rename_template(s, user_id, template.id, name)
        except ValueError as e:
            st.error(f"{e}.")
        else:
            flash("Template renamed.")

    items = template.exercises
    for i, item in enumerate(items):
        _item_row(user_id, item, first=i == 0, last=i == len(items) - 1)
    if not items:
        empty_state("No exercises yet.", hint="Add the exercises you do in this routine.",
                    icon=":material/fitness_center:")
    st.button("Add exercise", key="template_add_exercise", icon=":material/add:",
              width="stretch", on_click=_open_picker, args=(template.id,))


def render_templates(user_id: int) -> None:
    open_id = st.session_state.get(_OPEN)
    with session_scope() as s:
        template = W.get_template(s, user_id, open_id) if open_id is not None else None
        templates = W.list_templates(s, user_id)
    if template is not None:
        _editor(user_id, template)
        return

    with st.form("template_new", clear_on_submit=True):
        name_col, button_col = st.columns([4, 1], vertical_alignment="bottom")
        name = name_col.text_input("New template", max_chars=100, placeholder="e.g. Push Day")
        created = button_col.form_submit_button("Create", type="primary", width="stretch",
                                                icon=":material/add:")
    if created:
        try:
            with session_scope() as s:
                st.session_state[_OPEN] = W.create_template(s, user_id, name).id
        except ValueError as e:
            st.error(f"{e}.")
        else:
            st.rerun()

    if not templates:
        empty_state("No templates yet.",
                    hint="Create one here, or open a workout and choose Save as template.",
                    icon=":material/list_alt:")
    for t in templates:
        names = ", ".join(x.exercise.name for x in t.exercises)
        action = entry_row(t.name, key=f"template_row_{t.id}", editable=True,
                           subtitle=names or "No exercises yet",
                           value=plural(len(t.exercises), "exercise"))
        if action == "edit":
            st.session_state[_OPEN] = t.id
            st.rerun()
        elif action == "delete":
            _open_dialog("delete", t.id)  # shown at the end of the page
