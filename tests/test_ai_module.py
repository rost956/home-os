from dataclasses import replace

from app.config import settings
from app.models import AIModuleState
from app.services import ai_module


def test_only_configured_profile_can_switch_ai_for_everyone(client, db, make_user, login, monkeypatch):
    owner = make_user("owner")
    other = make_user("admin")
    monkeypatch.setattr(ai_module, "settings", replace(settings, ai_admin_user_id=owner.id))
    login(other.username)
    assert "/settings/ai-module" not in client.get("/settings").text
    assert client.post("/settings/ai-module", data={"enabled": "0"}).status_code == 403
    assert db.get(AIModuleState, 1) is None
    client.post("/ai/settings", data={"enabled": "1", "allow_general": "1"})
    login(owner.username)
    assert "/settings/ai-module" in client.get("/settings").text
    assert client.post("/settings/ai-module", data={"enabled": "2"}).status_code == 400
    assert client.post("/settings/ai-module", data={"enabled": "0"}, headers={"origin": "https://wrong.test"}).status_code == 403
    assert client.post("/settings/ai-module", data={"enabled": "0"}).status_code == 200
    assert db.get(AIModuleState, 1).enabled is False
    assert "Включить для всех" in client.get("/settings").text
    login(other.username)
    assert 'href="/ai' not in client.get("/today").text
    for path in ("/ai/settings", "/api/ai/health"):
        assert client.get(path).status_code == 403
    for path in ("/ai/settings", "/ai/actions/abc/confirm", "/ai/expenses/draft", "/api/ai/finance/questions"):
        assert client.post(path, json={}).status_code == 403
    login(owner.username)
    client.post("/settings/ai-module", data={"enabled": "1"})
    login(other.username)
    assert client.get("/ai/settings").status_code == 200
    db.expire_all()
    assert other.ai_settings.enabled and other.ai_settings.allow_general


def test_no_implicit_admin_by_id_or_name(client, make_user, login):
    user = make_user("admin")
    login(user.username)
    assert client.post("/settings/ai-module", data={"enabled": "1"}).status_code == 403
