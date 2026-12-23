"""Nội dung thư gửi đi, và ngữ cảnh lịch sử dùng cho lượt hỏi sau."""

import asyncio

import pytest

from auth import email_utils, ip_monitor_middleware as monitor
from service import history_pipeline_service as history
from tests.conftest import sse


@pytest.fixture
async def outbox(root, monkeypatch):
    sent = []

    async def fake_send(message, **options):
        sent.append((message, options))

    monkeypatch.setattr(email_utils.aiosmtplib, "send", fake_send)
    made = await root.post("/admin/settings/mail", json={
        "host": "smtp.test", "port": 587, "user": "u", "password": "p",
        "from_email": "bot@example.com", "from_name": "RAG Chat", "is_active": True,
    })
    assert made.status_code == 200
    return sent


def html_of(message) -> str:
    return message.get_payload()[0].get_payload(decode=True).decode()


async def test_verification_mail_has_the_link(outbox):
    await email_utils.send_verification_email("moi@example.com", "ma-mot-lan")
    message, options = outbox[0]
    assert message["To"] == "moi@example.com" and options["start_tls"]
    assert "http://frontend.test/verify-email" in html_of(message) and "ma-mot-lan" in html_of(message)


async def test_reset_mail_has_a_link_and_no_password(outbox):
    await email_utils.send_reset_password_email("moi@example.com", "ma-dat-lai")
    assert "http://frontend.test/reset-password#rt=ma-dat-lai" in html_of(outbox[0][0])


async def test_mail_failure_does_not_break_the_request(outbox, monkeypatch):
    async def down(*_a, **_k):
        raise ConnectionError("smtp down")

    monkeypatch.setattr(email_utils.aiosmtplib, "send", down)
    await email_utils.send_verification_email("moi@example.com", "x")


async def test_backfill_is_idempotent(alice, models):
    body = {"session_id": -1, "user_input": "Hợp đồng số 7 giá bao nhiêu?", "query_flow": "fast"}
    sid = (await sse(alice, "/rags/rag-contract-fast", body))[-1]["session_id"]
    await asyncio.sleep(0.1)
    again = await history.backfill_semantic_history(session_id=sid)
    assert again["status"] == "ok" and again["total_rows"] == 2 and again["ingested_rows"] == 0
    text = await history.build_history_context(
        user_id=str(alice.account_id), session_id=sid, user_query="hợp đồng số 7", query_flow="fast", max_chars=2000,
    )
    assert "Hợp đồng số 7 giá bao nhiêu?" in text


def test_cosine_and_text_helpers():
    assert history._cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1)
    assert history._cosine_similarity([1.0], [1.0, 2.0]) == -1
    assert history._is_negation("Bỏ điều khoản phạt")
    assert history._extract_time_scope("doanh thu quý 3") == "quý 3"


async def test_impossible_travel(monkeypatch):
    from types import SimpleNamespace
    import time

    places = {"1.1.1.1": ("VN", 10.8, 106.6), "2.2.2.2": ("FR", 48.8, 2.3)}

    def lookup(ip):
        country, lat, lon = places[ip]
        return SimpleNamespace(
            asn=1, as_org="ISP", country=country, city=country, latitude=lat, longitude=lon,
            is_vpn_or_datacenter=False,
        )

    monkeypatch.setattr(monitor.geoip_service, "lookup", lookup)
    check = monitor.IPMonitorMiddleware(app=None)._check_anomaly
    soon = await check(1, "1.1.1.1", "2.2.2.2", time.time() - 3600)
    later = await check(1, "1.1.1.1", "2.2.2.2", time.time() - 3 * 86400)
    assert soon["alert_type"] == "impossible_travel" and later is None
