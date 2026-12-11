"""The SSRF guard refuses every address that is not on the public internet.

``reject_private_host`` listed what to block (private, loopback, link-local,
reserved, multicast, unspecified), and 100.64.0.0/10 is none of those: shared
address space (RFC 6598) used by carrier-grade NAT, Tailscale peers and cloud
metadata (Alibaba Cloud's at 100.100.100.200). A tenant could aim a webhook,
Jira, SSO issuer or warehouse host there on a hosted instance. The guard now
refuses anything not globally routable, an IPv4 address written as IPv6
included, and IPv6 site-local fec0::/10 and reserved space (::/8, 4000::/2),
which Python counts as global.
"""

from __future__ import annotations

import socket

import pytest

from tripl.alerting_validation import reject_private_host

BLOCKED = [
    "100.100.100.200",  # Alibaba Cloud metadata
    "100.64.0.1",
    "100.127.255.254",
    "::ffff:100.64.0.1",
    "[::ffff:100.100.100.200]",
    "::ffff:10.0.0.1",
    "fec0::1",  # IPv6 site-local, deprecated but still routed on some networks
    "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
    "64:ff9b::6464:64c8",  # NAT64 of 100.100.100.200
    "2002:a00:1::1",  # 6to4 of 10.0.0.1
    "10.0.0.1",
    "169.254.169.254",
    "127.0.0.1",
    "::1",
    # IPv6 reserved space Python counts as global; refused as on main
    "::127.0.0.1",  # IPv4-compatible loopback
    "::a9fe:a9fe",  # IPv4-compatible 169.254.169.254
    "::10.0.0.1",
    "4000::1",
    "5f00::1",
]

ALLOWED = ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111", "::ffff:1.1.1.1", "100.128.0.1"]


@pytest.mark.parametrize("host", BLOCKED)
def test_a_non_public_literal_is_refused(host: str) -> None:
    with pytest.raises(ValueError, match="private or internal"):
        reject_private_host(host, field="Webhook URL")


@pytest.mark.parametrize("host", ALLOWED)
def test_a_public_literal_passes(host: str) -> None:
    reject_private_host(host, field="Webhook URL")


def test_a_name_resolving_into_shared_address_space_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(host: object, *_args: object, **_kwargs: object) -> object:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.100.100.200", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with pytest.raises(ValueError, match="private or internal"):
        reject_private_host("metadata.internal.test", field="Webhook URL")
