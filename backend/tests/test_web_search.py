"""Tra cứu web: tìm, tải trang, xếp hạng, trả lời có trích dẫn, và không để lộ mạng nội bộ."""

import json
import socket

import httpx
import pytest

from agent_chatbot.node.util import rag_query_util as rq
from service.search_broker_service import search_broker_service as broker
from tests.conftest import answer_of, sse

BODY = (
    "Luật Giao thông đường bộ quy định người điều khiển xe máy phải đội mũ bảo hiểm. "
    "Mức phạt khi không đội mũ bảo hiểm được cập nhật trong nghị định mới nhất của Chính phủ. "
) * 6
PAGES = {
    "https://luat-a.example/mu-bao-hiem": "Mức phạt không đội mũ bảo hiểm",
    "https://bao-b.example/tin/muc-phat-mu-bao-hiem": "Tin về mức phạt mũ bảo hiểm",
    "https://trang-c.example/hoi-dap/mu-bao-hiem": "Hỏi đáp mũ bảo hiểm khi đi xe máy",
}


class FakeWeb:
    def __init__(self):
        self.seen: list[str] = []
        self.search_down = False
        self.internal = {"noi-bo.example"}

    def resolve(self, host, *_a, **_k):
        address = "10.0.0.9" if host in self.internal else "93.184.216.34"
        if host == "169.254.169.254":
            address = host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.seen.append(url)
        if request.url.host == "searx.example":
            if self.search_down:
                return httpx.Response(503)
            return httpx.Response(200, json={"results": [{"url": u} for u in PAGES]})
        if request.url.path == "/chuyen-huong":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
        title = PAGES.get(url)
        if title is None:
            return httpx.Response(404)
        html = f"<html><head><title>{title}</title></head><body><nav>Menu</nav><article><h1>{title}</h1><p>{BODY}</p></article></body></html>"
        return httpx.Response(200, html=html)


@pytest.fixture
async def web(monkeypatch):
    from database.setup_redis import redis_service

    fake = FakeWeb()
    real = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.pop("proxy", None)
        return real(*args, transport=httpx.MockTransport(fake), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(socket, "getaddrinfo", fake.resolve)
    monkeypatch.setattr(rq, "WEB_FETCH_RETRY_BASE_MS", 50)
    monkeypatch.setattr(broker, "searxng_base", "https://searx.example")
    monkeypatch.setattr(broker, "retry_base_ms", 1)
    monkeypatch.setattr(broker, "global_rps", 1000)
    for pattern in ("web:*",):
        async for key in redis_service.client.scan_iter(match=pattern):
            await redis_service.client.delete(key)
    return fake


def fake_llm(messages):
    system = messages[0]["content"]
    if "JSON" in system or "JSON" in str(messages[-1]["content"])[-1500:]:
        return json.dumps({
            "rewritten_query": "mức phạt không đội mũ bảo hiểm xe máy",
            "research_questions": ["Mức phạt không đội mũ bảo hiểm là bao nhiêu?"],
            "search_queries": ["mức phạt không đội mũ bảo hiểm", "nghị định mũ bảo hiểm"],
        }, ensure_ascii=False)
    return "Người đi xe máy phải đội mũ bảo hiểm [S1]. Mức phạt theo nghị định mới nhất [S2]."


async def ask_web(client, text, **extra):
    return await sse(client, "/rags/rag-contract-fast", {
        "session_id": -1, "user_input": text, "query_flow": "web_search", **extra,
    })


async def test_web_answer_cites_sources(alice, models, web):
    models.answer = fake_llm
    events = await ask_web(alice, "Mức phạt không đội mũ bảo hiểm khi đi xe máy là bao nhiêu?")
    text = answer_of(events) or "".join(e["mess"] for e in events)
    assert "[S1]" in text
    assert events[-1]["end"] and events[-1]["title"] != "Lỗi"
    assert set(PAGES) & set(web.seen)


async def test_user_urls_only(alice, models, web):
    models.answer = fake_llm
    url = next(iter(PAGES))
    await ask_web(alice, "Tóm tắt trang này về mũ bảo hiểm", web_urls=[url], web_mode="open_web")
    assert url in web.seen


async def test_search_engine_down_does_not_hang(alice, models, web):
    models.answer = fake_llm
    web.search_down = True
    events = await ask_web(alice, "Quy định mũ bảo hiểm trẻ em")
    assert events[-1]["end"]


async def test_redirect_to_internal_address_is_blocked(web):
    with pytest.raises(httpx.UnsupportedProtocol):
        await rq._fetch_url_html("https://luat-a.example/chuyen-huong", 2)
    assert not any("169.254" in u for u in web.seen)


async def test_name_pointing_inside_is_blocked(web):
    assert not rq._is_url_safe("http://noi-bo.example/")
    assert rq._is_url_safe("https://luat-a.example/")


async def test_broker_caches_and_opens_circuit(web):
    first = await broker.search_urls("câu hỏi riêng", topk=3)
    second = await broker.search_urls("câu hỏi riêng", topk=3)
    assert first.urls == second.urls and second.cache_hit
    web.search_down = True
    for i in range(broker.cb_fail_threshold):
        assert (await broker.search_urls(f"hỏng {i}", topk=3)).urls == []
    trace = (await broker.search_urls("sau khi ngắt", topk=3)).provider_trace
    assert trace[-1]["status"] == "cb_open"


@pytest.mark.parametrize("policy,url,allowed", [
    ({"block_domains": ["xau.example"]}, "https://a.xau.example/x", False),
    ({"allow_domains": ["tot.example"]}, "https://tot.example/x", True),
    ({"allow_domains": ["tot.example"]}, "https://khac.example/x", False),
])
def test_source_policy(policy, url, allowed):
    full = {**rq._default_source_policy(), **policy}
    assert rq._is_source_allowed(url, source_policy=full) is allowed


def test_citations_must_exist():
    evidence = [{"url": "https://a.example", "source_id": "S1"}]
    assert rq._extract_citation_ids("a [S1] b [S3]") == [1, 3]
    assert not rq._validate_web_citations("Kết luận [S9].", evidence)[0]


def test_article_text_without_menu():
    html = f"<body><nav>Menu chính</nav><script>x()</script><article><p>{BODY}</p></article></body>"
    text = rq._extract_main_content_text(html)
    assert "mũ bảo hiểm" in text and "x()" not in text
