"""Soạn hợp đồng: ba luồng, tệp Word tạo ra, và quyền trên hợp đồng của người khác."""

import io
import json

import pytest
from docx import Document

from agent_chatbot.node import contract_upload_pipeline
from tests.conftest import sse

DRAFT = """## HỢP ĐỒNG DỊCH VỤ BẢO TRÌ
**Bên A: Công ty Cổ phần Minh Họa**

## Điều 1. Nội dung
| Hạng mục | Số lượng |
| --- | --- |
| Bảo trì | 12 |

## Điều 2. Thanh toán
Chuyển khoản theo quý.
"""


def is_critic(messages) -> bool:
    return "BẢN NHÁP" in messages[-1]["content"] and "Trưởng Phòng" in messages[0]["content"]


async def download(client, event):
    return await client.get(event["download_url"].removeprefix("/api/v1"))


async def make_fast(client, models):
    models.answer = DRAFT
    events = await sse(client, "/contracts/create-contract-fast", {
        "session_id": -1, "user_input": "Soạn hợp đồng bảo trì", "model_name": "",
    })
    assert events[-1]["title"] == "Hoàn thành", events
    return events[-1]


async def test_fast_contract_becomes_word_file(alice, models):
    res = await download(alice, await make_fast(alice, models))
    assert res.status_code == 200
    doc = Document(io.BytesIO(res.content))
    assert any("BẢO TRÌ" in p.text for p in doc.paragraphs)
    assert doc.tables[0].cell(1, 1).text == "12"


async def test_two_contracts_never_share_a_file(alice, bob, models):
    first, second = await make_fast(alice, models), await make_fast(bob, models)
    assert first["path_name"] != second["path_name"]


async def test_contract_belongs_to_its_owner(alice, bob, root, models):
    event = await make_fast(alice, models)
    assert (await download(bob, event)).status_code == 404
    assert (await download(root, event)).status_code == 200
    listed = (await alice.get("/contracts/load-contract")).json()["result"]
    contract_id = next(c["id"] for c in listed if c["name"] == event["path_name"])
    assert (await bob.delete(f"/contracts/delete-contract/{contract_id}")).status_code == 404
    assert (await download(alice, event)).status_code == 200
    assert (await alice.delete(f"/contracts/delete-contract/{contract_id}")).status_code == 200
    assert (await download(alice, event)).status_code == 404


async def test_reasoning_loops_until_critic_passes(alice, models):
    verdicts = [{"pass": False, "feedback": "Thiếu điều khoản phạt."}, {"pass": True, "feedback": "Đạt."}]

    def answer(messages):
        text = " ".join(str(m["content"]) for m in messages)
        if '"pass"' in text and verdicts and "PHÊ BÌNH" not in text:
            return json.dumps(verdicts.pop(0), ensure_ascii=False)
        return DRAFT

    models.answer = answer
    events = await sse(alice, "/contracts/create-contract-reasoning", {
        "session_id": -1, "user_input": "Soạn hợp đồng bảo trì", "model_name": "",
    })
    assert events[-1]["title"] == "Hoàn thành", events
    assert any("PHÊ BÌNH" in m[-1]["content"] for m in models.prompts)
    assert (await download(alice, events[-1])).status_code == 200


async def test_template_upload_and_use(alice, models, monkeypatch, tmp_path):
    async def fake_parse(filename, content):
        return "# MẪU\nBên A: ........"

    monkeypatch.setattr(contract_upload_pipeline, "parse_template_docling", fake_parse)
    docx = io.BytesIO()
    Document().save(docx)
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    # Tên có "../" chỉ được giữ phần tên tệp
    files = [("files", ("../../mau.docx", docx.getvalue(), kind))]
    res = await alice.post("/contracts/upload-multiple-templates", files=files)
    assert res.status_code == 200, res.text
    templates = (await alice.get("/contracts/load-template")).json()["result"]
    template = next(t for t in templates if t["name"].endswith("mau.docx"))
    assert template["name"] == "mau.docx"

    models.answer = DRAFT
    events = await sse(alice, "/contracts/create-contract-templated", {
        "session_id": -1, "template_id": template["id"], "user_input": "Bên A là Minh Họa", "model_name": "",
    })
    assert events[-1]["title"] == "Hoàn thành", events
    assert (await alice.delete(f"/contracts/delete-template/{template['id']}")).status_code == 200


async def test_missing_template_reports_error(alice):
    events = await sse(alice, "/contracts/create-contract-templated", {
        "session_id": -1, "template_id": 99999, "user_input": "x", "model_name": "",
    })
    assert events[-1]["title"] == "Lỗi" and events[-1]["end"]


@pytest.mark.parametrize("name", ["..%2F..%2Fetc%2Fpasswd", "%252e%252e%252fmain.py", "khong-co.docx"])
async def test_download_cannot_leave_folder(alice, name):
    assert (await alice.get(f"/contracts/download-contract/{name}")).status_code == 404
