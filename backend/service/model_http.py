"""
HTTP client dùng chung tới dịch vụ embedding và rerank.

Tạo `httpx.AsyncClient` mới cho mỗi lần gọi phải nạp lại chứng chỉ TLS và mở lại
kết nối, tốn CPU ngay trên event loop. Một client cho mỗi worker giữ kết nối sẵn.
"""

import os
from typing import Any

import httpx

# Embedding và rerank bình thường xong trong vài giây. Quá mức này thì coi như hỏng,
# để người dùng nhận thông báo thay vì chờ vô hạn.
MODEL_READ_TIMEOUT = float(os.getenv("BGE_TIMEOUT_SECONDS", "30"))
MODEL_CONNECT_TIMEOUT = float(os.getenv("BGE_CONNECT_TIMEOUT_SECONDS", "3"))

_client: httpx.AsyncClient | None = None


def get_model_http_client() -> httpx.AsyncClient:
    """Trả client dùng chung của worker, tạo lại nếu đã đóng."""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(MODEL_READ_TIMEOUT, connect=MODEL_CONNECT_TIMEOUT),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=40),
        )
    return _client


async def post_model(url: str, payload: dict[str, Any], timeout: httpx.Timeout | float | None = None) -> Any:
    """
    Gọi dịch vụ embedding hoặc rerank và trả phần `result`.

    Dịch vụ này báo lỗi bằng HTTP 200 kèm `status` khác 200 trong nội dung, nên phải kiểm cả hai.

    Raises:
        httpx.HTTPError: Không kết nối được, hết giờ hoặc HTTP lỗi.
        RuntimeError: Dịch vụ trả `status` lỗi.
    """
    extra = {} if timeout is None else {"timeout": timeout}
    response = await get_model_http_client().post(url, json=payload, **extra)
    response.raise_for_status()
    data = response.json()
    if data.get("status", 200) != 200:
        raise RuntimeError(f"Dịch vụ model báo lỗi {data['status']}: {data.get('description', '')}")
    return data["result"]


async def close_model_http_client() -> None:
    """Đóng client khi server tắt."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
