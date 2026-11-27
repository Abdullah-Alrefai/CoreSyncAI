import json
from pathlib import Path

import httpx
import pytest

from core.models import Food
from core.services import food_search as FS
from core.services import nutrition as N

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _fresh_cache():
    FS.clear_search_cache()
    yield
    FS.clear_search_cache()


def mock_client(handler) -> tuple[httpx.Client, list[httpx.Request]]:
    """A client whose requests go to `handler`; also returns the list of sent requests."""
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(record)), sent


def respond(status: int = 200, payload=None):
    return lambda _request: httpx.Response(status, json=payload)


# --- USDA search ------------------------------------------------------------
def test_search_usda_parses_and_puts_generic_first():
    client, sent = mock_client(respond(payload=_fixture("usda_search.json")))
    results = FS.search_usda("chicken breast", client=client, api_key="KEY")

    body = json.loads(sent[0].content)
    assert sent[0].url.params["api_key"] == "KEY"
    assert body["query"] == "chicken breast" and body["requireAllWords"] is True
    assert "Branded" in body["dataType"] and "SR Legacy" in body["dataType"]

    # The entry without calories is dropped; generic foods come before branded,
    # and the plainest match ("Chicken breast, raw") comes first.
    assert [r.external_id for r in results] == ["2646171", "2705964", "171077", "2646170"]
    sr = _by_id(results, "171077")
    assert (sr.kcal_100g, sr.protein_100g, sr.carbs_100g, sr.sodium_mg_100g) == (120, 22.5, 0, 45)
    assert sr.brand is None and not sr.is_branded and sr.servings == []
    assert sr.data_type == "SR Legacy"


def _by_id(results, external_id):
    return next(r for r in results if r.external_id == external_id)


def test_search_usda_energy_fallback_and_missing_macros():
    client, _ = mock_client(respond(payload=_fixture("usda_search.json")))
    foundation = _by_id(FS.search_usda("chicken breast", client=client, api_key="K"), "2646171")
    assert foundation.kcal_100g == 108  # Atwater energy when 1008 is missing
    assert foundation.carbs_100g == 0 and foundation.fiber_100g is None


def test_search_usda_survey_measures_become_servings():
    client, _ = mock_client(respond(payload=_fixture("usda_search.json")))
    survey = _by_id(FS.search_usda("chicken breast", client=client, api_key="K"), "2705964")
    assert survey.servings == [{"label": "1 cup, diced (135 g)", "grams": 135},
                               {"label": "1 oz, boneless (28.35 g)", "grams": 28.35}]


def test_search_usda_branded_fields():
    client, _ = mock_client(respond(payload=_fixture("usda_search.json")))
    branded = FS.search_usda("chicken breast", client=client, api_key="K")[-1]
    assert branded.name == "Chicken breast strips"
    assert branded.brand == "Tyson"
    assert branded.display_name == "Chicken breast strips (Tyson)"
    assert branded.barcode == "0042100005264"  # UPC-A stored as 13 digits
    assert branded.servings == [{"label": "3 oz (84 g)", "grams": 84}]


@pytest.mark.parametrize("kind,expected", [("generic", {"Foundation", "SR Legacy", "Survey (FNDDS)"}),
                                           ("branded", {"Branded"})])
def test_search_usda_kind_filter(kind, expected):
    client, sent = mock_client(respond(payload={"foods": []}))
    assert FS.search_usda("oats", kind, client=client, api_key="K") == []
    assert set(json.loads(sent[0].content)["dataType"]) == expected


def test_search_usda_rejects_bad_kind_and_skips_blank_query():
    client, sent = mock_client(respond(payload={"foods": []}))
    with pytest.raises(ValueError):
        FS.search_usda("oats", "frozen", client=client)
    assert FS.search_usda("   ", client=client) == [] and sent == []


def test_search_usda_repeated_query_uses_cache():
    client, sent = mock_client(respond(payload=_fixture("usda_search.json")))
    first = FS.search_usda("Chicken  Breast", client=client, api_key="K")
    second = FS.search_usda("chicken breast", client=client, api_key="K")
    assert first == second and len(sent) == 1


@pytest.mark.parametrize("status,message", [(429, "limit reached"), (403, "key was rejected"),
                                            (500, r"error \(500\)")])
def test_search_usda_http_errors(status, message):
    client, _ = mock_client(respond(status, {"error": "x"}))
    with pytest.raises(FS.FoodSearchError, match=message):
        FS.search_usda("oats", client=client, api_key="K")


def test_search_usda_timeout_and_connection_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def offline(request):
        raise httpx.ConnectError("down", request=request)

    for handler, message in [(timeout, "took too long"), (offline, "Couldn't reach")]:
        client, _ = mock_client(handler)
        with pytest.raises(FS.FoodSearchError, match=message):
            FS.search_usda("oats", client=client, api_key="K")


def test_search_usda_unreadable_answer():
    client, _ = mock_client(lambda r: httpx.Response(200, text="<html>oops</html>"))
    with pytest.raises(FS.FoodSearchError, match="unreadable"):
        FS.search_usda("oats", client=client, api_key="K")


# --- ranking ----------------------------------------------------------------
def _generic(name, data_type="Survey (FNDDS)", branded=False):
    return FS.FoodResult(source="usda", external_id=name, name=name, kcal_100g=100,
                         data_type=data_type, is_branded=branded)


@pytest.mark.parametrize("query,names,best", [
    # Real USDA orderings where the plain food was buried.
    ("chicken breast", ["Lunchmeat, chicken breast, sliced", "Chicken breast tenders, breaded",
                        "Chicken, breast, boneless, skinless, raw"],
     "Chicken, breast, boneless, skinless, raw"),
    ("banana", ["Bananas, dehydrated, or banana powder", "Banana, baked", "Banana, raw"],
     "Banana, raw"),
    ("milk", ["Coconut milk", "Crackers, milk", "Goat milk", "Milk, whole"], "Milk, whole"),
    ("oats", ["Oat milk", "Oil, oat", "Oats, raw"], "Oats, raw"),  # "oats" matches "oat"
    ("white rice", ["Beans and white rice", "Rice, white, cooked"], "Rice, white, cooked"),
])
def test_rank_results_puts_the_plain_food_first(query, names, best):
    ranked = FS.rank_results(query, [_generic(n) for n in names])
    assert ranked[0].name == best


def test_rank_results_keeps_generic_before_branded_and_ties_in_order():
    results = [_generic("Chicken breast", branded=True), _generic("Chicken breast, baked"),
               _generic("Chicken breast, grilled")]
    ranked = FS.rank_results("chicken breast", results)
    assert [r.name for r in ranked] == ["Chicken breast, baked", "Chicken breast, grilled",
                                        "Chicken breast"]


def test_relevance_prefers_reliable_data_types_on_ties():
    assert (FS.relevance("egg", "Egg, whole", "Foundation")
            > FS.relevance("egg", "Egg, whole", "Survey (FNDDS)"))
    assert FS.relevance("", "Egg") == 0


# --- USDA details -----------------------------------------------------------
def test_usda_details_portions_and_nutrients():
    client, sent = mock_client(respond(payload=_fixture("usda_details_egg.json")))
    egg = FS.usda_details(171287, client=client, api_key="K")
    assert sent[0].url.path.endswith("/food/171287")
    assert egg.kcal_100g == 143  # the kcal value, not the kJ one
    assert (egg.protein_100g, egg.sugar_100g, egg.sodium_mg_100g) == (12.6, 0.37, 142)
    assert egg.servings == [{"label": "1 cup (243 g)", "grams": 243},
                            {"label": "1 large (50 g)", "grams": 50},
                            {"label": "1 medium (44 g)", "grams": 44}]


def test_usda_details_not_found():
    client, _ = mock_client(respond(404, {}))
    assert FS.usda_details(1, client=client, api_key="K") is None


def test_kj_only_energy_is_converted():
    item = {"fdcId": 1, "description": "Test", "dataType": "Foundation",
            "foodNutrients": [{"nutrientId": 2047, "unitName": "kJ", "value": 418.4}]}
    assert FS._usda_result(item).kcal_100g == pytest.approx(100)


# --- Open Food Facts --------------------------------------------------------
def test_lookup_barcode_parses_product():
    client, sent = mock_client(respond(payload=_fixture("off_product.json")))
    bar = FS.lookup_barcode("0016000275287", client=client)
    assert sent[0].url.path.endswith("/product/0016000275287.json")
    assert "nutriments" in sent[0].url.params["fields"]
    assert bar.source == "off" and bar.barcode == bar.external_id == "0016000275287"
    assert bar.name == "Nature Valley Crunchy Oats 'n Honey"
    assert bar.brand == "Nature Valley"
    assert (bar.kcal_100g, bar.protein_100g, bar.fiber_100g) == (452, 9.5, 4.8)
    assert bar.sodium_mg_100g == pytest.approx(393)  # grams -> mg
    assert bar.servings == [{"label": "2 bars (42 g)", "grams": 42}]


def test_lookup_barcode_unknown_product():
    for handler in (respond(404, {"status": 0}), respond(200, {"status": 0})):
        client, _ = mock_client(handler)
        assert FS.lookup_barcode("12345678", client=client) is None


def test_lookup_barcode_without_calories_explains():
    payload = {"status": 1, "product": {"product_name": "Mystery snack", "nutriments": {}}}
    client, _ = mock_client(respond(payload=payload))
    with pytest.raises(FS.FoodSearchError, match="no calorie info"):
        FS.lookup_barcode("12345678", client=client)


def test_lookup_barcode_energy_in_kj_only():
    payload = {"status": 1, "product": {"product_name": "Juice",
                                        "nutriments": {"energy_100g": 184}}}
    client, _ = mock_client(respond(payload=payload))
    assert FS.lookup_barcode("12345678", client=client).kcal_100g == pytest.approx(44, abs=0.1)


def test_normalize_barcode():
    assert FS.normalize_barcode(" 0 16000-27528 7 ") == "0016000275287"
    assert FS.normalize_barcode("016000275287") == "0016000275287"  # UPC-A
    assert FS.normalize_barcode("96385074") == "96385074"
    for bad in ("", "1234", "abcdefgh", "123456789012345"):
        with pytest.raises(FS.FoodSearchError):
            FS.normalize_barcode(bad)


# --- local cache ------------------------------------------------------------
def test_get_or_cache_inserts_then_refreshes(session):
    client, _ = mock_client(respond(payload=_fixture("off_product.json")))
    result = FS.lookup_barcode("0016000275287", client=client)

    food = FS.get_or_cache(session, result)
    assert food.id is not None and food.source == "off" and food.created_by_user_id is None
    assert food.servings == [{"label": "2 bars (42 g)", "grams": 42}]

    again = FS.get_or_cache(session, FS.FoodResult(**{**result.__dict__, "kcal_100g": 460}))
    assert again.id == food.id and again.kcal_100g == 460
    assert session.query(Food).count() == 1
    assert FS.find_by_barcode(session, "016000275287") is food  # UPC-A form finds it too


def test_cached_food_is_found_by_local_search_and_loggable(session):
    from core.auth import create_user
    import datetime as dt

    user = create_user(session, "tester", "password123")
    client, _ = mock_client(respond(payload=_fixture("usda_details_egg.json")))
    egg = FS.get_or_cache(session, FS.usda_details(171287, client=client, api_key="K"))

    assert N.search_saved_foods(session, user.id, "egg") == [egg]
    grams = N.grams_from(2, "1 large (50 g)", egg.servings)
    entry = N.log_food(session, user.id, dt.date(2026, 6, 15), "breakfast", egg.id, grams)
    assert entry.kcal == pytest.approx(143)
