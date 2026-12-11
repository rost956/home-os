from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.ai.client import FakeAIClient
from app.ai.dependencies import get_ai_client
from app.ai.errors import AITimeoutError, AIUnavailableError
from app.ai.permissions import get_or_create_ai_user_settings
from app.ai.recipes import analyze_recipe_text, select_deterministic_recipe_tool
from app.ai.schemas import AICompletionResponse
from app.ai.tools.recipes import RecipeToolCall, RecipeToolName, execute_recipe_tool
from app.main import app
from app.models import AIAction, MenuItem, Recipe, RecipeCookingTimer

TODAY = date(2026, 9, 6)


def enable_recipes(db, user) -> None:
    settings = get_or_create_ai_user_settings(db, user.id)
    settings.enabled = True
    settings.allow_recipes = True
    db.commit()


def add_recipe(
    db,
    user,
    title: str,
    ingredients: str,
    *,
    cook_time: int | None = 30,
    cost: str | None = "300",
    servings: str | None = "2",
    tags: str | None = None,
    favorite: bool = False,
) -> Recipe:
    recipe = Recipe(
        owner_id=user.id,
        title=title,
        ingredients=ingredients,
        cook_time_minutes=cook_time,
        cost=Decimal(cost) if cost is not None else None,
        servings=Decimal(servings) if servings is not None else None,
        tags=tags,
        is_favorite=favorite,
        steps="Cook it",
    )
    db.add(recipe)
    db.flush()
    return recipe


def ask_with_fake(client, fake: FakeAIClient, question: str):
    app.dependency_overrides[get_ai_client] = lambda: fake
    try:
        return client.post("/api/ai/recipes/questions", json={"question": question})
    finally:
        app.dependency_overrides.pop(get_ai_client, None)


def answer(text: str = "Ready", recipe_ids: list[int] | None = None) -> AICompletionResponse:
    return AICompletionResponse(content=json.dumps({"answer": text, "recipe_ids": recipe_ids or []}))


def recipe_titles(result) -> list[str]:
    return [item.title for item in result.data.candidates]


@pytest.mark.parametrize(
    ("question", "expected_tool", "expected_arguments"),
    [
        ("Что приготовить завтра?", RecipeToolName.RECOMMEND, {"limit": 5}),
        ("Хочу что-нибудь с курицей", RecipeToolName.SEARCH, {"ingredient": "куриц"}),
        ("Что есть максимум на 40 минут?", RecipeToolName.SEARCH, {"max_cook_time": 40}),
        ("Что-нибудь недорогое", RecipeToolName.RECOMMEND, {"sort_by": "cost", "limit": 5}),
        ("Что мы давно не готовили?", RecipeToolName.RECOMMEND, {"sort_by": "last_cooked", "limit": 5}),
        ("Подбери рецепт на ужин", RecipeToolName.RECOMMEND, {"limit": 5}),
        ("Найди рецепт без рыбы", RecipeToolName.SEARCH, {"exclude_ingredient": "рыб"}),
        ("Что есть на 4 порции?", RecipeToolName.SEARCH, {"min_servings": Decimal("4")}),
    ],
)
def test_common_recipe_questions_use_deterministic_read_tools(question, expected_tool, expected_arguments):
    call = select_deterministic_recipe_tool(question)

    assert call is not None
    assert call.tool == expected_tool
    assert call.arguments == expected_arguments


@pytest.mark.parametrize(
    ("question", "expected_arguments"),
    [
        ("Найди суп без лука, до 45 минут", {"query": "суп", "exclude_ingredient": "лук", "max_cook_time": 45}),
        ("ужин без курицы до 30 минут", {"exclude_ingredient": "куриц", "max_cook_time": 30}),
        ("что-нибудь с фаршем без сыра", {"ingredient": "фарш", "exclude_ingredient": "сыр"}),
        ("Что можно приготовить из картошки и грибов?", {"include_ingredients": ["картошк", "гриб"]}),
    ],
)
def test_recipe_constraints_survive_preprocessing(question: str, expected_arguments: dict[str, object]):
    analysis = analyze_recipe_text(question)

    assert analysis.arguments == expected_arguments
    assert not set(analysis.arguments).intersection({"user_id", "recipe_id"})


def test_russian_recipe_search_and_exclusions_ignore_case(db, make_user):
    user = make_user("recipe-cyrillic")
    wanted = add_recipe(db, user, "Плов", "Курица, Рис")
    add_recipe(db, user, "Суп", "Рис, РЫБА")

    call = RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"ingredient": "рис", "exclude_ingredient": "рыб"})
    result = execute_recipe_tool(db, user, call, today=TODAY)

    assert [item.recipe_id for item in result.data.candidates] == [wanted.id]


def test_recipe_search_normalizes_yo_and_treats_wildcards_literally(db, make_user):
    user = make_user("recipe-yo")
    add_recipe(db, user, "Салат", "Свёкла, сметана 15%")
    add_recipe(db, user, "Пюре", "Свекла, 15 грамм масла")
    call = RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"ingredient": "свекл", "query": "15%"})

    assert recipe_titles(execute_recipe_tool(db, user, call, today=TODAY)) == ["Салат"]


def test_multiple_include_and_exclude_constraints_are_applied_by_owner_scoped_query(db, make_user):
    user = make_user("recipe-multiple-constraints")
    wanted = add_recipe(db, user, "Wanted", "картошка, грибы, зелень")
    add_recipe(db, user, "Cheesy", "картошка, грибы, сыр")
    add_recipe(db, user, "Missing mushroom", "картошка, зелень")
    db.commit()

    result = execute_recipe_tool(
        db,
        user,
        RecipeToolCall(
            tool=RecipeToolName.SEARCH,
            arguments={
                "include_ingredients": ["картошк", "гриб"],
                "exclude_ingredients": ["сыр", "лук"],
            },
        ),
        today=TODAY,
    )

    assert [candidate.recipe_id for candidate in result.data.candidates] == [wanted.id]


@pytest.mark.parametrize("question", ["Покажи рецепт номер 12", "рецепт 12"])
def test_explicit_recipe_number_routes_to_details(question: str):
    call = select_deterministic_recipe_tool(question)

    assert call == RecipeToolCall(tool=RecipeToolName.DETAILS, arguments={"recipe_id": 12})


def test_explicit_accessible_recipe_id_uses_owner_scoped_details(client, db, make_user, login):
    user = make_user("recipe-explicit-id")
    recipe = Recipe(
        id=12,
        owner_id=user.id,
        title="Recipe twelve",
        ingredients="beans",
        cook_time_minutes=20,
        cost=Decimal("200"),
        servings=Decimal("2"),
        steps="Cook",
    )
    db.add(recipe)
    db.commit()
    enable_recipes(db, user)
    login(user.username)
    fake = FakeAIClient(responses=[answer("Вот сохранённый рецепт.", [12])])

    response = ask_with_fake(client, fake, "Покажи рецепт номер 12")

    assert response.status_code == 200, response.text
    assert response.json()["tool"] == "get_recipe_details"
    assert response.json()["result"]["data"]["recipe"]["recipe_id"] == 12
    assert len(fake.requests) == 1
    assert db.query(AIAction).count() == 0


def test_large_recipe_uses_bounded_context_without_source_url(client, db, make_user, login):
    user = make_user("recipe-long")
    recipe = add_recipe(db, user, "Овощной суп", "морковь, " * 2_000)
    recipe.steps = json.dumps([{"text": "нарезать " * 500}] * 10, ensure_ascii=False)
    recipe.source_url = "https://example.com/private"
    enable_recipes(db, user)
    login(user.username)
    fake = FakeAIClient(responses=[answer("Овощной суп", [recipe.id])])

    response = ask_with_fake(client, fake, f"Покажи рецепт номер {recipe.id}")

    assert response.status_code == 200
    assert sum(len(message.content) for message in fake.requests[0].messages) <= 6_000
    context = fake.requests[0].messages[1].content
    assert "нарезать" in context and "морковь" in context and "…" in context
    assert "https://" not in context
    db.refresh(recipe)
    assert len(recipe.steps) > 20_000


def test_out_of_range_recipe_id_cannot_overflow_sqlite(db, make_user):
    user = make_user("recipe-id-bounds")
    call = select_deterministic_recipe_tool("Покажи рецепт номер 1000000000000000000000")

    assert execute_recipe_tool(db, user, call, today=TODAY).data.found is False


def test_partial_recipe_parse_reaches_llm_with_fixed_negative_constraint(client, db, make_user, login):
    user = make_user("recipe-partial-semantic")
    allowed = add_recipe(db, user, "Fast beans", "фасоль", cook_time=20)
    add_recipe(db, user, "Fish", "рыба", cook_time=15)
    db.commit()
    enable_recipes(db, user)
    login(user.username)
    fake = FakeAIClient(
        responses=[
            AICompletionResponse(content='{"tool":"recommend_recipes","arguments":{"sort_by":"time","limit":5}}'),
            answer("Быстрый вариант.", [allowed.id]),
        ]
    )

    response = ask_with_fake(client, fake, "что-нибудь быстрое без рыбы")

    assert response.status_code == 200, response.text
    assert len(fake.requests) == 2
    selector_context = fake.requests[0].messages[1].content
    assert '"exclude_ingredient":"рыб"' in selector_context
    assert '"unresolved_text":"быстрое"' in selector_context
    result_titles = [item["title"] for item in response.json()["result"]["data"]["candidates"]]
    assert result_titles == ["Fast beans"]


def test_recipe_search_filters_are_deterministic_and_owner_scoped(db, make_user):
    alice = make_user("recipe-filter-alice")
    bob = make_user("recipe-filter-bob")
    add_recipe(db, alice, "Chicken pasta", "chicken, pasta", cook_time=35, cost="380", servings="4", tags="dinner, quick")
    add_recipe(db, alice, "Fish soup", "fish, potato", cook_time=50, cost="250", servings="3", tags="soup")
    add_recipe(db, alice, "Slow stew", "beef", cook_time=120, cost="900", servings="6", tags="dinner")
    add_recipe(db, bob, "Bob secret chicken", "chicken", cook_time=10, cost="10", servings="10", tags="quick")
    db.commit()

    by_title = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"query": "pasta"}), today=TODAY)
    assert recipe_titles(by_title) == ["Chicken pasta"]

    by_ingredient = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"ingredient": "chicken"}), today=TODAY)
    assert recipe_titles(by_ingredient) == ["Chicken pasta"]

    fast = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"max_cook_time": 40}), today=TODAY)
    assert recipe_titles(fast) == ["Chicken pasta"]

    affordable = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"max_cost": "300"}), today=TODAY)
    assert recipe_titles(affordable) == ["Fish soup"]

    portions = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"min_servings": "4"}), today=TODAY)
    assert set(recipe_titles(portions)) == {"Chicken pasta", "Slow stew"}

    tagged = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"tags": ["quick"]}), today=TODAY)
    assert recipe_titles(tagged) == ["Chicken pasta"]

    no_fish = execute_recipe_tool(db, alice, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"exclude_ingredient": "fish"}), today=TODAY)
    assert "Fish soup" not in recipe_titles(no_fish)
    assert "Bob secret chicken" not in recipe_titles(no_fish)


def test_recipe_empty_result_details_and_recent_menu_are_read_only(db, make_user):
    user = make_user("recipe-empty")
    recipe = add_recipe(db, user, "Pasta", "tomato, pasta")
    db.add(MenuItem(owner_id=user.id, recipe_id=recipe.id, plan_date=datetime(2026, 9, 4), meal_name="Dinner"))
    db.commit()
    initial_recipes = db.query(Recipe).count()
    initial_actions = db.query(AIAction).count()

    empty = execute_recipe_tool(db, user, RecipeToolCall(tool=RecipeToolName.SEARCH, arguments={"ingredient": "mango"}), today=TODAY)
    assert empty.data.total_returned == 0
    assert empty.data.candidates == []

    missing = execute_recipe_tool(db, user, RecipeToolCall(tool=RecipeToolName.DETAILS, arguments={"recipe_id": 99999}), today=TODAY)
    assert missing.data.found is False
    assert missing.data.recipe is None

    menu = execute_recipe_tool(db, user, RecipeToolCall(tool=RecipeToolName.RECENT_MENU, arguments={}), today=TODAY)
    assert [(entry.title, entry.plan_date.isoformat()) for entry in menu.data.entries] == [("Pasta", "2026-09-04")]
    assert menu.data.history_kind == "planned_menu"
    assert db.query(Recipe).count() == initial_recipes
    assert db.query(AIAction).count() == initial_actions


def test_recipe_shortlist_is_limited_and_only_real_ids_reach_model(client, db, make_user, login):
    user = make_user("recipe-shortlist")
    recipes = [add_recipe(db, user, f"Recipe {index}", "vegetables") for index in range(12)]
    db.commit()
    enable_recipes(db, user)
    login(user.username)
    fake = FakeAIClient(responses=[answer("Choose one of the returned recipes.")])

    response = ask_with_fake(client, fake, "What should I cook tomorrow?")

    assert response.status_code == 200, response.text
    payload = response.json()
    candidates = payload["result"]["data"]["candidates"]
    assert len(candidates) == 5
    assert {candidate["recipe_id"] for candidate in candidates}.issubset({recipe.id for recipe in recipes})
    assert len(fake.requests) == 1
    explanation_context = fake.requests[0].messages[1].content
    assert "Recipe 0" not in explanation_context
    assert "Recipe 11" in explanation_context


def test_model_cannot_reveal_nonexistent_or_other_owner_recipe(client, db, make_user, login):
    alice = make_user("recipe-owner-alice")
    bob = make_user("recipe-owner-bob")
    secret = add_recipe(db, bob, "Bob secret", "secret ingredient")
    db.commit()
    enable_recipes(db, alice)
    login(alice.username)
    fake = FakeAIClient(
        responses=[
            AICompletionResponse(content=json.dumps({"tool": "get_recipe_details", "arguments": {"recipe_id": secret.id}})),
            answer("There is no accessible saved recipe with that ID."),
        ]
    )

    response = ask_with_fake(client, fake, "Tell me something unusual")

    assert response.status_code == 200
    assert response.json()["result"]["data"] == {"found": False, "recipe": None, "ingredients": None, "steps": None, "source_url": None}
    assert len(fake.requests) == 1
    assert "Bob secret" not in response.text
    assert response.json()["recipe_ids"] == []


def test_empty_shortlist_cannot_produce_invented_recommendations(client, db, make_user, login):
    user = make_user("recipe-none")
    enable_recipes(db, user)
    login(user.username)
    fake = FakeAIClient(responses=[answer("Несуществующее блюдо")])

    response = ask_with_fake(client, fake, "Что приготовить завтра?")

    assert response.status_code == 200
    assert response.json()["recipe_ids"] == []
    assert "Несуществующее блюдо" not in response.text
    assert fake.requests == []


def test_model_cannot_recommend_a_recipe_id_outside_the_tool_result(client, db, make_user, login):
    user = make_user("recipe-invented-id")
    add_recipe(db, user, "Saved recipe", "beans")
    db.commit()
    enable_recipes(db, user)
    login(user.username)

    response = ask_with_fake(client, FakeAIClient(responses=[answer("Try this one.", [99999])]), "What should I cook tomorrow?")

    assert response.status_code == 502


@pytest.mark.parametrize(
    "selector_response",
    [
        "not-json",
        '{"tool":"delete_recipe","arguments":{}}',
        '{"tool":"recipe.create","arguments":{}}',
        '{"tool":"search_recipes","arguments":{"user_id":999}}',
    ],
)
def test_invalid_unknown_and_write_recipe_tools_are_rejected(client, db, make_user, login, selector_response):
    user = make_user(f"recipe-invalid-{abs(hash(selector_response))}")
    add_recipe(db, user, "Existing", "beans")
    db.commit()
    enable_recipes(db, user)
    initial_recipes = db.query(Recipe).count()
    initial_actions = db.query(AIAction).count()
    login(user.username)

    response = ask_with_fake(client, FakeAIClient(responses=[AICompletionResponse(content=selector_response)]), "Tell me something unusual")

    assert response.status_code == 502
    assert db.query(Recipe).count() == initial_recipes
    assert db.query(AIAction).count() == initial_actions


def test_recipe_permission_timeout_unavailable_and_disabled_are_safe(client, db, make_user, login):
    user = make_user("recipe-errors")
    fake = FakeAIClient()
    login(user.username)
    denied = ask_with_fake(client, fake, "Tell me something unusual")
    assert denied.status_code == 403
    assert fake.requests == []

    enable_recipes(db, user)
    timeout = ask_with_fake(client, FakeAIClient(responses=[AITimeoutError("slow")]), "Tell me something unusual")
    unavailable = ask_with_fake(client, FakeAIClient(responses=[AIUnavailableError("offline")]), "Tell me something unusual")
    disabled = client.post("/api/ai/recipes/questions", json={"question": "Tell me something unusual"})

    assert timeout.status_code == 504
    assert unavailable.status_code == 503
    assert disabled.status_code == 503


def test_cooking_timer_history_is_used_without_claiming_menu_is_cooking_history(db, make_user):
    user = make_user("recipe-history")
    older = add_recipe(db, user, "Older", "rice")
    newer = add_recipe(db, user, "Newer", "pasta")
    db.add_all(
        [
            RecipeCookingTimer(owner_id=user.id, recipe_id=older.id, stopped_at=datetime(2026, 8, 1), is_running=False),
            RecipeCookingTimer(owner_id=user.id, recipe_id=newer.id, stopped_at=datetime(2026, 9, 1), is_running=False),
        ]
    )
    db.commit()

    result = execute_recipe_tool(
        db,
        user,
        RecipeToolCall(tool=RecipeToolName.RECOMMEND, arguments={"sort_by": "last_cooked"}),
        today=TODAY,
    )

    assert result.data.cooking_history_available is True
    assert recipe_titles(result) == ["Older", "Newer"]
    assert result.data.candidates[0].last_cooked_at.isoformat() == "2026-08-01T03:00:00+03:00"
