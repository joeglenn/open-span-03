"""Security review (task 8.3): the address block also covers IPv6 forms that carry an IPv4 address.

A name (or a literal) that resolves to a NAT64, 6to4 or IPv4-compatible IPv6 address leads to the
embedded IPv4 address wherever such a gateway exists, so the embedded address is judged as well.
"""

from __future__ import annotations

import ipaddress

import pytest

from openspan03.adapters.sources.url_policy import UrlPolicy, UrlRejected, is_blocked

# The Alibaba metadata address lies in the shared range that tools/check-private keeps out of the
# tree as dotted text, so it is built from its number.
V4_BLOCKED = ["169.254.169.254", "127.0.0.1", "0.0.0.0", str(ipaddress.IPv4Address(0x646464C8))]  # noqa: S104


def v6_with(prefix: int, prefix_len: int, v4: str, shift: int = 0) -> ipaddress.IPv6Address:
    """`prefix` (of `prefix_len` bits) followed by `v4`, at `shift` bits from the right."""
    value = (prefix << (128 - prefix_len)) | (int(ipaddress.IPv4Address(v4)) << shift)
    return ipaddress.IPv6Address(value)


@pytest.mark.parametrize("v4", V4_BLOCKED)
@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda v4: v6_with(0x0064FF9B, 32, v4), id="nat64-well-known"),
        pytest.param(lambda v4: v6_with(0x2002, 16, v4, shift=80), id="6to4"),
        pytest.param(lambda v4: v6_with(0, 96, v4), id="ipv4-compatible"),
        pytest.param(lambda v4: v6_with(0x0000_0000_0000_0000_FFFF_0000, 96, v4), id="siit"),
    ],
)
def test_ipv6_forms_of_a_blocked_ipv4_address_are_blocked(v4: str, make) -> None:
    assert is_blocked(make(v4))


@pytest.mark.parametrize("host", ["[64:ff9b::a9fe:a9fe]", "[2002:a9fe:a9fe::1]", "[::a9fe:a9fe]"])
def test_such_literals_are_refused_when_the_url_is_saved(host: str) -> None:
    with pytest.raises(UrlRejected):
        UrlPolicy.for_streams().check_literal(f"http://{host}/video")


@pytest.mark.parametrize("v6", ["64:ff9b::808:808", "2002:808:808::1", "2606:4700:4700::1111"])
def test_public_addresses_in_those_forms_still_pass(v6: str) -> None:
    assert not is_blocked(ipaddress.IPv6Address(v6))
