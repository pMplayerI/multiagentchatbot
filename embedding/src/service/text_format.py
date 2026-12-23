"""
Định dạng văn bản đúng như model card của hai model Nemotron yêu cầu.

- Embedding: câu hỏi bắt đầu bằng "query: ", tài liệu bắt đầu bằng "passage: ".
- Rerank: câu hỏi và đoạn văn ghép thành một chuỗi theo mẫu cố định.

Tách riêng khỏi phần nạp model để kiểm thử được mà không cần GPU.
"""

from typing import List, Literal

InputType = Literal["query", "passage"]


def format_embedding_texts(texts: List[str], input_type: InputType) -> List[str]:
    """Thêm tiền tố theo vai trò của văn bản."""
    return [f"{input_type}: {text}" for text in texts]


def format_rerank_pairs(query: str, documents: List[str]) -> List[str]:
    """Ghép câu hỏi với từng đoạn văn."""
    return [f"question:{query} \n \n passage:{document}" for document in documents]
