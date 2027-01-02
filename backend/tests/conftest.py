"""Shared pytest fixtures: keep the suite offline (no live DNS or paid APIs)."""

from __future__ import annotations

import ipaddress
import shutil
import socket

import pytest

# Public TEST-NET-style stand-in used only inside tests. 1.1.1.1 is a public
# resolver address, so validate_public_url treats mocked hostnames as public.
_MOCK_PUBLIC_IP = "1.1.1.1"
# Hostnames that must resolve privately so the DNS branch of the SSRF check is tested.
_MOCK_PRIVATE_HOSTS = {
    "internal.courtiq.test": "10.0.0.8",
    "metadata.internal.test": "169.254.169.254",
}


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _offline_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    """Resolve hostnames without touching the network.

    IP literals are returned as-is so SSRF tests still see private addresses.
    Every hostname maps to a public IP so YouTube/Hudl inspect tests do not
    need live DNS (and do not fail when a sandbox resolver returns RFC1918).
    """
    hostname = host.decode("ascii") if isinstance(host, (bytes, bytearray)) else str(host or "")
    resolved_port = int(port or 0)
    if _is_ip_literal(hostname):
        ip = hostname
        family_out = socket.AF_INET6 if ":" in hostname else socket.AF_INET
    else:
        ip = _MOCK_PRIVATE_HOSTS.get(hostname.lower(), _MOCK_PUBLIC_IP)
        family_out = socket.AF_INET
    sockaddr = (ip, resolved_port, 0, 0) if family_out == socket.AF_INET6 else (ip, resolved_port)
    socktype = type or socket.SOCK_STREAM
    return [(family_out, socktype, proto or socket.IPPROTO_TCP, "", sockaddr)]


@pytest.fixture(autouse=True)
def mock_dns_resolution(monkeypatch: pytest.MonkeyPatch):
    """Block live DNS for every test. Production SSRF checks still run against the mocked answers."""
    monkeypatch.setattr(socket, "getaddrinfo", _offline_getaddrinfo)
    monkeypatch.setattr("app.services.gcs_storage.socket.getaddrinfo", _offline_getaddrinfo)

    real_connect = socket.socket.connect
    real_create_connection = socket.create_connection

    def _is_local(address) -> bool:
        host = address[0] if isinstance(address, tuple) else address
        return str(host) in {"127.0.0.1", "::1", "localhost"}

    def _guarded_connect(sock, address):
        if _is_local(address):
            return real_connect(sock, address)
        raise OSError(f"Blocked outbound connection to {address!r} during tests")

    def _guarded_create_connection(address, *args, **kwargs):
        if _is_local(address):
            return real_create_connection(address, *args, **kwargs)
        raise OSError(f"Blocked outbound connection to {address!r} during tests")

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket, "create_connection", _guarded_create_connection)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "ffmpeg: test shells out to ffmpeg/ffprobe")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    skip_ffmpeg = pytest.mark.skip(
        reason="ffmpeg/ffprobe not installed; skipping media tests that require those binaries"
    )
    for item in items:
        if "ffmpeg" in item.keywords:
            item.add_marker(skip_ffmpeg)
