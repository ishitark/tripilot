"""dnscache: one system lookup per host, any caller shape hits the cache, IPv4 preferred."""
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dnscache

V4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 0))
V6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0))
UDP = (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("1.2.3.4", 0))


def test_one_lookup_per_host_and_v4_preferred(monkeypatch):
    calls = []

    def fake(host, port, family=0, type=0, proto=0, flags=0):
        calls.append(host)
        return [V6, V4, UDP]

    monkeypatch.setattr(dnscache, "_orig_getaddrinfo", fake)
    monkeypatch.setattr(dnscache, "_cache", {})
    a = dnscache._cached_getaddrinfo("api.example.com", 443, 0, socket.SOCK_STREAM)
    b = dnscache._cached_getaddrinfo("API.example.com", 80, socket.AF_INET, socket.SOCK_STREAM)
    assert calls == ["api.example.com"]                       # second shape hit the cache
    assert a == [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443))]  # v4 only, port filled
    assert b[0][4] == ("1.2.3.4", 80)


def test_literal_ips_and_localhost_bypass_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(dnscache, "_orig_getaddrinfo", lambda *a, **k: calls.append(a[0]) or [V4])
    monkeypatch.setattr(dnscache, "_cache", {})
    dnscache._cached_getaddrinfo("127.0.0.1", 8101)
    dnscache._cached_getaddrinfo("localhost", 8101)
    dnscache._cached_getaddrinfo("127.0.0.1", 8101)
    assert calls == ["127.0.0.1", "localhost", "127.0.0.1"]
