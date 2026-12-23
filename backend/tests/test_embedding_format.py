"""Model chỉ cho kết quả đúng khi nhận đúng khuôn dạng trong model card."""

import importlib.util
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[2] / "embedding/src/service/text_format.py"
if not SERVICE.exists():
    pytest.skip("cần cả thư mục embedding", allow_module_level=True)
spec = importlib.util.spec_from_file_location("text_format", SERVICE)
text_format = importlib.util.module_from_spec(spec)
spec.loader.exec_module(text_format)


def test_role_prefix():
    assert text_format.format_embedding_texts(["a"], "query") == ["query: a"]
    assert text_format.format_embedding_texts(["a", "b"], "passage") == ["passage: a", "passage: b"]


def test_rerank_template():
    assert text_format.format_rerank_pairs("hỏi", ["đáp"]) == ["question:hỏi \n \n passage:đáp"]


async def test_backend_sends_the_right_role(models, monkeypatch):
    from agent_chatbot.node.util import rag_query_util, rag_upload_util
    from service import history_pipeline_service

    seen = []

    async def record(url, payload, timeout=None):
        seen.append(payload["input_type"])
        return [[0.0]] * len(payload["texts"])

    for module in (rag_query_util, rag_upload_util, history_pipeline_service):
        monkeypatch.setattr(module, "post_model", record)
    await rag_query_util._get_embedding("câu hỏi")
    await rag_upload_util.embed_chunks([{"content": "đoạn"}])
    await history_pipeline_service._get_embedding("tóm tắt lượt chat")
    assert seen == ["query", "passage", "passage"]
