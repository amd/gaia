# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A headless Windows session gets an actionable error, not a pywin32 traceback."""

from __future__ import annotations

import pytest

from gaia.connectors import keyring_access, store


class FakePywintypesError(Exception):
    """Shaped like ``pywintypes.error``: ``(winerror, funcname, strerror)``."""

    def __init__(self, winerror, funcname, strerror):
        super().__init__(winerror, funcname, strerror)
        self.winerror = winerror
        self.funcname = funcname
        self.strerror = strerror


def _raise(error):
    def fn(*_args, **_kwargs):
        raise error

    return fn


@pytest.fixture(autouse=True)
def strong_backend(monkeypatch):
    store.retry_keyring()
    monkeypatch.setattr(store, "verify_keyring_backend", lambda: None)
    yield
    store.retry_keyring()


def _no_logon_session():
    return FakePywintypesError(
        1312, "CredRead", "A specified logon session does not exist."
    )


def test_reading_a_secret_raises_an_actionable_connectors_error(monkeypatch):
    monkeypatch.setattr(store.keyring, "get_password", _raise(_no_logon_session()))
    with pytest.raises(store.ConnectorsError) as info:
        store.peek_secret("provider:fireworks")
    message = str(info.value)
    assert "no credential store in this session" in message
    assert "signed-in desktop session" in message
    assert "amd-gaia.ai/docs/security/connections" in message
    assert isinstance(info.value.__cause__, keyring_access.NoLogonSessionError)
    assert store.keyring_refusal() is None


@pytest.mark.parametrize(
    "call, attr",
    [
        (lambda: keyring_access.read("svc", "u"), "get_password"),
        (lambda: keyring_access.read_for_delete("svc", "u"), "get_password"),
        (lambda: keyring_access.write("svc", "u", "v"), "set_password"),
        (lambda: keyring_access.delete("svc", "u"), "delete_password"),
    ],
)
def test_every_keyring_call_raises_a_keyring_error(monkeypatch, call, attr):
    monkeypatch.setattr(keyring_access.keyring, attr, _raise(_no_logon_session()))
    monkeypatch.setattr(keyring_access, "check_delete", lambda: None)
    with pytest.raises(keyring_access.errors.KeyringError):
        call()


def test_other_windows_errors_pass_through(monkeypatch):
    other = FakePywintypesError(5, "CredRead", "Access is denied.")
    monkeypatch.setattr(keyring_access.keyring, "get_password", _raise(other))
    with pytest.raises(FakePywintypesError):
        keyring_access.read("svc", "u")


def test_keyring_errors_pass_through_unchanged(monkeypatch):
    locked = keyring_access.errors.KeyringLocked("locked")
    monkeypatch.setattr(keyring_access.keyring, "get_password", _raise(locked))
    with pytest.raises(keyring_access.errors.KeyringLocked):
        keyring_access.read("svc", "u")
