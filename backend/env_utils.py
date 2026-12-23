"""
Tiện ích đọc biến môi trường bắt buộc.

Secret không có giá trị mặc định trong mã. Thiếu biến thì dừng ngay khi khởi động
và nêu rõ tên biến, thay vì chạy tiếp với một giá trị ai cũng đoán được.
"""

import os

_PLACEHOLDERS = {"change_me", "change-me", "changeme", "change-me-in-production"}


def require_env(name: str) -> str:
    """
    Đọc biến môi trường bắt buộc.

    Input:
        name (str): Tên biến.

    Output:
        str: Giá trị đã bỏ khoảng trắng hai đầu.

    Raises:
        RuntimeError: Nếu biến chưa đặt, để trống hoặc còn là giá trị mẫu.
    """
    value = os.getenv(name, "").strip()
    if not value or value.lower() in _PLACEHOLDERS:
        raise RuntimeError(
            f"Thiếu biến môi trường bắt buộc: {name}. "
            "Đặt giá trị trong file .env ở thư mục gốc, xem mẫu ở .env.example."
        )
    return value
