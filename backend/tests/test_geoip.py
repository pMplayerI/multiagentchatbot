"""Nhận diện nơi truy cập, và chặn phiên khi địa chỉ mạng đổi mà không xác minh được."""

import ipaddress
from types import SimpleNamespace

import httpx
import pytest

from auth import ip_monitor_middleware as monitor
from database import setup_geoip
from database.setup_geoip import GeoIPService


class FakeCity:
    closed = False

    def city(self, ip):
        if ip != "93.184.216.34":
            raise ValueError("không có trong dữ liệu")
        return SimpleNamespace(
            country=SimpleNamespace(iso_code="VN"), city=SimpleNamespace(name="Hà Nội"),
            location=SimpleNamespace(latitude=21.0, longitude=105.8),
        )

    def close(self):
        self.closed = True


class FakeAsn(FakeCity):
    def __init__(self, asn, org):
        self.value = SimpleNamespace(autonomous_system_number=asn, autonomous_system_organization=org)

    def asn(self, ip):
        if ip != "93.184.216.34":
            raise ValueError("không có trong dữ liệu")
        return self.value


@pytest.mark.parametrize("asn, org, hosted", [
    (14061, "Any name", True),        # số hiệu mạng nằm trong danh sách trung tâm dữ liệu
    (64500, "Example VPN Ltd", True),  # nhận ra qua tên
    (64501, "Home Telecom", False),
])
def test_lookup_place_and_datacenter(asn, org, hosted):
    service = GeoIPService()
    service._city_reader, service._asn_reader = city, network = FakeCity(), FakeAsn(asn, org)
    found = service.lookup("93.184.216.34")
    assert (found.country, found.city, found.asn, found.as_org) == ("VN", "Hà Nội", asn, org)
    assert found.is_vpn_or_datacenter is hosted

    missing = service.lookup("198.51.100.7")
    assert missing.country is None and missing.asn is None and not missing.is_vpn_or_datacenter
    service.close()
    assert city.closed and network.closed


def test_database_files_load_and_reload_when_replaced(tmp_path, monkeypatch):
    """Thay tệp dữ liệu mới thì app dùng tệp mới mà không phải khởi động lại."""
    opened = []

    def reader(path, mode):
        opened.append(path.rsplit("/", 1)[-1])
        return FakeCity()

    monkeypatch.setattr(setup_geoip, "GEOIP_DIR", tmp_path)
    monkeypatch.setattr(setup_geoip.geoip2.database, "Reader", reader)
    service = GeoIPService()
    service.initialize()
    assert opened == []  # thiếu tệp thì app vẫn chạy

    names = [setup_geoip.CITY_DB_FILE, setup_geoip.ASN_DB_FILE]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    service.initialize()
    old = service._city_reader
    service._city_mtime = service._asn_mtime = 0
    service._check_hot_reload()
    assert opened == names  # chưa tới lúc kiểm tra lại
    service._last_check -= setup_geoip.HOT_RELOAD_CHECK_INTERVAL + 1
    service._check_hot_reload()
    assert opened == names * 2 and old.closed


def test_forwarded_address_only_from_trusted_proxy(monkeypatch):
    monkeypatch.setattr(monitor, "_TRUSTED_PROXY_RULES", [
        ipaddress.ip_address("127.0.0.1"), ipaddress.ip_network("192.0.2.0/24"),
    ])

    def address(peer):
        client = SimpleNamespace(host=peer) if peer else None
        return monitor._extract_client_ip(
            SimpleNamespace(client=client, headers={"x-forwarded-for": "93.184.216.34, 192.0.2.9"})
        )

    assert address("127.0.0.1") == address("192.0.2.9") == "93.184.216.34"
    assert address("198.51.100.7") == "198.51.100.7"  # tự khai địa chỉ thì không được tin
    assert address("khong-phai-ip") == "khong-phai-ip"
    assert address(None) == "unknown"


@pytest.mark.parametrize("broken, alert", [(True, "ip_change_unverified"), (False, "ip_change_unknown")])
async def test_unverifiable_address_change_ends_the_session(root, new_user, app, monkeypatch, broken, alert):
    def lookup(ip):
        if broken:
            raise OSError("không đọc được dữ liệu")
        return setup_geoip.GeoIPResult(ip=ip)

    monkeypatch.setattr(monitor.geoip_service, "lookup", lookup)
    user = await new_user("rag")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("93.184.216.34", 1)),
        base_url="http://localhost/api/v1", headers={"cookie": user.headers["cookie"]},
    ) as moved:
        assert (await moved.get("/auth/me")).status_code == 401
    assert (await user.get("/auth/me")).status_code == 401  # vé cũ cũng hết dùng được
    assert alert in (await root.get("/auth/notifications")).text
