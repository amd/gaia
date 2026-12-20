# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud metadata addresses stay refused when private addresses are allowed."""

import ipaddress

import pytest

from gaia.agents.base.denied_effects import is_cloud_metadata_host
from gaia.web import client as web_client
from gaia.web.client import BlockedHostError, WebClient

# Every spelling of each metadata address: dotted, decimal, hex, octal,
# mixed short forms, and IPv6 carrying the IPv4 address.
METADATA_SPELLINGS = [
    "169.254.169.254",
    "2852039166",
    "0xa9fea9fe",
    "0251.0376.0251.0376",
    "[::ffff:169.254.169.254]",
    "[::ffff:a9fe:a9fe]",
    "100.100.100.200",
    "1684301000",
    "0x646464c8",
    "0x646464C8",
    "0144.0144.0144.0310",
    "100.100.25800",
    "[::ffff:100.100.100.200]",
    "[::ffff:6464:64c8]",
    "[2002:6464:64c8::1]",
    "168.63.129.16",
    "2822734096",
    "0xa83f8110",
    "0250.077.0201.020",
    "[::ffff:168.63.129.16]",
    "192.0.0.192",
    "3221225664",
    "0xc00000c0",
    "0300.0.0.0300",
    "[::ffff:192.0.0.192]",
    "[fd00:ec2::254]",
    "[FD00:EC2:0:0:0:0:0:254]",
    "[fd00:0ec2:0000::0254]",
]


@pytest.fixture
def client():
    c = WebClient()
    yield c
    c.close()


@pytest.mark.parametrize("host", METADATA_SPELLINGS)
def test_metadata_spellings_are_refused_with_private_allowed(client, host):
    with pytest.raises(BlockedHostError):
        client.validate_url(f"http://{host}/latest/meta-data/", allow_private=True)


@pytest.mark.parametrize("host", METADATA_SPELLINGS)
def test_metadata_spellings_are_refused_by_default(client, host):
    with pytest.raises(BlockedHostError):
        client.validate_url(f"http://{host}/")


@pytest.mark.parametrize(
    "ip", ["100.100.100.200", "168.63.129.16", "192.0.0.192", "fd00:ec2::254"]
)
def test_metadata_addresses_are_never_private_range(ip):
    address = ipaddress.ip_address(ip)
    assert web_client.is_private_range_ip(address) is False
    assert web_client._is_blocked_ip(address) is True


@pytest.mark.parametrize(
    "host",
    [
        "100.100.100.201",
        "100.100.100.199",
        "100.100.101.200",
        "192.0.0.191",
        "192.0.0.193",
        "0x646464c9",
        "[fd00:ec2::253]",
        "[fd00:ec2::255]",
        "[fd00:ec2::1:254]",
    ],
)
def test_neighbouring_private_addresses_pass_with_private_allowed(client, host):
    url = f"http://{host}/"
    assert client.validate_url(url, allow_private=True) == url


@pytest.mark.parametrize("host", ["168.63.129.15", "168.63.129.17", "168.63.128.16"])
def test_neighbouring_public_addresses_pass(client, host):
    url = f"http://{host}/"
    assert client.validate_url(url) == url
    assert client.validate_url(url, allow_private=True) == url


@pytest.mark.parametrize(
    "host",
    [
        "10.0.0.5",
        "172.16.4.2",
        "192.168.1.10",
        "127.0.0.1",
        "100.64.0.1",
        "3232235786",
        "0xc0a8010a",
        "[::ffff:192.168.1.10]",
        "[fd12:3456::1]",
        "[::1]",
    ],
)
def test_private_addresses_pass_with_private_allowed(client, host):
    url = f"http://{host}/"
    assert client.validate_url(url, allow_private=True) == url


@pytest.mark.parametrize("host", ["10.0.0.5", "0xc0a8010a", "[fd12:3456::1]"])
def test_private_addresses_stay_refused_by_default(client, host):
    with pytest.raises(BlockedHostError):
        client.validate_url(f"http://{host}/")


@pytest.mark.parametrize(
    "hostname, dotted",
    [
        ("1684301000", "100.100.100.200"),
        ("0x646464c8", "100.100.100.200"),
        ("0144.0144.0144.0310", "100.100.100.200"),
        ("100.100.25800", "100.100.100.200"),
        ("100.6579400", "100.100.100.200"),
        ("example.com", None),
        ("256.1.1.1", None),
        ("4294967296", None),
        ("08.1.1.1", None),
    ],
)
def test_numeric_ipv4_reads_every_spelling(hostname, dotted):
    assert web_client._numeric_ipv4(hostname) == dotted


@pytest.mark.parametrize("ip", sorted(map(str, web_client.CLOUD_METADATA_ADDRESSES)))
def test_shell_and_browser_metadata_list_matches_the_web_client(ip):
    assert is_cloud_metadata_host(ip) is True
