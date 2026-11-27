"""Reusable food picker: search (custom, recent, saved and USDA foods), barcode
lookup (typed or camera), and the amount/unit inputs with a macro preview.

Used by the diary's Add food dialog and the saved-meal editor. All state keys
start with a prefix, so two pickers never share state.
"""

from __future__ import annotations

import streamlit as st

from core import constants as C
from core.db import session_scope
from core.models import Food
from core.services import food_search as FS
from core.services import nutrition as N
from core.services.barcode import decode_barcode
from ui.components import macro_text

_KINDS = {"All": "all", "Generic": "generic", "Branded": "branded"}
_DEFAULT_AMOUNT = {N.UNIT_G: 100.0, N.UNIT_OZ: 3.0}  # anything else: 1 serving


def _key(prefix: str, name: str) -> str:
    return f"{prefix}_{name}"


# ---------------------------------------------------------------------------
# Picker state
# ---------------------------------------------------------------------------
def reset(prefix: str) -> None:
    """Forget the picked food, search results and inputs (call when opening a picker)."""
    for name in ("pick", "results", "barcode_msg", "q", "code", "cam_on"):
        st.session_state.pop(_key(prefix, name), None)


def picked(prefix: str) -> int | None:
    """The picked food's id, or None."""
    return st.session_state.get(_key(prefix, "pick"))


def clear_pick(prefix: str) -> None:
    st.session_state.pop(_key(prefix, "pick"), None)


def _pick_food(prefix: str, food_id: int) -> None:
    st.session_state[_key(prefix, "pick")] = food_id


def _pick_result(prefix: str, result: FS.FoodResult) -> None:
    """Save an online result locally (with full serving sizes when we can) and pick it."""
    full = None
    if result.source == "usda" and not result.is_branded:
        try:
            full = FS.usda_details(result.external_id)  # generic foods: get "1 cup" etc.
        except FS.FoodSearchError:
            pass  # the search result is still good enough to log by weight
    with session_scope() as s:
        _pick_food(prefix, FS.get_or_cache(s, full or result).id)


# ---------------------------------------------------------------------------
# Captions
# ---------------------------------------------------------------------------
def per_100g_caption(food: Food | FS.FoodResult, source: str) -> str:
    return (f"{food.kcal_100g:.0f} kcal · "
            f"{macro_text(food.protein_100g, food.carbs_100g, food.fat_100g)} per 100 g · {source}")


def food_caption(food: Food) -> str:
    """Custom foods per serving (as they were entered), other foods per 100 g."""
    if food.source == "custom" and food.servings:
        serving = food.servings[0]
        m = N.macros_for(food, serving["grams"])
        return (f"{m.kcal:.0f} kcal · {macro_text(m.protein_g, m.carbs_g, m.fat_g)} "
                f"per {serving['label']} · Custom")
    return per_100g_caption(food, C.FOOD_SOURCES[food.source])


# ---------------------------------------------------------------------------
# Search tab
# ---------------------------------------------------------------------------
def _run_search(prefix: str, user_id: int, query: str, kind: str) -> None:
    error, online = None, []
    try:
        online = FS.search_usda(query, kind)
    except FS.FoodSearchError as e:
        error = str(e)
    with session_scope() as s:
        local = N.search_saved_foods(s, user_id, query, limit=8)
    # Don't list online foods twice if they are already saved locally.
    saved = {(f.source, f.external_id) for f in local}
    online = [r for r in online if (r.source, r.external_id) not in saved]
    st.session_state[_key(prefix, "results")] = {"query": query, "local": local,
                                                 "online": online, "error": error}


def _food_option(title: str, caption: str, key: str, on_click, args) -> None:
    with st.container(border=True):
        text, button = st.columns([5, 1], vertical_alignment="center")
        text.markdown(f"**{title}**")
        text.caption(caption)
        button.button("Select", key=key, on_click=on_click, args=args, width="stretch")


def _local_options(prefix: str, foods: list[Food], group: str) -> None:
    for food in foods:
        _food_option(N.food_display_name(food), food_caption(food),
                     _key(prefix, f"{group}_{food.id}"), _pick_food, (prefix, food.id))


def search_tab(user_id: int, prefix: str) -> None:
    with st.form(_key(prefix, "search"), border=False):
        query = st.text_input("Search foods", key=_key(prefix, "q"),
                              placeholder="e.g. chicken breast, greek yogurt, banana")
        q_col, kind_col = st.columns([1, 1], vertical_alignment="bottom")
        kind = kind_col.segmented_control("Show", list(_KINDS), default="All",
                                          label_visibility="collapsed") or "All"
        searched = q_col.form_submit_button("Search", type="primary", icon=":material/search:",
                                            width="stretch")
    if searched and query.strip():
        with st.spinner("Searching..."):
            _run_search(prefix, user_id, query.strip(), _KINDS[kind])

    results = st.session_state.get(_key(prefix, "results"))
    if results is None:
        # Before searching: the user's custom foods, then recently logged ones.
        with session_scope() as s:
            custom = N.list_custom_foods(s, user_id)
            recent = [f for f in N.recent_foods(s, user_id, limit=10)
                      if f.created_by_user_id is None]
        if custom:
            st.caption("Your custom foods")
            _local_options(prefix, custom, "custom")
        if recent:
            st.caption("Recent foods")
            _local_options(prefix, recent, "recent")
        if not (custom or recent):
            st.caption("Search the USDA food database, or scan a barcode in the next tab.")
        return

    if results["error"]:
        st.warning(results["error"], icon=":material/cloud_off:")
    if results["local"]:
        st.caption("Your foods")
        _local_options(prefix, results["local"], "local")
    if results["online"]:
        st.caption("USDA FoodData Central")
        for i, r in enumerate(results["online"]):
            source = "USDA · " + ("Branded" if r.is_branded else "Generic")
            _food_option(r.display_name, per_100g_caption(r, source), _key(prefix, f"online_{i}"),
                         _pick_result, (prefix, r))
    if not (results["local"] or results["online"] or results["error"]):
        st.info(f"No foods found for “{results['query']}”. Try fewer or different words.")


# ---------------------------------------------------------------------------
# Barcode tab. Lookups run in widget callbacks (before the dialog redraws),
# so a found product shows straight away without an extra rerun.
# ---------------------------------------------------------------------------
def _lookup_barcode(prefix: str, code: str) -> None:
    """Find a product by barcode (saved foods first, then Open Food Facts) and pick it."""
    try:
        with session_scope() as s:
            food = FS.find_by_barcode(s, code)
            if food is None:
                result = FS.lookup_barcode(code)
                if result is None:
                    st.session_state[_key(prefix, "barcode_msg")] = (
                        f"No product found for barcode {code}. "
                        "You can add it as a custom food instead.")
                    return
                food = FS.get_or_cache(s, result)
            _pick_food(prefix, food.id)
    except FS.FoodSearchError as e:
        st.session_state[_key(prefix, "barcode_msg")] = str(e)


def _on_barcode_typed(prefix: str) -> None:
    if code := st.session_state.get(_key(prefix, "code"), "").strip():
        _lookup_barcode(prefix, code)


def _on_photo(prefix: str) -> None:
    photo = st.session_state.get(_key(prefix, "cam"))
    if photo is None:  # photo cleared
        return
    decoded = decode_barcode(photo.getvalue())
    if decoded is None:
        st.session_state[_key(prefix, "barcode_msg")] = (
            "Couldn't read a barcode in that photo. Try again closer, with better light, "
            "or type the number.")
    else:
        _lookup_barcode(prefix, decoded)


def barcode_tab(prefix: str) -> None:
    if message := st.session_state.pop(_key(prefix, "barcode_msg"), None):
        st.warning(message)
    with st.form(_key(prefix, "barcode"), border=False):
        code_col, button_col = st.columns([3, 1], vertical_alignment="bottom")
        code_col.text_input("Barcode number", key=_key(prefix, "code"),
                            placeholder="The digits under the barcode")
        button_col.form_submit_button("Look up", type="primary", width="stretch",
                                      on_click=_on_barcode_typed, args=(prefix,))

    if st.toggle("Scan with camera", key=_key(prefix, "cam_on")):
        st.camera_input("Hold the barcode flat and close to the camera", key=_key(prefix, "cam"),
                        on_change=_on_photo, args=(prefix,))
    st.caption("Packaged foods come from Open Food Facts, a free community database.")


# ---------------------------------------------------------------------------
# Amount
# ---------------------------------------------------------------------------
def amount_picker(food: Food | None, key: str, *, initial: tuple[float, str] | None = None):
    """Amount + unit inputs. Returns (amount, unit, grams or None if the amount is 0)."""
    units = N.unit_options(food) if food is not None else [N.UNIT_G, N.UNIT_OZ]
    start_unit = initial[1] if initial else units[0]
    amount_col, unit_col = st.columns([1, 2])
    unit = unit_col.selectbox("Unit", units, index=units.index(start_unit), key=f"{key}_unit")
    default = (initial[0] if initial and unit == initial[1]
               else _DEFAULT_AMOUNT.get(unit, 1.0))
    # One widget per unit, so switching unit resets to a sensible amount.
    amount = amount_col.number_input("Amount", min_value=0.0, value=float(default),
                                     step=1.0 if unit != N.UNIT_G else 10.0,
                                     key=f"{key}_amount_{unit}")
    grams = N.grams_from(amount, unit, food.servings if food else None) if amount > 0 else None
    return amount, unit, grams


def initial_amount(label: str | None, quantity_g: float, food: Food | None) -> tuple[float, str]:
    """Starting amount/unit for editing something saved with `label` (falls back to grams)."""
    units = N.unit_options(food) if food is not None else [N.UNIT_G, N.UNIT_OZ]
    return N.parse_serving_label(label, units) or (round(quantity_g, 1), N.UNIT_G)


def macro_preview(macros: N.Macros, grams: float) -> None:
    cols = st.columns(4)
    cols[0].metric("Calories", f"{macros.kcal:.0f}")
    cols[1].metric("Protein", f"{macros.protein_g:.1f} g")
    cols[2].metric("Carbs", f"{macros.carbs_g:.1f} g")
    cols[3].metric("Fat", f"{macros.fat_g:.1f} g")
    st.caption(f"= {grams:,.0f} g")
