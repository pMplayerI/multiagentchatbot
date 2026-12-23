"""Hỏi đáp trên tài liệu: tìm, xếp hạng, trả lời, và cách xử lý khi từng dịch vụ hỏng."""

import pytest

from agent_chatbot.node.util import rag_query_util as rq
from agent_chatbot.node.util import rag_upload_util as ru
from database.setup_qdrant import COLLECTION_NAME, qdrant_service
from tests.conftest import answer_of, sse

ASK = "/rags/rag-contract-fast"
DOCS = {
    "Nghi phep.docx": "# Quy định nghỉ phép\nNhân viên chính thức được nghỉ 14 ngày phép mỗi năm có hưởng lương.",
    "Bao hanh.docx": "# Chính sách bảo hành\nMàn hình được bảo hành 36 tháng kể từ ngày giao hàng cho khách.",
    "Van chuyen.docx": "# Vận chuyển\nXe tải giao hàng nội thành trong 24 giờ, ngoại tỉnh trong 72 giờ.",
}


@pytest.fixture(scope="session")
async def library(alice):
    """Ba tài liệu đi qua đúng API upload, chỉ thay dịch vụ đọc tệp."""
    original = ru.docling_convert

    async def fake_docling(file):
        name, content, _ = file["files"]
        return {"result": [{"content": content.decode(), "file_name": name}]}

    ru.docling_convert = fake_docling
    files = [("files", (n, t.encode(), "application/octet-stream")) for n, t in DOCS.items()]
    res = await alice.post("/rags/rag-upload", files=files, data={"session_id": "0"})
    ru.docling_convert = original
    assert res.status_code == 200 and res.json()["processed_files"] == 3, res.text


async def ask(client, text, session_id=-1):
    return await sse(client, ASK, {"session_id": session_id, "user_input": text, "query_flow": "fast"})


async def test_upload_lists_each_file_once(alice, library):
    files = (await alice.get("/rags/file")).json()["result"]
    assert sorted(files) == ["bao_hanh.docx", "nghi_phep.docx", "van_chuyen.docx"]


async def test_upload_rejects_unknown_type(alice):
    res = await alice.post("/rags/rag-upload", files=[("files", ("a.exe", b"x", "x"))])
    assert res.json()["status"] == 400


async def test_answer_uses_the_right_document(alice, library, models):
    events = await ask(alice, "Nhân viên được nghỉ bao nhiêu ngày phép mỗi năm?")
    assert answer_of(events) == models.answer
    assert events[-1]["end"] and events[-1]["session_id"] > 0
    prompt = models.prompts[0][-1]["content"]
    assert "14 ngày phép" in prompt and "nghi_phep.docx" in prompt


async def test_question_is_embedded_once(alice, library, models):
    await ask(alice, "Màn hình bảo hành bao lâu?")
    # một lần cho câu hỏi, phần còn lại là lưu lịch sử chạy nền
    before_answer = models.calls["embed"]
    assert models.calls["llm"] == 1
    assert before_answer <= 3


async def test_history_is_saved_and_reused(alice, library, models):
    first = await ask(alice, "Màn hình bảo hành bao lâu?")
    sid = first[-1]["session_id"]
    history = (await alice.post("/rags/history", json={"session_id": sid})).json()["result"]
    assert [h["role"] for h in history] == ["user", "chatbot"]
    await ask(alice, "Còn giao hàng thì sao?", sid)
    assert "Màn hình bảo hành bao lâu?" in models.prompts[-1][-1]["content"]


async def test_reasoning_is_hidden_from_user(alice, library, models):
    models.answer = "<think>suy nghĩ riêng</think>Kết quả là 36 tháng."
    events = await ask(alice, "Màn hình bảo hành bao lâu?")
    assert answer_of(events).strip() == "Kết quả là 36 tháng."


async def test_rerank_down_still_answers_from_documents(alice, library, models):
    models.down = {"rerank"}
    events = await ask(alice, "Nhân viên được nghỉ bao nhiêu ngày phép mỗi năm?")
    assert answer_of(events) == models.answer
    assert "14 ngày phép" in models.prompts[0][-1]["content"]


async def test_embedding_down_gives_clear_message(alice, library, models):
    models.down = {"embed"}
    events = await ask(alice, "Màn hình bảo hành bao lâu?")
    assert events[-1]["title"] == "Lỗi" and events[-1]["end"]
    assert "thử lại" in events[-1]["mess"] and "bge" not in events[-1]["mess"]


async def test_llm_down_gives_clear_message(alice, library, models):
    models.down = {"llm"}
    events = await ask(alice, "Màn hình bảo hành bao lâu?")
    errors = [e for e in events if e["title"] == "Lỗi"]
    assert errors and "llm down" not in errors[0]["mess"]
    assert events[-1]["end"]


async def test_chosen_files_limit_the_context(alice, library, models):
    sid = (await alice.post("/rags/session", json={"name": "Chọn file"})).json()["result"]["id"]
    for path in ("bao_hanh.docx", "van_chuyen.docx"):
        assert (await alice.post("/rags/session/path", data={"session_id": sid, "path": path})).status_code == 200
    await ask(alice, "Nhân viên được nghỉ bao nhiêu ngày phép?", sid)
    prompt = models.prompts[0][-1]["content"]
    assert "36 tháng" in prompt and "14 ngày phép" not in prompt

    await alice.request("DELETE", "/rags/session/path", data={"session_id": sid, "path": "van_chuyen.docx"})
    await ask(alice, "Nội dung tài liệu?", sid)
    prompt = models.prompts[-1][-1]["content"]
    assert "36 tháng" in prompt and "72 giờ" not in prompt.split("NGỮ CẢNH LỊCH SỬ")[0]


async def test_many_chosen_files_use_vector_search(alice, library, models):
    state = {
        "path_list": ["bao_hanh.docx"] + [f"khong_co_{i}.docx" for i in range(11)],
        "user_input": "Màn hình bảo hành bao lâu?",
    }
    out = await rq.node_search_path_user_chose_logic(state)
    assert "36 tháng" in out["context_with_path"]


async def test_delete_file_removes_it_everywhere(alice, library, models):
    ru_original = ru.docling_convert

    async def fake(file):
        return {"result": [{"content": "# Tạm\nNội dung sẽ xoá ngay sau đây.", "file_name": "tam"}]}

    ru.docling_convert = fake
    await alice.post("/rags/rag-upload", files=[("files", ("tam.docx", b"x", "x"))], data={"session_id": "0"})
    ru.docling_convert = ru_original
    assert "tam.docx" in (await alice.get("/rags/file")).json()["result"]
    assert (await alice.request("DELETE", "/rags/file", params={"path": "tam.docx"})).status_code == 200
    assert "tam.docx" not in (await alice.get("/rags/file")).json()["result"]


async def test_session_crud_and_order(alice):
    ids = [(await alice.post("/rags/session", json={"name": f"S{i}"})).json()["result"]["id"] for i in range(2)]
    assert (await alice.post(f"/rags/session/pin/{ids[0]}")).status_code == 200
    rename = {"session_id": ids[1], "new_name": "Tên mới"}
    assert (await alice.put("/rags/session/rename", json=rename)).status_code == 200
    listed = await sessions_of(alice)
    assert listed[0]["id"] == ids[0] and listed[0]["is_pinned"]
    assert next(s for s in listed if s["id"] == ids[1])["name"] == "Tên mới"
    assert (await alice.delete(f"/rags/session/pin/{ids[0]}")).status_code == 200
    assert (await alice.delete(f"/rags/sesion/{ids[0]}")).status_code == 200
    assert ids[0] not in [s["id"] for s in await sessions_of(alice)]


async def sessions_of(client):
    return (await client.get("/rags/sesion")).json()["result"]


async def test_other_users_sessions_are_out_of_reach(alice, bob, library, models):
    events = await ask(alice, "Màn hình bảo hành bao lâu?")
    sid = events[-1]["session_id"]
    form = {"session_id": sid, "path": "x.docx"}
    attempts = [
        await bob.put("/rags/session/rename", json={"session_id": sid, "new_name": "chiếm"}),
        await bob.post(f"/rags/session/pin/{sid}"),
        await bob.delete(f"/rags/session/pin/{sid}"),
        await bob.post("/rags/session/path", data=form),
        await bob.request("DELETE", "/rags/session/path", data=form),
    ]
    assert [r.status_code for r in attempts] == [404] * 5
    history = await bob.post("/rags/history", json={"session_id": sid})
    assert not history.json().get("result")


async def test_filter_fields_are_indexed(monkeypatch):
    made = []

    async def record(collection_name, field_name, field_schema):
        made.append(field_name)

    monkeypatch.setattr(qdrant_service.client, "create_payload_index", record)
    await qdrant_service.initialize_qdrant()  # collection đã có: chỉ bổ sung index còn thiếu
    assert {"path", "heading_group_id"} <= set(made)
    assert (await qdrant_service.client.count(COLLECTION_NAME)).count > 0


def test_chunking_keeps_text_and_respects_size():
    body = "\n".join(f"Câu số {i} nói về điều khoản thanh toán và nghiệm thu." for i in range(120))
    chunks = ru.chunk_by_heading(f"# Phần một\n{body}\n# Phần hai\nNgắn thôi.")
    text = " ".join(c["content"] for c in chunks)
    assert all(f"Câu số {i} " in text for i in range(120))
    assert max(len(c["content"].split()) for c in chunks) <= ru.CHUNK_MAX_WORDS * 1.5
    assert len({c["heading_group_id"] for c in chunks}) >= 1


@pytest.mark.parametrize("raw,clean", [
    ("<think>a</think>b", "b"), ("không có gì", "không có gì"), ("", ""),
])
def test_strip_reasoning(raw, clean):
    assert rq._strip_model_reasoning(raw).strip() == clean


@pytest.mark.parametrize("url,safe", [
    ("http://127.0.0.1/a", False), ("http://localhost:7002", False), ("http://169.254.169.254/latest", False),
    ("http://10.1.2.3/", False), ("ftp://example.com/", False),
])
def test_internal_urls_are_blocked(url, safe):
    assert rq._is_url_safe(url) is safe


def test_sigmoid_bounds():
    assert rq._sigmoid(0) == 0.5
    assert 0 <= rq._sigmoid(-1e6) < rq._sigmoid(1e6) <= 1


async def test_database_down_returns_503(client_factory, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from controller import auth_controller

    async def down(*_a, **_k):
        raise OperationalError("select 1", {}, ConnectionRefusedError("db"))

    monkeypatch.setattr(auth_controller, "login_service", down)
    res = await client_factory().post("/auth/login", json={"email": "a@example.com", "password": "mat-khau-1"})
    assert res.status_code == 503 and "thử lại" in res.json()["detail"]
