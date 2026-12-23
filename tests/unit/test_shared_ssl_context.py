# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The TLS context GAIA's clients share still refuses a bad certificate."""

import asyncio
import datetime
import http.server
import ipaddress
import ssl
import subprocess
import sys
import textwrap
import threading

import httpx
import pytest

from gaia import tls

pytestmark = pytest.mark.allow_network


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    tls._client_ssl_context.cache_clear()
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    yield
    tls._client_ssl_context.cache_clear()


@pytest.fixture(scope="module")
def https_server(tmp_path_factory):
    """``(url, certificate path)`` of an HTTPS server no one vouches for."""
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder = tmp_path_factory.mktemp("https")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (folder / "cert.pem").write_bytes(certificate.public_bytes(pem))
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            pem,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    class Server(http.server.ThreadingHTTPServer):
        def handle_error(self, *_args):
            pass  # a refused handshake is what these tests want

    context = tls.stock_ssl_context(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    server = Server(("127.0.0.1", 0), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_port}", str(folder / "cert.pem")
    server.shutdown()
    server.server_close()


async def _get(url):
    async with httpx.AsyncClient(verify=await tls.client_ssl_context()) as client:
        return await client.get(url)


def test_an_untrusted_certificate_is_refused(https_server):
    url, _ = https_server
    for _ in range(2):  # the second call reuses the context
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            asyncio.run(_get(url))
    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        httpx.get(url, verify=tls.blocking_verify(url))


def test_the_os_trust_store_context_still_refuses_and_is_shared(https_server):
    """As GAIA's processes run: truststore injected, two event loops in turn."""
    pytest.importorskip("truststore")
    url, _ = https_server
    script = textwrap.dedent("""
        import asyncio, sys, httpx
        from gaia import tls
        assert tls.use_os_trust_store()
        shared = tls._client_ssl_context()
        assert type(shared).__module__.startswith("truststore"), type(shared)

        async def get():
            async with httpx.AsyncClient(verify=await tls.client_ssl_context()) as c:
                await c.get(sys.argv[1])

        for _ in range(2):
            try:
                asyncio.run(get())
            except httpx.ConnectError:
                print("refused")
        """)
    done = subprocess.run(
        [sys.executable, "-c", script, url],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.stdout.split() == ["refused", "refused"], done.stderr


def test_ssl_cert_file_is_honoured(https_server, monkeypatch):
    url, certificate = https_server
    monkeypatch.setenv("SSL_CERT_FILE", certificate)
    assert asyncio.run(_get(url)).status_code == 200


def test_a_blocking_https_call_never_shares_the_context():
    """truststore holds a context's lock through a whole blocking handshake."""
    assert tls.blocking_verify("https://example.test/api/v1") is True
    assert tls.blocking_verify("HTTP://127.0.0.1:1/api/v1") is tls._client_ssl_context()
