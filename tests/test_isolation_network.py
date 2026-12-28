"""The production gateway, with fixture-only socket routing, not an Internet dependency."""

import socket
import threading

import pytest

from zoro.isolation import guest


@pytest.mark.parametrize(
    "line",
    [
        b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n",
        b"CONNECT api.example.com:80 HTTP/1.1\r\n\r\n",
        b"CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n",
        b"GET https://api.example.com HTTP/1.1\r\n\r\n",
        b"CONNECT api.example.com@evil.example:443 HTTP/1.1\r\n\r\n",
    ],
)
def test_gateway_denies_unregistered_destinations_and_protocols(line):
    with pytest.raises(ValueError):
        guest.destination(line, ("api.example.com",))


@pytest.mark.parametrize(
    "addresses", [("127.0.0.1",), ("169.254.169.254",), ("8.8.8.8", "10.0.0.1"), ("::1",), ()]
)
def test_gateway_rejects_private_mixed_and_empty_dns(monkeypatch, addresses):
    monkeypatch.setattr(
        guest.socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses
        ],
    )
    with pytest.raises(ValueError):
        guest.public_addresses("api.example.com", 443)


def test_gateway_pins_the_checked_numeric_address_and_does_not_resolve_again(monkeypatch):
    seen = []
    monkeypatch.setattr(
        guest.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))],
    )
    assert guest.public_addresses("api.example.com", 443) == ("8.8.8.8",)

    # Positive data-effect control: the production tunnel transfers bytes through real
    # connected sockets. Only the upstream socket constructor is fixture-routed locally.
    client, broker_client = socket.socketpair()
    broker_upstream, server = socket.socketpair()
    original_socket = socket.socket

    class RoutedSocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            broker_upstream.close()

        def settimeout(self, timeout):
            broker_upstream.settimeout(timeout)

        def connect(self, address):
            seen.append(address)

        def sendall(self, data):
            broker_upstream.sendall(data)

        def recv(self, size):
            return broker_upstream.recv(size)

        def fileno(self):
            return broker_upstream.fileno()

    monkeypatch.setattr(guest.socket, "socket", lambda *a, **k: RoutedSocket())
    errors = []

    def run():
        try:
            guest.tunnel(broker_client, ("api.example.com",))
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        client.settimeout(2)
        server.settimeout(2)
        client.sendall(b"CONNECT api.example.com:443 HTTP/1.1\r\n\r\n")
        assert b"200 Connection Established" in client.recv(4096)
        client.sendall(b"REQUEST_SENTINEL")
        assert server.recv(4096) == b"REQUEST_SENTINEL"
        server.sendall(b"RESPONSE_SENTINEL")
        assert client.recv(4096) == b"RESPONSE_SENTINEL"
    finally:
        client.close()
        server.close()
        thread.join(timeout=3)
        monkeypatch.setattr(guest.socket, "socket", original_socket)
    assert not thread.is_alive() and not errors
    assert seen == [("8.8.8.8", 443)]


def test_dns_rebinding_has_teeth(monkeypatch):
    monkeypatch.setattr(
        guest.socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))],
    )
    with pytest.raises(ValueError):
        guest.public_addresses("api.example.com", 443)
    # Removing global-address validation admits the exact forbidden effect.
    monkeypatch.setattr(guest, "public_addresses", lambda *a: ("10.0.0.1",))
    assert guest.public_addresses("api.example.com", 443) == ("10.0.0.1",)
