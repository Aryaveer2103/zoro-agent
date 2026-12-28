"""Deterministic destination checks; browser integration lives in test_browser_trust.py."""

import socket

import pytest

from zoro.tools.base import ToolCall, ToolError
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.browser.trust import DestinationTrust
from zoro.tools.registry import ToolRegistry


async def _answers(monkeypatch, answer):
    async def lookup(self, host, port):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, ip) for ip in answer]

    monkeypatch.setattr(DestinationTrust, "_lookup", lookup)


@pytest.mark.parametrize("scheme", ["http", "https", "HtTp"])
async def test_public_http_destinations_are_allowed(monkeypatch, scheme):
    await _answers(monkeypatch, ["93.184.215.14"])
    destination = await DestinationTrust().check(f"{scheme}://Example.COM./page")
    assert destination.host == "example.com"
    assert destination.address == "93.184.215.14"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost",
        "http://localhost.",
        "http://a.localhost",
        "http://127.0.0.1",
        "http://127.1",
        "http://2130706433",
        "http://0x7f000001",
        "http://[::1]",
        "http://[::ffff:127.0.0.1]",
        "http://10.1.2.3",
        "http://172.16.1.2",
        "http://192.168.1.2",
        "http://169.254.1.2",
        "http://169.254.169.254",
        "http://[fe80::1]",
        "http://[fc00::1]",
        "http://0.0.0.0",
        "http://255.255.255.255",
        "http://user@public.test",
        "http://:pass@public.test",
        "http://@public.test",
        "file:///etc/passwd",
        "ftp://public.test",
        "data:text/plain,hello",
        "javascript:alert(1)",
        "blob:https://public.test/x",
        "about:blank",
        "chrome://settings",
        "ws://public.test",
        "http://",
        "//public.test",
        "http://public.test:bad",
        "http://public.test:99999",
        "http://public.test\\@127.0.0.1",
    ],
)
async def test_untrusted_or_ambiguous_destination_is_rejected(monkeypatch, url):
    await _answers(monkeypatch, ["127.0.0.1"])
    with pytest.raises(ToolError) as blocked:
        await DestinationTrust().check(url)
    assert blocked.value.code in {"network_trust_blocked", "invalid_url"}


@pytest.mark.parametrize("answers", [["127.0.0.1"], ["93.184.215.14", "10.0.0.1"]])
async def test_all_dns_answers_must_be_public(monkeypatch, answers):
    await _answers(monkeypatch, answers)
    with pytest.raises(ToolError) as blocked:
        await DestinationTrust().check("https://public.test/")
    assert blocked.value.code == "network_trust_blocked"


@pytest.mark.parametrize(
    "answers",
    [
        ["224.0.0.1"],
        ["239.255.255.250"],
        ["ff02::1"],
        ["ff05::1"],
        ["64:ff9b::8.8.8.8"],
        ["::ffff:0:127.0.0.1"],
    ],
)
async def test_multicast_and_reserved_global_addresses_are_rejected(monkeypatch, answers):
    # is_global is True for IPv4/IPv6 multicast and for translation prefixes
    # such as NAT64; the trust policy must still reject them.
    await _answers(monkeypatch, answers)
    with pytest.raises(ToolError) as blocked:
        await DestinationTrust().check("https://public.test/")
    assert blocked.value.code == "network_trust_blocked"


@pytest.mark.parametrize("address", ["8.8.8.8", "::ffff:8.8.8.8", "2606:4700:4700::1111"])
async def test_globally_routable_unicast_addresses_remain_allowed(monkeypatch, address):
    await _answers(monkeypatch, [address])
    destination = await DestinationTrust().check("https://public.test/")
    assert destination.address == address


async def test_dns_failure_fails_closed(monkeypatch):
    async def fail(self, host, port):
        raise OSError("private resolver detail")

    monkeypatch.setattr(DestinationTrust, "_lookup", fail)
    with pytest.raises(ToolError) as blocked:
        await DestinationTrust().check("https://public.test/")
    assert blocked.value.code == "network_trust_blocked"
    assert "private resolver detail" not in str(blocked.value)


async def test_explicit_destination_override_is_exact(monkeypatch):
    await _answers(monkeypatch, ["127.0.0.1"])
    trust = DestinationTrust(("http://127.0.0.1:8080",))
    assert (await trust.check("http://127.0.0.1:8080/path")).address == "127.0.0.1"
    with pytest.raises(ToolError, match="trust"):
        await trust.check("http://127.0.0.1:8081/path")
    with pytest.raises(ToolError, match="trust"):
        await trust.check("https://127.0.0.1:8080/path")


async def test_unicode_hostname_is_resolved_as_idna(monkeypatch):
    await _answers(monkeypatch, ["93.184.215.14"])
    destination = await DestinationTrust().check("https://bücher.example/")
    assert destination.host == "xn--bcher-kva.example"


def test_model_tool_arguments_cannot_add_trusted_destinations():
    registry = ToolRegistry()
    register_browser_tools(registry, browser=object())
    with pytest.raises(ToolError) as invalid:
        registry.prepare(
            ToolCall(
                name="browser.navigate",
                arguments={
                    "url": "http://127.0.0.1",
                    "trusted_destinations": ["http://127.0.0.1:80"],
                },
            )
        )
    assert invalid.value.code == "invalid_arguments"
