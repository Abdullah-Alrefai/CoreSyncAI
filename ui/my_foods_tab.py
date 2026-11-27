"""My foods tab (on the Nutrition page): custom foods and saved meals."""

from __future__ import annotations

import streamlit as st

from core.db import session_scope
from core.models import Food
from core.services import nutrition as N
from ui import food_picker as FP
from ui.components import empty_state, entry_row, flash, macro_text, section

# Open dialog: ("food", food_id or None for a new one), ("newmeal", None) or
# ("meal", saved_meal_id). Remembered so it is shown again on every full rerun
# until it is closed.
_DIALOG = "myfoods_dialog"
# What the saved-meal editor shows: None (the list), "add", or ("edit", item_id).
_MEAL_MODE = "myfoods_meal_mode"
_PICKER = "mealedit"  # state-key prefix of the editor's food picker


def _close_dialog() -> None:
    st.session_state.pop(_DIALOG, None)


def _done(message: str) -> None:
    _close_dialog()
    flash(message)


def _open(kind: str, item_id: int | None = None) -> None:
    st.session_state[_DIALOG] = (kind, item_id)


def _open_meal(meal_id: int) -> None:
    st.session_state.pop(_MEAL_MODE, None)
    FP.reset(_PICKER)
    _open("meal", meal_id)


def _set_mode(mode) -> None:
    if mode == "add":
        FP.reset(_PICKER)
    st.session_state[_MEAL_MODE] = mode


def _main_serving(food: Food) -> dict:
    return (food.servings or [{"label": "100 g", "grams": 100.0}])[0]


def _per_serving(food: Food) -> tuple[dict, N.Macros]:
    serving = _main_serving(food)
    return serving, N.macros_for(food, serving["grams"])


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


# ---------------------------------------------------------------------------
# Custom food dialog (new or edit)
# ---------------------------------------------------------------------------
@st.dialog("Custom food", width="large", on_dismiss=_close_dialog)
def _food_dialog(user_id: int, food_id: int | None) -> None:
    food = None
    if food_id is not None:
        with session_scope() as s:
            food = N.get_food(s, user_id, food_id)
        if food is None or food.created_by_user_id != user_id:
            _close_dialog()
            st.warning("This food no longer exists.")
            return

    if food is not None:
        serving, per = _per_serving(food)
        serving_name, serving_g = N.split_serving_label(serving["label"]), serving["grams"]
    else:
        per, serving_name, serving_g = N.Macros(kcal=None, protein_g=None, carbs_g=None,
                                               fat_g=None), "1 serving", None

    with st.form("myfoods_food", border=False):
        c1, c2 = st.columns(2)
        name = c1.text_input("Name", value=food.name if food else "",
                             placeholder="e.g. Homemade protein bar")
        brand = c2.text_input("Brand (optional)", value=(food.brand or "") if food else "")
        st.caption("Copy the values from the nutrition label, **per serving**.")
        c1, c2 = st.columns(2)
        serving_name = c1.text_input("Serving", value=serving_name,
                                     placeholder="e.g. 1 bar, 1 cup, 2 slices")
        serving_g = c2.number_input("Serving size (g)", min_value=0.0, value=serving_g,
                                    step=1.0, help="Use 100 g if the label lists values per 100 g.")
        cols = st.columns(4)
        kcal = cols[0].number_input("Calories", min_value=0.0, value=_rounded(per.kcal),
                                    step=5.0, format="%.0f")
        protein = cols[1].number_input("Protein (g)", min_value=0.0,
                                       value=_rounded(per.protein_g), step=1.0)
        carbs = cols[2].number_input("Carbs (g)", min_value=0.0,
                                     value=_rounded(per.carbs_g), step=1.0)
        fat = cols[3].number_input("Fat (g)", min_value=0.0, value=_rounded(per.fat_g), step=1.0)
        cols = st.columns(3)
        fiber = cols[0].number_input("Fiber (g, optional)", min_value=0.0,
                                     value=_rounded(per.fiber_g), step=1.0)
        sugar = cols[1].number_input("Sugar (g, optional)", min_value=0.0,
                                     value=_rounded(per.sugar_g), step=1.0)
        sodium = cols[2].number_input("Sodium (mg, optional)", min_value=0.0,
                                      value=_rounded(per.sodium_mg), step=10.0, format="%.0f")
        saved = st.form_submit_button("Save food", type="primary", width="stretch")

    if not saved:
        return
    if not name.strip():
        st.error("Give the food a name.")
        return
    if not serving_g:
        st.error("Enter the serving size in grams.")
        return
    if kcal is None:
        st.error("Enter the calories per serving.")
        return

    values = N.per_serving_to_per_100g(serving_g, kcal=kcal, protein_g=protein or 0,
                                       carbs_g=carbs or 0, fat_g=fat or 0, fiber_g=fiber,
                                       sugar_g=sugar, sodium_mg=sodium)
    servings = [{"label": N.custom_serving_label(serving_name, serving_g), "grams": serving_g}]
    with session_scope() as s:
        if food is None:
            N.create_custom_food(s, user_id, name, brand=brand, servings=servings, **values)
        else:
            N.update_custom_food(s, user_id, food.id, name=name, brand=brand,
                                 servings=servings, **values)
    _done(f"Saved {name.strip()}." if food is None
          else f"Updated {name.strip()}. Past diary entries keep their old values.")


# ---------------------------------------------------------------------------
# Saved meal dialogs: create (name only), then the editor
# ---------------------------------------------------------------------------
@st.dialog("New saved meal", on_dismiss=_close_dialog)
def _new_meal_dialog(user_id: int) -> None:
    with st.form("myfoods_new_meal", border=False):
        name = st.text_input("Name", placeholder="e.g. My usual breakfast")
        created = st.form_submit_button("Create and add foods", type="primary", width="stretch")
    if not created:
        return
    if not name.strip():
        st.error("Give the meal a name.")
        return
    with session_scope() as s:
        if N.find_saved_meal(s, user_id, name) is not None:
            st.error(f"You already have a meal called “{name.strip()}”.")
            return
        meal_id = N.create_saved_meal(s, user_id, name).id
    _open_meal(meal_id)
    st.rerun()


def _load_meal(user_id: int, meal_id: int):
    """The meal and its items as (item, food, macros), loaded while the session is open."""
    with session_scope() as s:
        meal = N.get_saved_meal(s, user_id, meal_id)
        if meal is None:
            return None, []
        items = [(i, i.food, N.macros_for(i.food, i.quantity_g)) for i in meal.items]
    return meal, items


def _meal_items(user_id: int, items) -> None:
    if not items:
        st.caption("No foods yet. Add the first one below.")
    for item, food, macros in items:
        action = entry_row(N.food_display_name(food), key=f"mealedit_del_{item.id}",
                           editable=True,
                           subtitle=f"{item.serving_label or f'{item.quantity_g:g} g'} · "
                                    f"{macro_text(macros.protein_g, macros.carbs_g, macros.fat_g)}",
                           value=f"**{macros.kcal:,.0f}** kcal")
        if action == "edit":
            _set_mode(("edit", item.id))
            st.rerun()
        elif action == "delete":
            with session_scope() as s:
                N.remove_saved_meal_item(s, user_id, item.id)
            flash(f"Removed {food.name}.")  # the dialog stays open


def _add_item(user_id: int, meal_id: int) -> None:
    food_id = FP.picked(_PICKER)
    if food_id is None:
        search, barcode = st.tabs(["Search", "Barcode"])
        with search:
            FP.search_tab(user_id, _PICKER)
        with barcode:
            FP.barcode_tab(_PICKER)
        st.button("Cancel", key="mealedit_cancel_add", on_click=_set_mode, args=(None,),
                  width="stretch")
        return

    with session_scope() as s:
        food = N.get_food(s, user_id, food_id)
    if food is None:
        FP.clear_pick(_PICKER)
        st.warning("That food is no longer available.")
        return
    st.markdown(f"**{N.food_display_name(food)}**")
    st.caption(FP.food_caption(food))
    amount, unit, grams = FP.amount_picker(food, "mealedit_add")
    if grams:
        FP.macro_preview(N.macros_for(food, grams), grams)
    back, add = st.columns(2)
    back.button("Back to results", icon=":material/arrow_back:", width="stretch",
                on_click=FP.clear_pick, args=(_PICKER,), key="mealedit_back")
    if add.button("Add to meal", type="primary", icon=":material/add:", width="stretch",
                  disabled=not grams, key="mealedit_add_btn"):
        with session_scope() as s:
            N.add_saved_meal_item(s, user_id, meal_id, food.id, grams,
                                  N.serving_label(amount, unit))
        st.session_state[_MEAL_MODE] = None
        flash(f"Added {food.name}.")


def _edit_item(user_id: int, items, item_id: int) -> None:
    found = next(((i, f) for i, f, _ in items if i.id == item_id), None)
    if found is None:
        _set_mode(None)
        st.rerun()
    item, food = found
    st.markdown(f"**{N.food_display_name(food)}**")
    amount, unit, grams = FP.amount_picker(
        food, f"mealedit_item_{item.id}",
        initial=FP.initial_amount(item.serving_label, item.quantity_g, food))
    if grams:
        FP.macro_preview(N.macros_for(food, grams), grams)
    cancel, save = st.columns(2)
    cancel.button("Cancel", key="mealedit_cancel_edit", on_click=_set_mode, args=(None,),
                  width="stretch")
    if save.button("Save amount", type="primary", disabled=not grams, width="stretch",
                   key="mealedit_save_item"):
        with session_scope() as s:
            N.update_saved_meal_item(s, user_id, item.id, grams, N.serving_label(amount, unit))
        st.session_state[_MEAL_MODE] = None
        flash(f"Updated {food.name}.")


@st.dialog("Saved meal", width="large", on_dismiss=_close_dialog)
def _meal_dialog(user_id: int, meal_id: int) -> None:
    meal, items = _load_meal(user_id, meal_id)
    if meal is None:
        _close_dialog()
        st.warning("This meal no longer exists.")
        return

    mode = st.session_state.get(_MEAL_MODE)
    if mode == "add":
        st.markdown(f"#### Add a food to {meal.name}")
        _add_item(user_id, meal.id)
        return
    if isinstance(mode, tuple):
        st.markdown(f"#### Change amount in {meal.name}")
        _edit_item(user_id, items, mode[1])
        return

    with st.form("myfoods_meal", border=False):
        name_col, button_col = st.columns([3, 1], vertical_alignment="bottom")
        name = name_col.text_input("Name", value=meal.name)
        renamed = button_col.form_submit_button("Rename", width="stretch")
    if renamed:
        if not name.strip():
            st.error("Give the meal a name.")
            return
        with session_scope() as s:
            N.rename_saved_meal(s, user_id, meal.id, name)
        flash(f"Renamed to {name.strip()}.")

    _meal_items(user_id, items)
    st.button("Add food", icon=":material/add:", key="mealedit_add_food",
              on_click=_set_mode, args=("add",))
    if items:
        t = N.sum_macros(m for _, _, m in items)
        st.caption(f"Total: {t.kcal:,.0f} kcal · {macro_text(t.protein_g, t.carbs_g, t.fat_g)}")
    if st.button("Done", type="primary", width="stretch", key="mealedit_done"):
        _done(f"Saved {meal.name}.")


# ---------------------------------------------------------------------------
# Tab
# ---------------------------------------------------------------------------
def _custom_foods(user_id: int) -> None:
    with section("Custom foods", "Foods you add yourself, e.g. from a nutrition label. "
                                 "They show up first when you search."):
        st.button("New custom food", icon=":material/add:", type="primary",
                  on_click=_open, args=("food",), key="myfoods_new")
        with session_scope() as s:
            foods = N.list_custom_foods(s, user_id)
        if not foods:
            empty_state("No custom foods yet.", icon=":material/restaurant_menu:",
                        hint="Add a food that isn't in the database, or your own recipe.")
            return
        for food in foods:
            serving, per = _per_serving(food)
            action = entry_row(N.food_display_name(food), key=f"myfoods_del_{food.id}",
                               editable=True,
                               subtitle=f"{serving['label']} · "
                                        f"{macro_text(per.protein_g, per.carbs_g, per.fat_g)}",
                               value=f"**{per.kcal:,.0f}** kcal")
            if action == "edit":
                _open("food", food.id)
            elif action == "delete":
                with session_scope() as s:
                    N.delete_custom_food(s, user_id, food.id)
                flash(f"Deleted {food.name}. Past diary entries are kept.")


def _saved_meals(user_id: int) -> None:
    with section("Saved meals", "Log a whole meal at once: Add food → Saved meals. "
                                "You can also save a meal from the diary (More → Save as meal)."):
        st.button("New saved meal", icon=":material/add:", type="primary",
                  on_click=_open, args=("newmeal",), key="myfoods_new_meal")
        with session_scope() as s:
            meals = N.saved_meal_summaries(s, user_id)
        if not meals:
            empty_state("No saved meals yet.", icon=":material/bookmark:",
                        hint="Great for meals you eat often, like your usual breakfast.")
            return
        for m in meals:
            t = m.totals
            foods = f"{len(m.items)} food{'s' if len(m.items) != 1 else ''}"
            action = entry_row(m.name, key=f"myfoods_meal_del_{m.id}", editable=True,
                               subtitle=f"{foods} · {macro_text(t.protein_g, t.carbs_g, t.fat_g)}",
                               value=f"**{t.kcal:,.0f}** kcal")
            if action == "edit":
                _open_meal(m.id)
            elif action == "delete":
                with session_scope() as s:
                    N.delete_saved_meal(s, user_id, m.id)
                flash(f"Deleted {m.name}.")


def render_my_foods(user_id: int) -> None:
    left, right = st.columns(2, gap="large")
    with left:
        _custom_foods(user_id)
    with right:
        _saved_meals(user_id)

    match st.session_state.get(_DIALOG):
        case ("food", food_id):
            _food_dialog(user_id, food_id)
        case ("newmeal", _):
            _new_meal_dialog(user_id)
        case ("meal", meal_id):
            _meal_dialog(user_id, meal_id)
