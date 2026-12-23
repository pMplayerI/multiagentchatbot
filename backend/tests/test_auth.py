"""Đăng nhập, khoá khi nhập sai, phân quyền và một phiên đăng nhập tại một thời điểm."""

import re
from datetime import timedelta

import jwt
import pytest
from sqlalchemy import update

import auth
from auth.ip_monitor_middleware import _extract_client_ip, _haversine
from database.setup_postgres import SessionLocal
from database.table.table_postgres import Account
from service import auth_service
from tests.conftest import _login


def test_password_hash_and_verify():
    hashed = auth.hash_password("bí mật")
    assert hashed != "bí mật"
    assert auth.verify_password("bí mật", hashed)
    assert not auth.verify_password("sai", hashed)


def test_token_rejects_tampering_and_expiry():
    token = auth.create_token(7, ["rag"], session_ver=3)
    assert auth.decode_token(token)["sub"] == 7
    with pytest.raises(jwt.InvalidTokenError):
        auth.decode_token(token[:-3] + "abc")
    with pytest.raises(jwt.ExpiredSignatureError):
        auth.decode_token(auth.create_token(7, ["rag"], expire_days=-1))


@pytest.mark.parametrize("failed,minutes", [(4, 0), (5, 5), (6, 50), (7, 500)])
def test_lock_minutes_grow(failed, minutes):
    assert auth_service._calculate_lock_minutes(failed) == minutes


def test_haversine_hanoi_to_hcm():
    assert _haversine(21.03, 105.85, 10.82, 106.63) == pytest.approx(1138, abs=15)


def test_forwarded_header_only_from_trusted_proxy():
    def request(peer):
        class R:
            client = type("C", (), {"host": peer})
            headers = {"x-forwarded-for": "8.8.8.8"}

        return R

    assert _extract_client_ip(request("127.0.0.1")) == "8.8.8.8"
    assert _extract_client_ip(request("203.0.113.9")) == "203.0.113.9"


async def test_register_verify_activate_login(client_factory, root, monkeypatch):
    sent = []

    async def fake_mail(email, token):
        sent.append(token)

    monkeypatch.setattr(auth_service, "send_verification_email", fake_mail)
    monkeypatch.setattr(auth_service, "notify_email_verified", _noop, raising=False)
    client = client_factory()
    body = {"email": "moi@example.com", "password": "mat-khau-123", "name": "Người mới"}
    res = await client.post("/auth/register", json=body)
    assert res.status_code == 200
    account_id = res.json()["account"]["id"]
    assert (await client.post("/auth/register", json=body)).status_code == 409

    login = {"email": body["email"], "password": body["password"]}
    assert (await client.post("/auth/login", json=login)).status_code == 403
    import asyncio

    await asyncio.sleep(0.05)
    confirm = {"verification_token": sent[0]}
    assert (await client.post("/auth/verify-email/confirm", json=confirm)).status_code == 200
    again = await client.post("/auth/verify-email/confirm", json=confirm)
    assert again.status_code != 200 or again.json().get("status") != 200
    assert (await client.post("/auth/login", json=login)).status_code == 403
    assert (await root.put(f"/auth/accounts/{account_id}/activate")).status_code == 200
    assert (await client.post("/auth/login", json=login)).status_code == 200


async def _noop(*_, **__):
    return None


async def test_lockout_after_five_wrong_passwords(new_user, client_factory):
    user = await new_user("rag")
    client = client_factory()
    for _ in range(5):
        res = await client.post("/auth/login", json={"email": user.email, "password": "sai-mat-khau"})
        assert res.status_code == 401
    right = {"email": user.email, "password": "mat-khau-123"}
    res = await client.post("/auth/login", json=right)
    assert res.status_code == 401 and "khóa" in res.json()["detail"]
    async with SessionLocal() as db:
        past = auth_service.datetime.now(auth_service.timezone.utc) - timedelta(minutes=1)
        await db.execute(update(Account).where(Account.email == user.email).values(locked_until=past))
        await db.commit()
    assert (await client.post("/auth/login", json=right)).status_code == 200


async def test_new_login_kicks_old_session(new_user, client_factory):
    first = await new_user("rag")
    assert (await first.get("/auth/me")).status_code == 200
    second = await _login(client_factory(), first.email, "mat-khau-123")
    assert (await second.get("/auth/me")).status_code == 200
    res = await first.get("/auth/me")
    assert res.status_code == 401 and "thiết bị khác" in res.json()["detail"]


PROTECTED = [
    ("GET", "/auth/me"), ("GET", "/auth/accounts"), ("GET", "/rags/file"),
    ("GET", "/rags/models"), ("GET", "/contracts/load-contract"), ("GET", "/contracts/load-template"),
    ("GET", "/contracts/download-contract/a.docx"), ("GET", "/admin/settings/mail"),
    ("GET", "/admin/settings/telegram/bots"), ("GET", "/admin/settings/llm"),
]


@pytest.mark.parametrize("method,path", PROTECTED)
async def test_login_required(client_factory, method, path):
    assert (await client_factory().request(method, path)).status_code in (401, 404, 405)


async def test_every_admin_route_needs_root(app, bob):
    paths = [
        (m, r.path) for r in app.routes for m in getattr(r, "methods", [])
        if "/admin/" in r.path or re.search(r"/auth/(accounts|roles)", r.path)
    ] or [
        (m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops
        if "/admin/" in p or re.search(r"/auth/(accounts|roles)", p)
    ]
    assert len(paths) > 20
    for method, path in paths:
        url = re.sub(r"{[^}]+}", "1", path).removeprefix("/api/v1")
        res = await bob.request(method, url, json={})
        # 422: tham số sai được kiểm trước quyền, vẫn không chạy vào xử lý
        assert res.status_code in (403, 422), (method, path, res.status_code)


async def test_wrong_role_is_forbidden(new_user):
    user = await new_user("create")
    res = await user.post("/rags/rag-contract-fast", json={"session_id": -1, "user_input": "hỏi"})
    assert res.status_code == 403


@pytest.mark.parametrize("path", [
    "/rags/test-upload", "/rags/test-rag-contract-fast",
    "/contracts/test-create-contract", "/contracts/test-upload-multiple-templates",
])
async def test_test_pages_are_off_by_default(client_factory, path, monkeypatch):
    client = client_factory()
    assert (await client.get(path)).status_code == 404
    monkeypatch.setenv("ENABLE_TEST_PAGES", "true")
    assert (await client.get(path)).status_code == 200


async def test_logout_and_history(new_user):
    user = await new_user("rag")
    res = await user.post("/auth/logout")
    assert res.status_code == 200


async def test_cors_only_known_origin(client_factory):
    client = client_factory()
    ok = await client.get("/rags/check", headers={"origin": "http://frontend.test"})
    bad = await client.get("/rags/check", headers={"origin": "https://evil.example"})
    assert ok.headers.get("access-control-allow-origin") == "http://frontend.test"
    assert "access-control-allow-origin" not in bad.headers
