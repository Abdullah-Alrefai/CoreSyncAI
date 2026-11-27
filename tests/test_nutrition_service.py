import datetime as dt

import pytest

from core.auth import create_user
from core.models import Food, FoodLog
from core.services import nutrition as N

DAY = dt.date(2026, 6, 15)
YESTERDAY = DAY - dt.timedelta(days=1)


@pytest.fixture
def user(session):
    return create_user(session, "tester", "password123")


@pytest.fixture
def other_user(session):
    return create_user(session, "someone", "password123")


@pytest.fixture
def egg(session):
    food = Food(name="Egg, whole, raw", source="usda", external_id="171287",
                kcal_100g=143, protein_100g=12.6, carbs_100g=0.7, fat_100g=9.5,
                sodium_mg_100g=142, servings=[{"label": "1 large egg", "grams": 50}])
    session.add(food)
    session.flush()
    return food


@pytest.fixture
def rice(session):
    food = Food(name="Rice, white, cooked", source="usda", external_id="168878",
                kcal_100g=130, protein_100g=2.7, carbs_100g=28.2, fat_100g=0.3)
    session.add(food)
    session.flush()
    return food


# --- pure calculations ------------------------------------------------------
def test_macros_for_scales_per_100g(egg):
    m = N.macros_for(egg, 150)
    assert m.kcal == pytest.approx(214.5)
    assert m.protein_g == pytest.approx(18.9)
    assert m.sodium_mg == pytest.approx(213)
    assert m.fiber_g is None  # unknown stays unknown


def test_macros_add_keeps_unknown_as_none():
    total = N.Macros(100, 10, fiber_g=None) + N.Macros(50, 5, fiber_g=None)
    assert total.kcal == 150 and total.protein_g == 15 and total.fiber_g is None
    assert (N.Macros(fiber_g=2) + N.Macros()).fiber_g == 2


def test_per_serving_to_per_100g():
    per_100 = N.per_serving_to_per_100g(40, kcal=200, protein_g=10, carbs_g=20, fat_g=8)
    assert per_100["kcal_100g"] == pytest.approx(500)
    assert per_100["protein_100g"] == pytest.approx(25)
    assert per_100["sodium_mg_100g"] is None
    with pytest.raises(ValueError):
        N.per_serving_to_per_100g(0, kcal=100)


def test_grams_from_units(egg):
    assert N.grams_from(150, "g") == 150
    assert N.grams_from(6, "oz") == pytest.approx(170.1, abs=0.1)
    assert N.grams_from(2, "1 large egg", egg.servings) == 100
    assert N.unit_options(egg) == ["1 large egg", "g", "oz"]
    with pytest.raises(ValueError):
        N.grams_from(1, "1 cup", egg.servings)
    with pytest.raises(ValueError):
        N.grams_from(0, "g")


def test_serving_label():
    assert N.serving_label(150, "g") == "150 g"
    assert N.serving_label(1.5, "oz") == "1.5 oz"
    assert N.serving_label(2, "1 large egg") == "2 x 1 large egg"
    assert N.serving_label(1, "1 large egg") == "1 large egg"
    assert N.serving_label(1, "g") == "1 g"


def test_parse_serving_label_round_trips():
    units = ["1 large egg", "1 cup (243 g)", "g", "oz"]
    for amount, unit in [(150, "g"), (1.5, "oz"), (2, "1 large egg"), (0.5, "1 cup (243 g)"),
                         (1, "1 large egg"), (1, "1 cup (243 g)"), (1, "oz")]:
        assert N.parse_serving_label(N.serving_label(amount, unit), units) == (amount, unit)
    assert N.parse_serving_label("2 x 1 slice", units) is None  # unit no longer offered
    assert N.parse_serving_label("lots of g", units) is None
    assert N.parse_serving_label(None, units) is None


def test_custom_serving_label_round_trips():
    assert N.custom_serving_label(" 1  bar ", 40) == "1 bar (40 g)"
    assert N.custom_serving_label("", 30.5) == "1 serving (30.5 g)"
    assert N.custom_serving_label("100 g", 100) == "100 g"
    assert N.split_serving_label("1 bar (40 g)") == "1 bar"
    assert N.split_serving_label("1 serving (30.5 g)") == "1 serving"
    assert N.split_serving_label("100 g") == "100 g"


def test_clean_servings_rejects_bad_rows():
    assert N.clean_servings([{"label": " 1 bar ", "grams": "40"}]) == [{"label": "1 bar", "grams": 40.0}]
    with pytest.raises(ValueError):
        N.clean_servings([{"label": "", "grams": 40}])
    with pytest.raises(ValueError):
        N.clean_servings([{"label": "1 bar", "grams": 0}])


# --- diary ------------------------------------------------------------------
def test_log_food_copies_name_and_macros(session, user, egg):
    entry = N.log_food(session, user.id, DAY, "breakfast", egg.id, 100, "2 x 1 large egg")
    assert entry.name == "Egg, whole, raw"
    assert entry.kcal == pytest.approx(143)
    assert entry.serving_label == "2 x 1 large egg"
    assert not entry.is_estimate


def test_editing_a_food_does_not_rewrite_history(session, user):
    food = N.create_custom_food(session, user.id, "Protein bar", kcal_100g=400, protein_100g=30)
    entry = N.log_food(session, user.id, DAY, "snack", food.id, 50)
    N.update_custom_food(session, user.id, food.id, kcal_100g=500)
    session.refresh(entry)
    assert entry.kcal == pytest.approx(200)


def test_log_food_rejects_bad_input(session, user, other_user, egg):
    with pytest.raises(ValueError):
        N.log_food(session, user.id, DAY, "breakfast", egg.id, 0)
    with pytest.raises(ValueError):
        N.log_food(session, user.id, DAY, "brunch", egg.id, 50)
    private = N.create_custom_food(session, other_user.id, "Secret", kcal_100g=100)
    with pytest.raises(ValueError):
        N.log_food(session, user.id, DAY, "lunch", private.id, 50)


def test_ai_foods_are_flagged_as_estimates(session, user):
    food = Food(name="Latte (estimate)", source="ai", kcal_100g=60)
    session.add(food)
    session.flush()
    assert N.log_food(session, user.id, DAY, "breakfast", food.id, 300).is_estimate


def test_quick_add(session, user):
    entry = N.quick_add(session, user.id, DAY, "dinner", 650, protein_g=40, name=" ")
    assert entry.name == "Quick add" and entry.food_id is None and N.is_quick_add(entry)
    N.update_quick_add(session, user.id, entry.id, kcal=700, protein_g=45, name="Pizza")
    assert (entry.kcal, entry.protein_g, entry.name) == (700, 45, "Pizza")
    with pytest.raises(ValueError):
        N.update_entry(session, user.id, entry.id, quantity_g=100)


def test_update_entry_scales_snapshot_and_moves(session, user, egg):
    entry = N.log_food(session, user.id, DAY, "breakfast", egg.id, 50)
    N.update_entry(session, user.id, entry.id, quantity_g=150, serving_label="3 x 1 large egg",
                   meal="lunch", date=YESTERDAY)
    assert entry.kcal == pytest.approx(214.5)
    assert entry.sodium_mg == pytest.approx(213)
    assert (entry.meal, entry.date, entry.serving_label) == ("lunch", YESTERDAY, "3 x 1 large egg")
    with pytest.raises(ValueError):
        N.update_quick_add(session, user.id, entry.id, kcal=1)


def test_list_day_groups_by_meal_and_totals(session, user, egg, rice):
    N.log_food(session, user.id, DAY, "dinner", rice.id, 200)
    N.log_food(session, user.id, DAY, "breakfast", egg.id, 100)
    N.quick_add(session, user.id, DAY, "snack", 100)
    N.log_food(session, user.id, YESTERDAY, "breakfast", egg.id, 100)  # other day

    day = N.list_day(session, user.id, DAY)
    assert list(day) == ["breakfast", "lunch", "dinner", "snack"]
    assert [len(day[m]) for m in day] == [1, 0, 1, 1]
    assert N.day_totals(session, user.id, DAY).kcal == pytest.approx(143 + 260 + 100)


def test_delete_entry(session, user, egg):
    entry = N.log_food(session, user.id, DAY, "breakfast", egg.id, 50)
    assert N.delete_entry(session, user.id, entry.id)
    assert not N.delete_entry(session, user.id, entry.id)


def test_users_cannot_touch_each_others_entries(session, user, other_user, egg):
    entry = N.log_food(session, user.id, DAY, "breakfast", egg.id, 50)
    assert N.get_entry(session, other_user.id, entry.id) is None
    assert N.update_entry(session, other_user.id, entry.id, meal="lunch") is None
    assert not N.delete_entry(session, other_user.id, entry.id)
    assert N.day_totals(session, other_user.id, DAY).kcal == 0


def test_deleting_a_food_keeps_diary_entries(session, user):
    food = N.create_custom_food(session, user.id, "Cookie", kcal_100g=480)
    entry = N.log_food(session, user.id, DAY, "snack", food.id, 30)
    assert N.delete_custom_food(session, user.id, food.id)
    session.expire_all()
    kept = session.get(FoodLog, entry.id)
    assert kept.food_id is None and kept.kcal == pytest.approx(144)


def test_copy_day_whole_day_and_one_meal(session, user, egg, rice):
    N.log_food(session, user.id, YESTERDAY, "breakfast", egg.id, 100)
    N.log_food(session, user.id, YESTERDAY, "dinner", rice.id, 200)
    N.quick_add(session, user.id, YESTERDAY, "snack", 150)

    assert N.copy_day(session, user.id, YESTERDAY, DAY, meal="breakfast") == 1
    assert N.copy_day(session, user.id, YESTERDAY, DAY) == 3
    day = N.list_day(session, user.id, DAY)
    assert len(day["breakfast"]) == 2 and len(day["snack"]) == 1
    assert N.day_totals(session, user.id, DAY).kcal == pytest.approx(143 * 2 + 260 + 150)
    with pytest.raises(ValueError):
        N.copy_day(session, user.id, YESTERDAY, DAY, meal="brunch")


def test_recent_foods_newest_first_without_repeats(session, user, other_user, egg, rice):
    N.log_food(session, user.id, YESTERDAY, "breakfast", egg.id, 50)
    N.log_food(session, user.id, YESTERDAY, "lunch", rice.id, 100)
    N.log_food(session, user.id, DAY, "breakfast", egg.id, 50)
    N.quick_add(session, user.id, DAY, "snack", 100)
    assert [f.id for f in N.recent_foods(session, user.id)] == [egg.id, rice.id]
    assert N.recent_foods(session, other_user.id) == []


# --- custom foods -----------------------------------------------------------
def test_custom_food_crud(session, user, other_user):
    food = N.create_custom_food(session, user.id, " Overnight oats ", kcal_100g=150, brand=" ",
                                servings=[{"label": "1 jar", "grams": 250}])
    assert (food.name, food.brand, food.source) == ("Overnight oats", None, "custom")
    assert N.list_custom_foods(session, user.id) == [food]
    assert N.list_custom_foods(session, other_user.id) == []

    N.update_custom_food(session, user.id, food.id, name="Oats", protein_100g=6)
    assert (food.name, food.protein_100g) == ("Oats", 6)
    assert N.update_custom_food(session, other_user.id, food.id, name="Mine") is None
    with pytest.raises(ValueError):
        N.update_custom_food(session, user.id, food.id, source="usda")
    with pytest.raises(ValueError):
        N.create_custom_food(session, user.id, "  ", kcal_100g=100)
    assert not N.delete_custom_food(session, other_user.id, food.id)


def test_cannot_edit_shared_database_foods(session, user, egg):
    assert N.update_custom_food(session, user.id, egg.id, kcal_100g=1) is None
    assert not N.delete_custom_food(session, user.id, egg.id)


def test_search_saved_foods(session, user, other_user, egg, rice):
    mine = N.create_custom_food(session, user.id, "Egg white wrap", kcal_100g=200)
    N.create_custom_food(session, other_user.id, "Egg muffin", kcal_100g=250)
    results = N.search_saved_foods(session, user.id, "EGG")
    assert results == [mine, egg]  # custom first, other users' foods hidden
    assert N.search_saved_foods(session, user.id, "rice cooked") == [rice]
    assert N.search_saved_foods(session, user.id, "  ") == []
    assert N.search_saved_foods(session, user.id, "%") == []


# --- saved meals ------------------------------------------------------------
def test_save_meal_from_day_and_log_it(session, user, egg, rice):
    N.log_food(session, user.id, YESTERDAY, "breakfast", egg.id, 100, "2 x 1 large egg")
    N.log_food(session, user.id, YESTERDAY, "breakfast", rice.id, 150)
    N.quick_add(session, user.id, YESTERDAY, "breakfast", 50)  # skipped

    saved = N.save_meal_from_day(session, user.id, YESTERDAY, "breakfast", "Usual breakfast")
    assert [i.food_id for i in saved.items] == [egg.id, rice.id]
    assert N.saved_meal_totals(saved).kcal == pytest.approx(143 + 195)

    logged = N.log_saved_meal(session, user.id, saved.id, DAY, "lunch")
    assert len(logged) == 2 and logged[0].serving_label == "2 x 1 large egg"
    assert N.day_totals(session, user.id, DAY).kcal == pytest.approx(143 + 195)
    assert N.save_meal_from_day(session, user.id, YESTERDAY, "dinner", "Empty") is None


def test_saved_meal_management(session, user, other_user, egg):
    saved = N.create_saved_meal(session, user.id, "Eggs", [(egg.id, 100, None)])
    assert N.list_saved_meals(session, user.id) == [saved]
    assert N.get_saved_meal(session, other_user.id, saved.id) is None
    N.rename_saved_meal(session, user.id, saved.id, "Two eggs")
    assert saved.name == "Two eggs"
    with pytest.raises(ValueError):
        N.rename_saved_meal(session, user.id, saved.id, " ")
    with pytest.raises(ValueError):
        N.log_saved_meal(session, other_user.id, saved.id, DAY, "lunch")
    with pytest.raises(ValueError):
        N.create_saved_meal(session, user.id, " ", [])
    assert N.delete_saved_meal(session, user.id, saved.id)
    assert N.list_saved_meals(session, user.id) == []


def test_saved_meal_summaries(session, user, other_user, egg, rice):
    N.create_saved_meal(session, user.id, "Rice bowl", [(rice.id, 200, None),
                                                        (egg.id, 50, "1 large egg")])
    [summary] = N.saved_meal_summaries(session, user.id)
    assert summary.name == "Rice bowl"
    assert summary.items == [("Rice, white, cooked", "200 g", pytest.approx(260)),
                             ("Egg, whole, raw", "1 large egg", pytest.approx(71.5))]
    assert summary.totals.kcal == pytest.approx(331.5)
    assert N.saved_meal_summaries(session, other_user.id) == []


def test_build_saved_meal_from_scratch(session, user, egg, rice):
    meal = N.create_saved_meal(session, user.id, "Lunch bowl")
    assert meal.items == [] and N.log_saved_meal(session, user.id, meal.id, DAY, "lunch") == []

    first = N.add_saved_meal_item(session, user.id, meal.id, rice.id, 200)
    second = N.add_saved_meal_item(session, user.id, meal.id, egg.id, 100, "2 x 1 large egg")
    assert [(i.food_id, i.position) for i in meal.items] == [(rice.id, 0), (egg.id, 1)]
    assert N.saved_meal_totals(meal).kcal == pytest.approx(260 + 143)

    N.update_saved_meal_item(session, user.id, second.id, 150, "3 x 1 large egg")
    assert (second.quantity_g, second.serving_label) == (150, "3 x 1 large egg")
    assert N.remove_saved_meal_item(session, user.id, first.id)
    session.expire_all()
    assert [i.food_id for i in N.get_saved_meal(session, user.id, meal.id).items] == [egg.id]
    # Adding after a removal still goes to the end.
    third = N.add_saved_meal_item(session, user.id, meal.id, rice.id, 100)
    assert third.position == 2


def test_saved_meal_items_validate_and_stay_private(session, user, other_user, egg):
    meal = N.create_saved_meal(session, user.id, "Eggs", [(egg.id, 100, None)])
    item = meal.items[0]
    with pytest.raises(ValueError):
        N.add_saved_meal_item(session, user.id, meal.id, egg.id, 0)
    with pytest.raises(ValueError):
        N.update_saved_meal_item(session, user.id, item.id, -5)
    with pytest.raises(ValueError):
        N.add_saved_meal_item(session, other_user.id, meal.id, egg.id, 50)
    assert N.update_saved_meal_item(session, other_user.id, item.id, 50) is None
    assert not N.remove_saved_meal_item(session, other_user.id, item.id)
    private = N.create_custom_food(session, other_user.id, "Theirs", kcal_100g=100)
    with pytest.raises(ValueError):
        N.add_saved_meal_item(session, user.id, meal.id, private.id, 50)


def test_save_meal_from_day_can_replace_by_name(session, user, egg, rice):
    N.log_food(session, user.id, YESTERDAY, "breakfast", egg.id, 100)
    first = N.save_meal_from_day(session, user.id, YESTERDAY, "breakfast", "Usual breakfast")

    N.log_food(session, user.id, DAY, "breakfast", rice.id, 150)
    N.log_food(session, user.id, DAY, "breakfast", egg.id, 150)
    again = N.save_meal_from_day(session, user.id, DAY, "breakfast", " usual BREAKFAST ",
                                 replace=True)
    assert again.id == first.id and again.name == "Usual breakfast"
    assert [(i.food_id, i.quantity_g) for i in again.items] == [(rice.id, 150), (egg.id, 150)]
    assert len(N.list_saved_meals(session, user.id)) == 1

    # Without replace, a second meal is created.
    N.save_meal_from_day(session, user.id, DAY, "breakfast", "Usual breakfast")
    assert len(N.list_saved_meals(session, user.id)) == 2
    assert N.find_saved_meal(session, user.id, "nope") is None


def test_deleting_a_custom_food_removes_it_from_saved_meals(session, user, egg):
    bar = N.create_custom_food(session, user.id, "Bar", kcal_100g=400)
    saved = N.create_saved_meal(session, user.id, "Snack", [(egg.id, 50, None), (bar.id, 40, None)])
    N.delete_custom_food(session, user.id, bar.id)
    session.expire_all()
    assert [i.food_id for i in N.get_saved_meal(session, user.id, saved.id).items] == [egg.id]


# --- analytics --------------------------------------------------------------
def test_daily_series_sums_per_day_and_fills_gaps(session, user, egg, rice):
    start = DAY - dt.timedelta(days=2)
    N.log_food(session, user.id, start, "breakfast", egg.id, 100)
    N.log_food(session, user.id, start, "dinner", rice.id, 200)
    N.log_food(session, user.id, DAY, "lunch", rice.id, 100)
    N.log_food(session, user.id, DAY + dt.timedelta(days=1), "lunch", rice.id, 100)  # outside

    series = N.daily_series(session, user.id, start, DAY)
    assert [d.date for d in series] == [start, YESTERDAY, DAY]
    assert [d.entries for d in series] == [2, 0, 1]
    assert series[0].macros.kcal == pytest.approx(403)  # sum of the day, not mean per entry
    assert not series[1].logged and series[1].macros.kcal == 0
    with pytest.raises(ValueError):
        N.daily_series(session, user.id, DAY, start)


def test_averages_skip_days_with_nothing_logged(session, user, egg, rice):
    start = DAY - dt.timedelta(days=2)
    N.log_food(session, user.id, start, "breakfast", egg.id, 100)
    N.log_food(session, user.id, start, "dinner", rice.id, 200)
    N.log_food(session, user.id, DAY, "lunch", rice.id, 100)

    avg = N.averages(N.daily_series(session, user.id, start, DAY))
    assert avg.kcal == pytest.approx((403 + 130) / 2)
    assert N.averages(N.daily_series(session, user.id, DAY + dt.timedelta(days=5),
                                     DAY + dt.timedelta(days=6))) is None


def test_protein_hit_rate():
    series = [N.DayTotals(DAY, N.Macros(protein_g=160), 3),
              N.DayTotals(YESTERDAY, N.Macros(protein_g=120), 2),
              N.DayTotals(YESTERDAY - dt.timedelta(days=1), N.Macros(), 0)]
    assert N.protein_hit_rate(series, 150) == 0.5
    assert N.protein_hit_rate(series, None) is None
    assert N.protein_hit_rate(series[2:], 150) is None
