"""Workouts: start or continue a workout, log sets, and look back at past ones.

The same logger view is used for the workout in progress and for editing a
finished one. Other tabs: ui/templates_tab.py, ui/cardio_tab.py.
"""

from __future__ import annotations

import datetime as dt

import streamlit as st

from core.db import session_scope
from core.models import Exercise, TemplateExercise, WorkoutSession, WorkoutSet
from core.services import workouts as W
from ui import exercise_picker as EP
from ui.cardio_tab import render_cardio, show_cardio_dialog
from ui.components import empty_state, entry_row, flash, plural, section, show_flash
from ui.templates_tab import render_templates, show_template_dialog

# Session-state keys
_DIALOG = "workout_dialog"    # open dialog: ("pick", workout_id), ("set", id) or ("delete", id)
_EDITING = "workout_editing"  # id of the finished workout being edited
_ADDED = "workout_added"      # {workout_id: [exercise ids]} added, maybe without sets yet
_SKIPPED = "workout_skipped"  # {workout_id: {exercise ids}} template exercises removed this time
_PICKER = "workout"           # state-key prefix of the exercise picker

_HISTORY_LIMIT = 20


def _set_text(s: WorkoutSet) -> str:
    """One set, e.g. "135 lb × 5 @ RPE 8" or "8 reps" without weight."""
    text = f"{s.weight_lb:g} lb × {s.reps}" if s.weight_lb else plural(s.reps, "rep")
    return f"{text} @ RPE {s.rpe:g}" if s.rpe is not None else text


def _totals_text(workout: WorkoutSession) -> tuple[str, str | None]:
    """Working sets and volume, e.g. ("3 sets", "2,835 lb"). No volume if all unweighted."""
    total = W.volume(workout.sets)
    return (plural(len(W.working_sets(workout.sets)), "set"),
            f"{total:,.0f} lb" if total else None)


def _record_text(record: W.PersonalRecord) -> str:
    if record.kind == W.PR_REPS:
        return f"most reps: {record.value:g} (was {record.previous:g})"
    label = "heaviest weight" if record.kind == W.PR_WEIGHT else "estimated 1-rep max"
    digits = "g" if record.kind == W.PR_WEIGHT else ".1f"
    return f"{label}: {record.value:{digits}} lb (was {record.previous:{digits}})"


# ---------------------------------------------------------------------------
# State. The open dialog is remembered so it is shown again on every full
# rerun until it is closed (by saving, or by dismissing it).
# ---------------------------------------------------------------------------
def _open_dialog(kind: str, item_id: int) -> None:
    st.session_state[_DIALOG] = (kind, item_id)


def _close_dialog() -> None:
    st.session_state.pop(_DIALOG, None)


def _open_picker(workout_id: int) -> None:
    EP.reset(_PICKER)
    _open_dialog("pick", workout_id)


def _edit_workout(workout_id: int) -> None:
    st.session_state[_EDITING] = workout_id


def _stop_editing() -> None:
    st.session_state.pop(_EDITING, None)


def _added(workout_id: int) -> list[int]:
    return st.session_state.setdefault(_ADDED, {}).setdefault(workout_id, [])


def _skipped(workout_id: int) -> set[int]:
    return st.session_state.setdefault(_SKIPPED, {}).setdefault(workout_id, set())


def _remove_exercise(workout_id: int, exercise_id: int) -> None:
    if exercise_id in _added(workout_id):
        _added(workout_id).remove(exercise_id)
    _skipped(workout_id).add(exercise_id)


def _forget(workout_id: int) -> None:
    for key in (_ADDED, _SKIPPED):
        st.session_state.get(key, {}).pop(workout_id, None)


def _planned(user_id: int, workout: WorkoutSession) -> dict[int, TemplateExercise]:
    """The template's exercises by exercise id, for a workout in progress."""
    if workout.template_id is None or workout.ended_at is not None:
        return {}
    with session_scope() as s:
        template = W.get_template(s, user_id, workout.template_id)
    return {x.exercise_id: x for x in template.exercises} if template else {}


def _waiting_ids(workout: WorkoutSession, planned: dict[int, TemplateExercise]) -> list[int]:
    """Exercises in the workout without sets yet: from the template, then added ones."""
    logged = {x.exercise_id for x in workout.sets}
    from_template = [i for i in planned if i not in _skipped(workout.id)]
    return [i for i in dict.fromkeys(from_template + _added(workout.id)) if i not in logged]


def _show_open_dialog(user_id: int) -> None:
    match st.session_state.get(_DIALOG):
        case ("pick", workout_id):
            _pick_exercise_dialog(user_id, workout_id)
        case ("set", set_id):
            _edit_set_dialog(user_id, set_id)
        case ("delete", workout_id):
            _delete_workout_dialog(user_id, workout_id)


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------
def _add_exercise(workout_id: int, exercise_id: int) -> None:
    if exercise_id not in _added(workout_id):
        _added(workout_id).append(exercise_id)
    _close_dialog()
    st.rerun()


@st.dialog("Add exercise", width="large", on_dismiss=_close_dialog)
def _pick_exercise_dialog(user_id: int, workout_id: int) -> None:
    with session_scope() as s:
        workout = W.get_workout(s, user_id, workout_id)
    if workout is None:
        st.warning("This workout no longer exists.")
        return
    in_workout = {x.exercise_id for x in workout.sets}
    in_workout.update(_waiting_ids(workout, _planned(user_id, workout)))
    EP.render(user_id, _PICKER, in_workout, lambda i: _add_exercise(workout_id, i))


def _set_inputs(exercise: Exercise, key: str, weight: float | None, reps: int | None,
                rpe: float | None = None, is_warmup: bool = False) -> dict:
    """Inputs for one set. Returns the values as add_set/update_set arguments."""
    bodyweight = exercise.equipment == "bodyweight"
    if weight is None and bodyweight:
        weight = 0.0
    weight_col, reps_col, rpe_col = st.columns(3)
    return {
        "weight_lb": weight_col.number_input(
            "Added weight (lb)" if bodyweight else "Weight (lb)", min_value=0.0, value=weight,
            step=5.0, format="%g", key=f"{key}_weight"),
        "reps": reps_col.number_input("Reps", min_value=1, value=reps, step=1,
                                      key=f"{key}_reps"),
        "rpe": rpe_col.number_input(
            "RPE (optional)", min_value=1.0, max_value=10.0, value=rpe, step=0.5, format="%g",
            key=f"{key}_rpe", help="How hard it felt: 10 = nothing left, 8 = two more reps left."),
        "is_warmup": st.checkbox("Warm-up set", value=is_warmup, key=f"{key}_warmup",
                                 help="Warm-ups don't count toward records or volume."),
    }


def _inputs_ok(values: dict) -> bool:
    if values["weight_lb"] is None or values["reps"] is None:
        st.error("Enter the weight and reps.")
        return False
    return True


@st.dialog("Edit set", on_dismiss=_close_dialog)
def _edit_set_dialog(user_id: int, set_id: int) -> None:
    with session_scope() as s:
        entry = W.get_set(s, user_id, set_id)
        exercise = entry.exercise if entry else None  # loaded while the session is open
    if entry is None:
        st.warning("This set no longer exists.")
        return
    st.markdown(f"#### {exercise.name}")
    with st.form(f"workout_edit_set_{set_id}", border=False):
        values = _set_inputs(exercise, f"workout_edit_{set_id}", entry.weight_lb, entry.reps,
                             entry.rpe, entry.is_warmup)
        saved = st.form_submit_button("Save changes", type="primary", width="stretch")
    if saved and _inputs_ok(values):
        with session_scope() as s:
            W.update_set(s, user_id, set_id, **values)
        _close_dialog()
        flash("Set updated.")


@st.dialog("Delete workout?", on_dismiss=_close_dialog)
def _delete_workout_dialog(user_id: int, workout_id: int) -> None:
    with session_scope() as s:
        workout = W.get_workout(s, user_id, workout_id)
    if workout is None:
        st.warning("This workout no longer exists.")
        return
    st.write(f"**{workout.name}** ({workout.date:%b %d, %Y}) and its "
             f"{plural(len(workout.sets), 'set')} will be deleted. This can't be undone.")
    cancel, delete = st.columns(2)
    if cancel.button("Cancel", width="stretch"):
        _close_dialog()
        st.rerun()
    if delete.button("Delete", type="primary", icon=":material/delete:", width="stretch",
                     key="workout_confirm_delete"):
        with session_scope() as s:
            W.delete_workout(s, user_id, workout_id)
        _forget(workout_id)
        _stop_editing()
        _close_dialog()
        flash(f"Deleted {workout.name}.")


# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------
def _log_set_form(user_id: int, workout_id: int, exercise: Exercise, sets: list[WorkoutSet],
                  last: list[WorkoutSet]) -> None:
    # Start from the set just logged, or else from the first set of last time.
    guess = sets[-1] if sets else (last[0] if last else None)
    # A new key per set, so the inputs pick up fresh starting values.
    key = f"workout_new_{workout_id}_{exercise.id}_{sets[-1].id if sets else 0}"
    with st.form(key, border=False):
        values = _set_inputs(exercise, key, guess.weight_lb if guess else None,
                             guess.reps if guess else None,
                             is_warmup=bool(guess and guess.is_warmup))
        logged = st.form_submit_button(f"Log set {len(sets) + 1}", icon=":material/add:",
                                       type="primary")
    if logged and _inputs_ok(values):
        with session_scope() as s:
            entry = W.add_set(s, user_id, workout_id, exercise.id, **values)
            records = W.records_for_set(s, user_id, entry.id)
        if records:
            flash(f"New record on {exercise.name}! "
                  + "; ".join(_record_text(r) for r in records), ":material/trophy:")
        st.rerun()


def _set_rows(user_id: int, sets: list[WorkoutSet]) -> None:
    for number, s in enumerate(sets, start=1):
        # A horizontal container (not columns) keeps each set on one line on phones.
        with st.container(horizontal=True, vertical_alignment="center"):
            warmup = " :gray[· warm-up]" if s.is_warmup else ""
            st.markdown(f":gray[{number}.] **{_set_text(s)}**{warmup}", width="stretch")
            st.button(":material/edit:", key=f"workout_edit_btn_{s.id}", help="Edit set",
                      type="tertiary", on_click=_open_dialog, args=("set", s.id))
            if st.button(":material/delete:", key=f"workout_del_{s.id}", help="Delete set",
                         type="tertiary"):
                with session_scope() as db:
                    W.delete_set(db, user_id, s.id)
                flash("Set deleted.")


def _exercise_card(user_id: int, workout: WorkoutSession, exercise: Exercise,
                   sets: list[WorkoutSet], target: str | None) -> None:
    with session_scope() as s:
        last = W.last_performance(s, user_id, exercise.id, workout)
    with section(exercise.name, EP.exercise_caption(exercise)):
        if target:
            st.markdown(f":material/flag: Target: {target}")
        if last:
            done = ", ".join(_set_text(x) + (" (warm-up)" if x.is_warmup else "") for x in last)
            st.markdown(f":material/history: Last time ({last[0].session.date:%b %d}): {done}")
        else:
            st.caption("First time logging this exercise.")
        _set_rows(user_id, sets)
        _log_set_form(user_id, workout.id, exercise, sets, last)
        if not sets:
            st.button("Remove exercise", key=f"workout_remove_{exercise.id}", type="tertiary",
                      icon=":material/close:", on_click=_remove_exercise,
                      args=(workout.id, exercise.id))


def _details_popover(user_id: int, workout: WorkoutSession) -> None:
    with st.popover("Details", icon=":material/edit_note:", width="stretch"):
        with st.form(f"workout_details_{workout.id}", border=False):
            name = st.text_input("Name", value=workout.name, max_chars=100)
            date = st.date_input("Date", value=workout.date, max_value="today",
                                 format="MM/DD/YYYY")
            values = {"name": name, "date": date}
            if workout.ended_at is not None:
                values["duration_min"] = st.number_input(
                    "Duration (min)", min_value=0, value=workout.duration_min, step=5)
            values["notes"] = st.text_area("Notes", value=workout.notes or "")
            saved = st.form_submit_button("Save", type="primary", width="stretch")
        if saved:
            if date is None:
                st.error("Choose a date.")
                return
            with session_scope() as s:
                W.update_workout(s, user_id, workout.id, **values)
            flash("Workout updated.")


def _save_template_popover(user_id: int, workout: WorkoutSession) -> None:
    with st.popover("Save as template", icon=":material/bookmark_add:", width="stretch",
                    disabled=not W.working_sets(workout.sets)):
        st.caption("Saves these exercises with their sets and reps, to start from next time.")
        name = st.text_input("Template name", value=workout.name, max_chars=100,
                             key=f"workout_template_name_{workout.id}").strip()
        with session_scope() as s:
            existing = W.find_template(s, user_id, name) if name else None
        if existing:
            st.caption(f"You already have a template called “{existing.name}”. Saving replaces "
                       "its exercises with these.")
        if st.button("Replace template" if existing else "Save template", type="primary",
                     key="workout_save_template", width="stretch", disabled=not name):
            with session_scope() as s:
                W.save_template_from_workout(s, user_id, workout.id, name, replace=True)
            flash(f"{'Updated' if existing else 'Saved'} template “{name}”.")


def _logger(user_id: int, workout: WorkoutSession) -> None:
    in_progress = workout.ended_at is None
    title, actions = st.columns([2, 1], vertical_alignment="center")
    title.subheader(workout.name)
    title.caption(f"{workout.date:%A, %b %d}"
                  + (" · in progress" if in_progress else " · editing a finished workout"))
    with actions.container(horizontal=True):
        _details_popover(user_id, workout)
        _save_template_popover(user_id, workout)
    if workout.notes:
        st.text(workout.notes)

    groups = W.group_by_exercise(workout.sets)
    minutes = W.elapsed_minutes(workout)
    time = f"{minutes} min" if minutes is not None else "—"
    with st.container(horizontal=True):  # wraps to two per row on phones
        for label, value, tip in (
            ("Exercises", str(len(groups)), None),
            ("Working sets", str(len(W.working_sets(workout.sets))), None),
            ("Volume", f"{W.volume(workout.sets):,.0f} lb",
             "Weight × reps, added up over your working sets."),
            ("Time", time, "Updates each time you log something." if in_progress else None),
        ):
            st.metric(label, value, help=tip, border=True)

    planned = _planned(user_id, workout)
    with session_scope() as s:
        waiting = [ex for i in _waiting_ids(workout, planned)
                   if (ex := W.get_exercise(s, user_id, i)) is not None]
    for exercise, sets in groups + [(ex, []) for ex in waiting]:
        item = planned.get(exercise.id)
        _exercise_card(user_id, workout, exercise, sets, W.target_text(item) if item else None)
    if not groups and not waiting:
        empty_state("No exercises yet.", hint="Add your first exercise to start logging sets.",
                    icon=":material/fitness_center:")

    st.button("Add exercise", icon=":material/add:", width="stretch",
              on_click=_open_picker, args=(workout.id,))
    left, right = st.columns(2)
    left.button("Discard workout" if in_progress else "Delete workout",
                icon=":material/delete:", width="stretch", on_click=_open_dialog,
                args=("delete", workout.id))
    if not in_progress:
        right.button("Done", type="primary", icon=":material/check:", width="stretch",
                     on_click=_stop_editing)
    elif right.button("Finish workout", type="primary", icon=":material/check:",
                      width="stretch", disabled=not workout.sets):
        with session_scope() as s:
            W.finish_workout(s, user_id, workout.id)
        _forget(workout.id)
        flash(f"Finished {workout.name}: {', '.join(filter(None, _totals_text(workout)))}.")


# ---------------------------------------------------------------------------
# Start screen
# ---------------------------------------------------------------------------
def _start(user_id: int, date: dt.date, name: str, template_id: int | None,
           timed: bool) -> None:
    try:
        with session_scope() as s:
            W.start_workout(s, user_id, date, name, template_id=template_id, timed=timed)
    except ValueError as e:  # e.g. already started in another browser tab
        flash(f"{e}.", ":material/info:")
    st.rerun()


def _start_card(user_id: int) -> None:
    with session_scope() as s:
        templates = {t.id: t for t in W.list_templates(s, user_id)}
    with section("Start a workout"):
        template_id = None
        if templates:
            template_id = st.selectbox("Template", list(templates), index=None,
                                       key="workout_template", placeholder="Blank workout",
                                       format_func=lambda i: templates[i].name)
        name = st.text_input(
            "Name (optional)", max_chars=100, key="workout_name",
            placeholder=templates[template_id].name if template_id else "e.g. Push Day")
        start, past = st.columns(2)
        if start.button("Start now", type="primary", icon=":material/play_arrow:",
                        width="stretch"):
            _start(user_id, dt.date.today(), name, template_id, timed=True)
        with past.popover("Log a past workout", icon=":material/history:", width="stretch"):
            date = st.date_input("Date", max_value="today", format="MM/DD/YYYY",
                                 key="workout_past_date")
            if st.button("Start logging", width="stretch", disabled=date is None):
                _start(user_id, date, name, template_id, timed=False)


def _history(user_id: int) -> None:
    with session_scope() as s:
        workouts = W.list_workouts(s, user_id, limit=_HISTORY_LIMIT)
    st.subheader("Recent workouts")
    if not workouts:
        empty_state("No workouts yet.", hint="Finished workouts show up here.",
                    icon=":material/fitness_center:")
        return
    for w in workouts:
        duration = f" · {w.duration_min} min" if w.duration_min is not None else ""
        set_count, total = _totals_text(w)
        names = ", ".join(ex.name for ex, _ in W.group_by_exercise(w.sets))
        action = entry_row(
            w.name, key=f"workout_hist_{w.id}", editable=True,
            subtitle=f"{w.date:%a, %b %d, %Y}{duration}" + (f" · {names}" if names else ""),
            value=f"**{set_count}**" + (f" · {total}" if total else ""))
        if action == "edit":
            _edit_workout(w.id)
            st.rerun()
        elif action == "delete":
            _open_dialog("delete", w.id)  # shown below, after the list


def render_workouts_page() -> None:
    st.title("Workouts")
    show_flash()
    user_id = st.session_state.user_id

    log, templates, cardio = st.tabs(["Lifting", "Templates", "Cardio"])
    with log:
        _log_tab(user_id)
    with templates:
        render_templates(user_id)
    with cardio:
        render_cardio(user_id)
    _show_open_dialog(user_id)
    show_template_dialog(user_id)
    show_cardio_dialog(user_id)


def _log_tab(user_id: int) -> None:
    with session_scope() as s:
        editing = st.session_state.get(_EDITING)
        workout = W.get_workout(s, user_id, editing) if editing is not None else None
        workout = workout or W.active_workout(s, user_id)
    if workout is not None:
        _logger(user_id, workout)
    else:
        _start_card(user_id)
        _history(user_id)
