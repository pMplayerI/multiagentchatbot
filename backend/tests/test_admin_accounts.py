"""Quản trị tài khoản, vai trò, thông báo và các cấu hình còn lại."""

import asyncio
import json

from sqlalchemy import select

from database.setup_postgres import SessionLocal
from database.table.table_postgres import Account, AdminNotification, LoginHistory
from service import auth_service


async def test_account_lifecycle(root, new_user):
    user = await new_user("rag")
    uid = user.account_id
    listed = (await root.get("/auth/accounts")).json()
    assert user.email in json.dumps(listed)
    assert (await root.put(f"/auth/accounts/{uid}/roles", json={"account_id": uid, "roles": ["create"]})).status_code == 200
    assert (await root.post(f"/auth/accounts/{uid}/roles", json={"role_name": "rag"})).status_code in (200, 422)
    await root.delete(f"/auth/accounts/{uid}/roles/create")
    assert (await root.put(f"/auth/accounts/{uid}/deactivate")).status_code == 200
    assert (await user.get("/auth/me")).status_code == 401
    assert (await root.delete(f"/auth/accounts/{uid}")).status_code == 200
    async with SessionLocal() as db:
        assert (await db.execute(select(Account).where(Account.id == uid))).scalars().first() is None


async def test_custom_role(root):
    made = await root.post("/auth/roles", json={"name": "kiem-toan", "description": "Chỉ xem"})
    assert made.status_code == 200, made.text
    roles = (await root.get("/auth/roles")).json()
    roles = roles.get("result", roles) if isinstance(roles, dict) else roles
    rid = next(r["id"] for r in roles if r["name"] == "kiem-toan")
    assert (await root.put(f"/auth/roles/{rid}", json={"name": "kiem-toan", "description": "Mới"})).status_code == 200
    assert (await root.delete(f"/auth/roles/{rid}")).status_code == 200


async def test_profile_avatar_and_password(new_user, client_factory):
    user = await new_user("rag")
    res = await user.put("/auth/profile", json={"name": "Tên mới", "phone": "0900000000", "password": "mat-khau-moi-1"})
    assert res.status_code == 200, res.text
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    res = await user.put("/auth/profile/avatar", files={"file": ("a.png", png, "image/png")})
    assert res.status_code == 200, res.text
    assert (await user.get(f"/auth/avatar/{user.account_id}")).content == png
    login = await client_factory().post("/auth/login", json={"email": user.email, "password": "mat-khau-moi-1"})
    assert login.status_code == 200


async def test_forgot_password_needs_the_mailed_link(new_user, client_factory, monkeypatch):
    user, sent = await new_user("rag"), []

    async def fake_mail(email, token):
        sent.append(token)

    monkeypatch.setattr(auth_service, "send_reset_password_email", fake_mail)
    client = client_factory()
    known = await client.post("/auth/forgot-password", json={"email": user.email})
    unknown = await client.post("/auth/forgot-password", json={"email": "khong-co@example.com"})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    await asyncio.sleep(0.05)
    assert len(sent) == 1

    async def login(password):
        return (await client.post("/auth/login", json={"email": user.email, "password": password})).status_code

    async def reset(token, password="mat-khau-moi-2"):
        body = {"reset_token": token, "new_password": password}
        return (await client.post("/auth/reset-password", json=body)).status_code

    assert await login("mat-khau-123") == 200  # chỉ yêu cầu thì mật khẩu cũ chưa đổi
    assert await reset("x" * 64) == 400
    assert await reset(sent[0], "ngan") == 400
    assert await reset(sent[0]) == 200
    assert await reset(sent[0], "mat-khau-moi-3") == 400  # link dùng một lần
    assert await login("mat-khau-123") == 401
    assert await login("mat-khau-moi-2") == 200


async def test_verify_token_cannot_reset_password(new_user, client_factory):
    user = await new_user("rag")
    async with SessionLocal() as db:
        token = await auth_service._issue_email_verification_token(user.account_id, db)
    body = {"reset_token": token, "new_password": "mat-khau-moi-2"}
    assert (await client_factory().post("/auth/reset-password", json=body)).status_code == 400


async def test_heartbeat(root, new_user):
    user = await new_user("rag")
    assert (await user.post("/auth/heartbeat/ping")).status_code == 200
    res = await root.post("/auth/heartbeat/check", json={"user_ids": [user.account_id, 999999]})
    assert res.status_code == 200


async def test_notifications_and_login_history(root, new_user):
    user = await new_user("rag")
    async with SessionLocal() as db:
        notes = [AdminNotification(account_id=user.account_id, alert_type="vpn_detected", severity="high", title=f"t{i}") for i in range(3)]
        db.add_all(notes)
        await db.commit()
        ids = [n.id for n in notes]
        entry = (await db.execute(select(LoginHistory.id).where(LoginHistory.account_id == user.account_id))).scalars().first()
    assert "vpn_detected" in (await root.get("/auth/notifications")).text
    assert (await root.put(f"/auth/notifications/{ids[0]}/read")).status_code == 200
    assert (await root.delete("/auth/notifications/all-read")).status_code == 200
    assert (await root.delete(f"/auth/notifications/{ids[1]}")).status_code == 200
    assert (await root.get("/auth/login-history", params={"account_id": user.account_id})).status_code == 200
    assert (await root.delete(f"/auth/login-history/entry/{entry}")).status_code == 200
    assert (await root.delete(f"/auth/login-history/{user.account_id}")).status_code == 200


async def test_login_from_vpn_is_kicked(root, new_user, app, monkeypatch):
    """Phiên đang dùng mà địa chỉ mạng đổi sang trung tâm dữ liệu thì bị đăng xuất và có cảnh báo."""
    from types import SimpleNamespace

    import httpx

    from auth import ip_monitor_middleware as monitor

    user = await new_user("rag")
    geo = SimpleNamespace(
        asn=1, as_org="Cloud", country="US", city="X", latitude=1.0, longitude=1.0, is_vpn_or_datacenter=True,
    )
    monkeypatch.setattr(monitor.geoip_service, "lookup", lambda ip: geo)
    moved = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("93.184.216.34", 1)),
        base_url="http://localhost/api/v1", headers={"cookie": user.headers["cookie"]},
    )
    assert (await moved.get("/auth/me")).status_code == 401
    assert "vpn_detected" in (await root.get("/auth/notifications")).text
    assert (await user.get("/auth/me")).status_code == 401
    await moved.aclose()


async def test_analytics(root, alice):
    assert (await root.get("/analytics/admin")).json()["users"] > 1
    assert (await alice.get("/analytics/me")).json()["success"]


async def test_web_sources_and_recipients(root):
    base = "/admin/settings/web-sources"
    rule = {"rule_type": "allow", "match_type": "domain", "value": "https://Tin.Example/abc", "is_active": True}
    made = await root.post(base, json=rule)
    if made.status_code == 422:
        rule["pattern"] = rule.pop("value")
        made = await root.post(base, json=rule)
    assert made.status_code == 200 and "tin.example" in made.text, made.text
    rid = made.json()["id"]
    assert (await root.put(f"{base}/{rid}", json={"rule_type": "block"})).status_code == 200
    assert (await root.delete(f"{base}/{rid}")).status_code == 200

    base = "/admin/settings/telegram/recipients"
    made = await root.post(base, json={"name": "Trực", "chat_id": "1", "is_active": True})
    rid = made.json()["id"]
    assert (await root.put(f"{base}/{rid}", json={"name": "Trực 2"})).json()["name"] == "Trực 2"
    assert (await root.delete(f"{base}/{rid}")).status_code == 200


async def test_prompt_crud_keeps_one_active(root):
    base = "/admin/settings/prompts"
    old = next(p for p in (await root.get(base)).json() if p["feature_key"] == "contract_summary" and p["is_active"])
    assert (await root.delete(f"{base}/{old['id']}")).status_code == 400
    made = await root.post(base, json={
        "name": "Tóm tắt 2", "feature_key": "contract_summary", "content": "Mới", "is_active": True,
    })
    assert made.status_code == 200, made.text
    active = [p for p in (await root.get(base)).json() if p["feature_key"] == "contract_summary" and p["is_active"]]
    assert [p["name"] for p in active] == ["Tóm tắt 2"]
    await root.put(f"{base}/{old['id']}", json={"is_active": True})
    assert (await root.delete(f"{base}/{made.json()['id']}")).status_code == 200


async def test_mail_and_bot_keep_one_active(root):
    for base, body in (
        ("/admin/settings/mail", {"host": "h", "port": 1, "user": "u", "password": "p", "from_email": "b@example.com", "from_name": "b", "is_active": True}),
        ("/admin/settings/telegram/bots", {"bot_id": "b2", "bot_token": "t2", "is_active": True}),
    ):
        made = (await root.post(base, json=body)).json()
        rows = (await root.get(base)).json()
        assert [r["id"] for r in rows if r["is_active"]] == [made["id"]]
        other = next((r for r in rows if r["id"] != made["id"]), None)
        if other:
            await root.put(f"{base}/{other['id']}", json={"is_active": True})
        await root.delete(f"{base}/{made['id']}")
