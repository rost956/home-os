import asyncio
from dataclasses import replace

import httpx
import pytest

from app.ai.client import FakeAIClient, LlamaCppClient
from app.ai.config import get_ai_settings
from app.ai.dependencies import get_ai_client
from app.ai.errors import AITimeoutError, AIUnavailableError
from app.ai.schemas import AICompletionRequest, AICompletionResponse
from app.main import app


@pytest.fixture
def backend():
    config = replace(get_ai_settings(), enabled=True, model="qwen-test", base_url="http://localhost/v1")
    model = FakeAIClient(responses=[AICompletionResponse(content="<test>", finish_reason="length"), AITimeoutError()])
    app.dependency_overrides[get_ai_settings] = lambda: config
    app.dependency_overrides[get_ai_client] = lambda: model
    try:
        yield model
    finally:
        app.dependency_overrides.pop(get_ai_settings)
        app.dependency_overrides.pop(get_ai_client)


def test_assistant_uses_only_granted_context(client, make_user, login, backend):
    url = "/api/ai/general/questions"
    assert client.get("/ai", follow_redirects=False).status_code == 303
    user = make_user("private-name")
    login(user.username)
    assert "Настроить доступ" in client.get("/ai").text
    assert client.post(url, json={"question": "привет"}).status_code == 403
    assert not backend.requests
    client.post("/ai/settings", data={"enabled": "1", "allow_general": "1"})
    page = client.get("/ai")
    assert page.status_code == 200 and "qwen-test" in page.text and 'value="general"' in page.text
    assert 'value="finance"' not in page.text and 'value="recipes"' not in page.text
    assert client.post(url, json={"question": " "}).status_code == 422
    assert client.post(url, json={"question": "!" * 1201}).status_code == 422
    assert client.post(url, json={"question": "?", "role": "system"}).status_code == 422
    response = client.post(url, json={"question": "Что ещё?", "previous": {"question": "Что купить?", "answer": "Рис"}})
    assert response.json() == {"answer": "<test>", "truncated": True}
    assert "no-store" in response.headers["cache-control"]
    messages = backend.requests[0].messages
    assert [item.role for item in messages] == ["system", "user", "assistant", "user"]
    assert all(user.username not in item.content for item in messages)
    assert client.post(url, json={"question": "Список"}).status_code == 504
    client.post("/ai/settings", data={})
    assert client.post(url, json={"question": "Список"}).status_code == 403


def test_llama_slot_shared_and_released_after_cancellation():
    async def exercise():
        started = asyncio.Event()
        config = replace(get_ai_settings(), enabled=True, model="test", base_url="http://localhost/v1", max_concurrency=1)
        request = AICompletionRequest(messages=[{"role": "user", "content": "test"}])

        async def block(_request):
            started.set()
            await asyncio.Event().wait()

        def succeed(_request):
            return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]})

        first = LlamaCppClient(config, httpx.MockTransport(block))
        second = LlamaCppClient(config, httpx.MockTransport(succeed))
        task = asyncio.create_task(first.complete(request))
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(AIUnavailableError, match="busy"):
            await second.complete(request)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await second.complete(request)).content == "done"

    asyncio.run(exercise())


def test_mobile_assistant_renders_only_text_and_verified_sources(client, make_user, login, backend):
    from playwright.sync_api import Error, sync_playwright

    login(make_user("phone-user").username)
    client.post("/ai/settings", data={"enabled": "1", "allow_finance": "1", "allow_recipes": "1"})
    html = client.get("/ai").text
    responses = {
        "finance": {
            "answer": "<script>danger()</script>",
            "tool": "get_finance_summary",
            "result": {"data": {
                "period": {"start": "2026-12-01", "actual_end": "2026-12-11"},
                "income": "1200.00", "expenses": "285.10", "balance": "914.90",
            }},
        },
        "recipes": {
            "answer": "Попробуйте суп",
            "recipe_ids": [7, 23],
            "result": {"data": {"candidates": [{"recipe_id": 7, "title": "Суп из чечевицы"}]}},
        },
    }
    with sync_playwright() as manager:
        try:
            browser = manager.chromium.launch()
        except Error as exc:
            pytest.skip(f"Playwright Chromium unavailable: {exc}")
        try:
            page = browser.new_page(viewport={"width": 320, "height": 740})
            page.set_default_timeout(4000)

            def serve(route):
                path = httpx.URL(route.request.url).path
                if path == "/ai":
                    route.fulfill(content_type="text/html; charset=utf-8", body=html)
                elif path.startswith("/static/"):
                    asset = client.get(path)
                    route.fulfill(content_type=asset.headers["content-type"], body=asset.content)
                elif path.startswith("/api/ai/"):
                    route.fulfill(json=responses[path.split("/")[3]])
                else:
                    route.fulfill(json={})

            page.route("**/*", serve)
            page.goto("http://home.test/ai")
            page.locator("#suggestions button").first.click()
            page.locator("#askAssistant button[type=submit]").click()
            page.wait_for_selector(".assistant-totals")
            assert "285,1" in page.locator(".assistant-totals").inner_text()
            assert "11.12.2026" in page.locator(".assistant-totals").inner_text()
            assert "<script>" in page.locator(".assistant-answer").inner_text()
            assert page.locator("#dialogue script").count() == 0
            page.locator('input[value="recipes"]').click()
            assert not page.locator(".assistant-totals").count()
            page.locator("#suggestions button").first.click()
            page.locator("#askAssistant button[type=submit]").click()
            page.wait_for_selector("#dialogue a")
            assert page.locator("#dialogue a").count() == 1
            assert page.locator("#dialogue a").get_attribute("href") == "/recipes/7"
            assert "Суп из чечевицы" in page.locator("#dialogue a").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        finally:
            browser.close()
