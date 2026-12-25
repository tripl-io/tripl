"""The SSRF predicate refuses every address that is not globally routable.

Range by range (IPv4 and IPv6 special-purpose space), and every way an IPv6
address can carry an IPv4 one: IPv4-mapped, NAT64 (well-known and local-use
prefixes), 6to4, Teredo and IPv4-compatible. A wrapper around a private IPv4
address is judged by that address; the 6to4 and Teredo ranges are refused as a
whole, public payload or not, because neither is globally routable space.
``reject_private_host`` and ``safe_http.public_address`` both stand on it.
"""

from __future__ import annotations

import ipaddress
import socket

import pytest

from tripl.alerting_validation import _embedded_ipv4, _is_blocked_ip, reject_private_host
from tripl.outbound import safe_http

NON_GLOBAL_IPV4 = [
    "0.0.0.1",  # "this network"
    "10.1.2.3",
    "100.64.0.1",  # shared address space (carrier-grade NAT, Tailscale)
    "100.100.100.200",  # Alibaba Cloud metadata
    "100.127.255.254",
    "127.0.0.1",
    "169.254.169.254",  # link-local cloud metadata
    "172.16.0.1",
    "172.31.255.254",
    "192.0.0.8",  # IETF protocol assignments
    "192.0.2.1",  # TEST-NET-1
    "192.168.1.1",
    "198.18.0.1",  # benchmarking
    "198.51.100.1",  # TEST-NET-2
    "203.0.113.1",  # TEST-NET-3
    "224.0.0.1",  # multicast
    "239.255.255.250",
    "240.0.0.1",  # reserved
    "255.255.255.255",
]

NON_GLOBAL_IPV6 = [
    "::",
    "::1",
    "fe80::1",  # link-local
    "fc00::1",  # unique local
    "fd12:3456::1",
    "fec0::1",  # site-local
    "ff02::1",  # multicast
    "ff0e::1",  # global-scope multicast is still multicast
    "2001:db8::1",  # documentation
    "3fff::1",  # documentation (RFC 9637)
    "2001:2::1",  # benchmarking
    "100::1",  # discard-only
    "64:ff9b:1::a00:1",  # local-use NAT64 (RFC 8215)
]

# Each IPv6 form that carries a private or metadata IPv4 address.
EMBEDDED_PRIVATE = [
    ("::ffff:10.0.0.1", "10.0.0.1"),  # IPv4-mapped
    ("::ffff:169.254.169.254", "169.254.169.254"),
    ("::ffff:100.100.100.200", "100.100.100.200"),
    ("64:ff9b::a00:1", "10.0.0.1"),  # NAT64 well-known prefix
    ("64:ff9b::a9fe:a9fe", "169.254.169.254"),
    ("64:ff9b::6464:64c8", "100.100.100.200"),
    ("2002:a00:1::", "10.0.0.1"),  # 6to4
    ("2002:a9fe:a9fe::", "169.254.169.254"),
    ("2001:0:4136:e378:8000:63bf:f5ff:fffe", "10.0.0.1"),  # Teredo client
    ("2001:0:4136:e378:8000:63bf:80ff:fffe", "127.0.0.1"),
    ("2001:0:4136:e378:8000:63bf:5601:5601", "169.254.169.254"),
    ("::a9fe:a9fe", "169.254.169.254"),  # IPv4-compatible
]

# Wrappers around a PUBLIC IPv4 address that are refused anyway: 6to4 and
# Teredo are not global space, and NAT64's prefix sits in reserved ::/8.
EMBEDDED_PUBLIC_STILL_REFUSED = [
    "2002:808:808::",
    "2001:0:4136:e378:8000:63bf:f7f7:f7f7",
    "64:ff9b::808:808",
]

PUBLIC = [
    "8.8.8.8",
    "1.1.1.1",
    "93.184.216.34",
    "100.128.0.1",  # just past shared address space
    "::ffff:8.8.8.8",
    "2606:4700:4700::1111",
    "2a00:1450:4001:80b::200e",
]


@pytest.mark.parametrize("address", NON_GLOBAL_IPV4 + NON_GLOBAL_IPV6)
def test_a_non_global_address_is_blocked(address: str) -> None:
    assert _is_blocked_ip(ipaddress.ip_address(address)) is True


@pytest.mark.parametrize(("address", "embedded"), EMBEDDED_PRIVATE)
def test_an_embedded_private_ipv4_is_unwrapped_and_blocked(address: str, embedded: str) -> None:
    ip = ipaddress.ip_address(address)
    assert isinstance(ip, ipaddress.IPv6Address)
    assert _embedded_ipv4(ip) == ipaddress.IPv4Address(embedded)
    assert _is_blocked_ip(ip) is True


@pytest.mark.parametrize("address", EMBEDDED_PUBLIC_STILL_REFUSED)
def test_a_non_global_wrapper_of_a_public_ipv4_is_still_blocked(address: str) -> None:
    assert _is_blocked_ip(ipaddress.ip_address(address)) is True


@pytest.mark.parametrize("address", PUBLIC)
def test_a_public_address_is_allowed(address: str) -> None:
    assert _is_blocked_ip(ipaddress.ip_address(address)) is False


@pytest.mark.parametrize("address", [address for address, _ in EMBEDDED_PRIVATE])
def test_reject_private_host_refuses_every_embedding_as_a_literal(address: str) -> None:
    with pytest.raises(ValueError, match="private or internal"):
        reject_private_host(address, field="Webhook URL")


def test_reject_private_host_refuses_a_name_resolving_to_a_teredo_wrapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(*_args: object, **_kwargs: object) -> object:
        return [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2001:0:4136:e378:8000:63bf:5601:5601", 0, 0, 0),
            )
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with pytest.raises(ValueError, match="private or internal"):
        reject_private_host("metadata.example.com", field="Webhook URL")


def test_public_address_refuses_a_name_resolving_to_a_nat64_wrapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        safe_http,
        "_resolve",
        lambda *_a, **_k: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("64:ff9b::a9fe:a9fe", 443))
        ],
    )
    with pytest.raises(safe_http.PrivateHostError):
        safe_http.public_address("rebind.example.com", 443, field="host")
