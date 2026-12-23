"""
Module xử lý embedding text bằng nvidia/llama-nemotron-embed-1b-v2.

Nhận danh sách text, tokenize, chạy model, trả về vector embedding
đã normalize (L2 norm = 1).
"""

import logging
from typing import List

import torch
import torch.nn.functional as F
from torch import Tensor

from src.config.model_config import (
    embedding_tokenizer,
    embedding_model,
    DEVICE
)
from src.service.text_format import InputType, format_embedding_texts

logger = logging.getLogger(__name__)

# Số text mỗi lượt chạy model, để một file dài không làm tràn VRAM
EMBED_BATCH_SIZE = 32
EMBED_MAX_LENGTH = 4096


def average_pool(last_hidden_states: Tensor, attention_mask: Tensor) -> Tensor:
    """
    Trung bình các token thật, bỏ qua token đệm. Model này được huấn luyện với cách gộp đó.

    Input:
        last_hidden_states (Tensor): Hidden states từ model, shape [batch, seq_len, hidden_dim].
        attention_mask (Tensor): Mask cho padding tokens, shape [batch, seq_len].

    Output:
        Tensor: Embedding vectors, shape [batch, hidden_dim].
    """

    mask = attention_mask.unsqueeze(-1).to(torch.float32)
    summed = (last_hidden_states.float() * mask).sum(dim=1)

    return summed / mask.sum(dim=1).clamp(min=1)


def embed_texts(texts: List[str], input_type: InputType = "passage") -> List[List[float]]:
    """
    Tạo embedding vectors cho danh sách text.

    Input:
        texts (List[str]): Danh sách text cần embedding.
        input_type (str): "query" cho câu hỏi, "passage" cho tài liệu.

    Output:
        List[List[float]]: Danh sách embedding vectors đã normalize.

    Raises:
        RuntimeError: Khi tokenize hoặc inference thất bại.
    """

    prepared = format_embedding_texts(texts, input_type)
    # Gom text dài gần nhau vào một lượt để ít token đệm, rồi trả về đúng thứ tự ban đầu
    order = sorted(range(len(prepared)), key=lambda i: len(prepared[i]))
    result: List[List[float]] = [[] for _ in prepared]

    for start in range(0, len(order), EMBED_BATCH_SIZE):
        indexes = order[start:start + EMBED_BATCH_SIZE]
        try:
            batch = embedding_tokenizer(
                [prepared[i] for i in indexes],
                padding=True,
                truncation=True,
                max_length=EMBED_MAX_LENGTH,
                return_tensors="pt",
            )
            batch = {k: v.to(DEVICE) for k, v in batch.items()}
            with torch.inference_mode():
                outputs = embedding_model(**batch)
                vectors = average_pool(outputs.last_hidden_state, batch["attention_mask"])
                vectors = F.normalize(vectors, p=2, dim=1).cpu().tolist()
        except Exception as error:
            logger.error("Embedding failed: %s", error)
            raise RuntimeError(f"Embedding thất bại: {error}") from error

        for i, vector in zip(indexes, vectors):
            result[i] = vector

    logger.info("Embedding thành công %d texts, dim=%d", len(texts), len(result[0]))

    return result
