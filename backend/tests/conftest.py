"""
Môi trường kiểm thử không cần Docker, GPU hay dịch vụ ngoài.

App FastAPI chạy thật từ router tới database. Những gì nằm ngoài tiến trình được thay
bằng bản chạy trong bộ nhớ: PostgreSQL -> SQLite, Redis -> fakeredis, Qdrant -> chế độ
`:memory:` của qdrant-client, MinIO và model -> đối tượng giả ở cuối tệp.
"""

import hashlib
import json
import math
import os
import re
import sys
import tempfile
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

_TMP = tempfile.mkdtemp(prefix="rag-chat-test-")
os.environ.update(
    {
        "SQLALCHEMY_DATABASE_URL": f"sqlite+aiosqlite:///{_TMP}/test.db",
        "REDIS_URL": "redis://test:6379/0",
        "QDRANT_URL": "http://qdrant.test:6333",
        "QDRANT_VECTOR_SIZE": "64",
        "MINIO_ENDPOINT": "minio.test:9000",
        "MINIO_ACCESS_KEY": "test-access",
        "MINIO_SECRET_KEY": "test-secret",
        "JWT_SECRET_KEY": "test-only-jwt-secret-with-32-characters",
        "ROOT_EMAIL": "root@example.com",
        "ROOT_PASSWORD": "root-pass-123",
        "BGE_BASE_URL": "http://bge.test",
        "BGE_EMBED_PATH": "/api/v1/embed",
        "BGE_RERANK_PATH": "/api/v1/rerank",
        "VLLM_BASE_URL": "http://llm.test/v1",
        "VLLM_MODEL_NAME": "test-model",
        "FRONTEND_URL": "http://frontend.test",
        "FOLDER_PATH_CONTRACT": f"{_TMP}/contract",
        "FOLDER_PATH_TEMPLATE": f"{_TMP}/template",
    }
)
BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *a, **k: False  # không để .env trên máy lẫn vào kiểm thử

import fakeredis  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
from qdrant_client import AsyncQdrantClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

import main  # noqa: E402
from database.setup_minio import minio_service  # noqa: E402
from database.setup_postgres import Base, SessionLocal, engine  # noqa: E402
from database.setup_qdrant import qdrant_service  # noqa: E402
from database.setup_redis import redis_service  # noqa: E402
from service import model_http, runtime_config_service  # noqa: E402

DIM = 64


@event.listens_for(Base, "load", propagate=True)
@event.listens_for(Base, "refresh", propagate=True)
def _sqlite_keeps_utc(target, *_):
    """SQLite bỏ múi giờ khi lưu, còn PostgreSQL thì giữ. Gắn lại UTC cho giống."""
    for key, value in list(target.__dict__.items()):
        if hasattr(value, "tzinfo") and value.tzinfo is None:
            target.__dict__[key] = value.replace(tzinfo=timezone.utc)


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def embed(text: str) -> list[float]:
    """Vector túi từ, đủ để đoạn trùng chữ với câu hỏi được xếp trên."""
    vec = [0.0] * DIM
    for word in words(text):
        vec[int(hashlib.md5(word.encode(), usedforsecurity=False).hexdigest(), 16) % DIM] += 1
    norm = math.sqrt(sum(x * x for x in vec)) or 1
    return [x / norm for x in vec]


class FakeModels:
    """Embedding, rerank và LLM giả. Đặt `down` để giả lập dịch vụ hỏng."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.down: set[str] = set()
        self.calls = {"embed": 0, "rerank": 0, "llm": 0}
        self.prompts: list[list[dict]] = []
        self.answer = "Theo tài liệu: câu trả lời thử."

    def http(self, request: httpx.Request) -> httpx.Response:
        kind = request.url.path.rsplit("/", 1)[-1]
        self.calls[kind] += 1
        if kind in self.down:
            raise httpx.ConnectError("model down", request=request)
        body = json.loads(request.content)
        if kind == "embed":
            return httpx.Response(200, json={"result": [embed(t) for t in body["texts"]]})
        query = set(words(body["query"]))
        result = [
            {"index": i, "document": d, "score": 10 * len(query & set(words(d))) / len(query) - 5}
            for i, d in enumerate(body["documents"])
        ]
        return httpx.Response(200, json={"result": result})

    async def create(self, *, messages, stream=False, **_):
        self.calls["llm"] += 1
        self.prompts.append(messages)
        if "llm" in self.down:
            raise ConnectionError("llm down")
        text = self.answer(messages) if callable(self.answer) else self.answer
        if not stream:
            message = SimpleNamespace(content=text, tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None
            )

        async def chunks():
            for piece in re.findall(r"\S+\s*|\s+", text):
                delta = SimpleNamespace(content=piece)
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None
                )

        return chunks()


class FakeMinio:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, bucket_name, object_name, data, length, **_):
        self.objects[bucket_name, object_name] = data.read()

    def fput_object(self, bucket_name, object_name, file_path, **_):
        self.objects[bucket_name, object_name] = Path(file_path).read_bytes()

    def stat_object(self, bucket, name):
        return self.objects[bucket, name]

    def remove_object(self, bucket, name):
        self.objects.pop((bucket, name), None)


_models = FakeModels()


@pytest.fixture
def models():
    _models.reset()
    return _models


@pytest.fixture(scope="session", autouse=True)
async def app():
    model_http._client = httpx.AsyncClient(transport=httpx.MockTransport(_models.http))
    fake_llm = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_models.create))
    )
    runtime_config_service._get_llm_client = lambda *a, **k: fake_llm
    redis_service.client = fakeredis.FakeAsyncRedis(decode_responses=True)
    qdrant_service.client = AsyncQdrantClient(":memory:")
    minio_service.client = FakeMinio()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await main._seed_auth_data()
    await main._seed_system_config()
    await qdrant_service.initialize_qdrant()
    yield main.app
    await engine.dispose()


@pytest.fixture(scope="session")
def client_factory(app):
    def make() -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, client=("10.0.0.5", 1234))
        return httpx.AsyncClient(transport=transport, base_url="http://localhost/api/v1")

    return make


async def _login(client, email, password):
    res = await client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    # Cookie có thể đặt secure, còn client thử chạy http, nên gắn thẳng vào header
    token = re.search(r"access_token=([^;]+)", res.headers["set-cookie"]).group(1)
    client.cookies.clear()
    client.headers["cookie"] = f"access_token={token}"
    return client


@pytest.fixture(scope="session")
async def root(client_factory):
    client = client_factory()
    yield await _login(client, "root@example.com", "root-pass-123")
    await client.aclose()


@pytest.fixture(scope="session")
def new_user(client_factory):
    """Tạo thẳng một tài khoản đã kích hoạt với các quyền cho trước rồi đăng nhập."""
    count = 0

    async def make(*roles: str) -> httpx.AsyncClient:
        nonlocal count
        from sqlalchemy import select

        from auth import hash_password
        from database.table.table_postgres import Account, AccountRole, Role

        count += 1
        email = f"user{count}@example.com"
        async with SessionLocal() as db:
            account = Account(
                email=email, password_hash=hash_password("mat-khau-123"),
                name=f"User {count}", is_verified=True, is_active=True,
            )
            db.add(account)
            await db.flush()
            for name in roles:
                role = (await db.execute(select(Role).where(Role.name == name))).scalars().one()
                db.add(AccountRole(account_id=account.id, role_id=role.id))
            await db.commit()
            account_id = account.id
        client = await _login(client_factory(), email, "mat-khau-123")
        client.account_id = account_id
        client.email = email
        return client

    return make


@pytest.fixture(scope="session")
async def alice(new_user):
    return await new_user("rag", "create", "upload")


@pytest.fixture(scope="session")
async def bob(new_user):
    return await new_user("rag", "create")


async def sse(client, path, body):
    """Gửi POST rồi trả danh sách sự kiện SSE. Mỗi sự kiện phải kết thúc bằng một dòng trống thật."""
    res = await client.post(path, json=body, timeout=30)
    assert res.status_code == 200, res.text
    blocks = [b for b in res.text.split("\n\n") if b.strip()]
    assert all(b.startswith("data: ") for b in blocks), blocks
    return [json.loads(b[6:]) for b in blocks]


def answer_of(events) -> str:
    return "".join(e["mess"] for e in events if e["title"] == "Đang trả lời...")
