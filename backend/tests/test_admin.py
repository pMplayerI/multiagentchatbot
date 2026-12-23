"""Cấu hình quản trị: bí mật không bao giờ quay lại qua API, và quy tắc luôn còn một mục active."""

import pytest

from env_utils import require_env
from service import runtime_config_service as rc

MAIL = "/admin/settings/mail"


def test_require_env(monkeypatch):
    monkeypatch.setenv("X_TEST", "  ok ")
    assert require_env("X_TEST") == "ok"
    for bad in ("", "change-me", "CHANGE_ME"):
        monkeypatch.setenv("X_TEST", bad)
        with pytest.raises(RuntimeError, match="X_TEST"):
            require_env("X_TEST")


async def test_mail_password_is_write_only(root):
    body = {
        "host": "smtp.test", "port": 587, "user": "u", "password": "smtp-secret",
        "from_email": "a@example.com", "from_name": "A", "is_active": True,
    }
    created = await root.post(MAIL, json=body)
    assert created.status_code == 200, created.text
    config_id = created.json()["id"]
    assert (await root.put(f"{MAIL}/{config_id}", json={"host": "smtp2.test", "password": ""})).status_code == 200
    listed = await root.get(MAIL)
    assert "smtp-secret" not in created.text + listed.text

    from database.setup_postgres import SessionLocal
    from database.table.table_postgres import MailServerConfig

    async with SessionLocal() as db:
        saved = await db.get(MailServerConfig, config_id)
        assert (saved.password, saved.host) == ("smtp-secret", "smtp2.test")


async def test_llm_key_is_write_only_and_kept_on_edit(root, app):
    path = next(p for p in app.openapi()["paths"] if "/admin/" in p and "llm" in p and "{" not in p)
    path = path.removeprefix("/api/v1")
    created = await root.post(path, json={
        "name": "openai", "provider_type": "openai_compatible", "base_url": "https://llm.example/v1",
        "api_key": "llm-secret", "models": ["m1", "m1", " m2 "],
    })
    assert created.status_code == 200, created.text
    assert created.json()["models"] == ["m1", "m2"]
    pid = created.json()["id"]
    edited = await root.put(f"{path}/{pid}", json={"description": "x", "api_key": ""})
    assert "llm-secret" not in created.text + edited.text + (await root.get(path)).text
    provider = next(p for p in await rc._load_active_providers() if p["id"] == pid)
    assert provider["api_key"] == "llm-secret"
    _, model, meta = await rc.resolve_model_runtime(rc.build_model_selector(pid, "m2"))
    assert (model, meta["provider_name"]) == ("m2", "openai")
    assert (await root.delete(f"{path}/{pid}")).status_code == 200


async def test_telegram_token_is_write_only(root, app):
    path = next(p for p in app.openapi()["paths"] if "telegram" in p and "bot" in p and "{" not in p)
    path = path.removeprefix("/api/v1")
    res = await root.post(path, json={"bot_id": "b", "bot_token": "tele-secret", "is_active": False})
    assert res.status_code == 200, res.text
    assert "tele-secret" not in res.text + (await root.get(path)).text


async def test_prompt_edit_reaches_the_model(root, app, alice, models):
    from tests.conftest import sse

    path = next(p for p in app.openapi()["paths"] if p.endswith("/prompts")).removeprefix("/api/v1")
    prompts = (await root.get(path)).json()
    rag = next(p for p in prompts if p["feature_key"] == "rag_assistant" and p["is_active"])
    old = rag["content"]
    assert (await root.put(f"{path}/{rag['id']}", json={"content": "Luật mới của quản trị."})).status_code == 200
    await sse(alice, "/rags/rag-contract-fast", {"session_id": -1, "user_input": "chào", "query_flow": "fast"})
    assert models.prompts[0][0]["content"] == "Luật mới của quản trị."
    await root.put(f"{path}/{rag['id']}", json={"content": old})
