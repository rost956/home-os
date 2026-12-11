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
