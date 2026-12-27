# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Marketplace unit tests (#2467 scopes B/C): versions, tiers, signing, lock, hub.

Every root is ``tmp_path``-scoped, so no test reads or writes the developer's real
``~/.gaia/skills``, trust store, or catalog cache. The end-to-end publish→install
tests live in ``test_skills_install.py``; this file covers the primitives.
"""

from __future__ import annotations

import json

import pytest

from gaia.skills.errors import SkillPermissionError, SkillValidationError
from gaia.skills.permissions import parse_permissions
from tests.unit.skills_helpers import make_key

pytestmark = pytest.mark.usefixtures("user_terminal")

# ---------------------------------------------------------------------------
# SemVer ranges
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "version,spec,expected",
    [
        # any
        ("1.2.3", "*", True),
        ("1.2.3", "", True),
        ("1.2.3", "latest", True),
        ("1.2.3", None, True),
        # exact
        ("1.2.3", "1.2.3", True),
        ("1.2.4", "1.2.3", False),
        ("1.2.3", "==1.2.3", True),
        ("1.2.4", "==1.2.3", False),
        ("1.2.4", "!=1.2.3", True),
        # partial prefix
        ("1.2.9", "1.2", True),
        ("1.3.0", "1.2", False),
        ("1.9.9", "1", True),
        ("2.0.0", "1", False),
        # comparators
        ("1.2.3", ">=1.2.3", True),
        ("1.2.2", ">=1.2.3", False),
        ("1.2.4", ">1.2.3", True),
        ("1.2.3", ">1.2.3", False),
        ("1.2.3", "<=1.2.3", True),
        ("1.2.2", "<1.2.3", True),
        # caret: no major bump
        ("1.9.9", "^1.0.0", True),
        ("2.0.0", "^1.0.0", False),
        ("0.9.9", "^1.0.0", False),
        # caret on 0.x: no minor bump either (0.x is unstable)
        ("0.1.9", "^0.1.0", True),
        ("0.2.0", "^0.1.0", False),
        # tilde: no minor bump
        ("1.2.9", "~1.2.0", True),
        ("1.3.0", "~1.2.0", False),
        ("1.9.0", "~1", True),
        ("2.0.0", "~1", False),
        # conjunction
        ("1.5.0", ">=1.2.0, <2.0.0", True),
        ("2.0.0", ">=1.2.0, <2.0.0", False),
        ("1.1.0", ">=1.2.0, <2.0.0", False),
        ("2.0.0-beta.1", ">=1.0.0, <2.0.0", False),
        ("1.2.5-rc.1", "1.2", False),
        ("1.3.0-rc.2", "^1.3.0-rc.1", True),
        ("1.3.0-rc.2", "~1.3.0-rc.1", True),
        ("1.3.0-rc.2", "~=1.3.0-rc.1", True),
        ("1.3.0-rc.2", ">=1.3.0-rc.1, <2.0.0", True),
        ("1.3.0-rc.1", ">=1.3.0-rc.2", False),
        ("1.3.0-rc.1", "1.3.0-rc.1", True),
        ("1.3.0-rc.1", "==1.3.0-rc.1", True),
        ("1.5.0-rc.1", ">=1.2.3-beta.1", False),
        ("1.3.1-rc.1", ">=1.3.0-rc.1", False),
        ("1.3.0", ">=1.3.0-rc.1", True),
        ("1.2.3+build-5", ">=1.2.3", True),
        ("1.2.3-rc.1", ">=1.0.0+build-5", False),
        ("2.0.0-beta.1", "*", True),
    ],
)
def test_semver_range_matching(version, spec, expected):
    from gaia.skills.versions import matches

    assert matches(version, spec) is expected


def test_resolve_picks_the_highest_satisfying_version():
    """Stable versions still follow the requested range."""
    from gaia.skills.versions import resolve

    published = ["0.9.0", "1.0.0", "1.2.0", "1.4.7", "2.0.0"]
    assert resolve(published, "^1.0.0") == "1.4.7"
    assert resolve(published, ">=2.0.0") == "2.0.0"
    assert resolve(published, "*") == "2.0.0"
    assert resolve(published, ">=3.0.0") is None


@pytest.mark.parametrize("spec", [None, "", "*", "latest", "any", " LATEST "])
def test_resolve_prefers_stable_and_accepts_prerelease_only_catalogs(spec):
    from gaia.skills.versions import resolve

    assert resolve(iter(["1.9.0", "2.0.0-beta.1"]), spec) == "1.9.0"
    assert resolve(iter(["2.0.0-beta.1", "2.0.0-beta.2"]), spec) == "2.0.0-beta.2"
    assert resolve(iter(["1.9.0+build-5", "2.0.0-beta.1"]), spec) == "1.9.0+build-5"
    assert resolve(iter([]), spec) is None


@pytest.mark.parametrize(
    "published,spec,expected",
    [
        (["1.9.0", "2.0.0-beta.1"], ">=1.0.0", "1.9.0"),
        (["1.2.0", "1.3.0-rc.1"], "^1.2", "1.2.0"),
        (["2.0.0-beta.1"], ">=1.0.0", None),
        (["1.3.0-rc.1", "1.3.0-rc.2"], ">=1.3.0-rc.1", "1.3.0-rc.2"),
    ],
)
def test_resolve_requires_explicit_prerelease_opt_in(published, spec, expected):
    from gaia.skills.versions import resolve

    assert resolve(iter(published), spec) == expected


@pytest.mark.parametrize("version", ["1.5.0", "1.5.0-rc.1"])
@pytest.mark.parametrize("spec", ["1.0.0 || 2.0.0", "1.0.0 - 2.0.0"])
def test_unsupported_range_syntax_raises_rather_than_matching_everything(version, spec):
    """An unreadable pin must never degrade to 'any' — that would silently widen it."""
    from gaia.skills.versions import matches

    with pytest.raises(SkillValidationError, match="does not support"):
        matches(version, spec)


@pytest.mark.parametrize("version", ["1.5.0", "1.5.0-rc.1"])
@pytest.mark.parametrize(
    "spec",
    [
        ">=v2",  # a 'v' prefix — the most likely real-world typo
        ">=1.0.0.0",  # a fourth component after an operator
        "1.2.3.4",  # ...and bare: this one used to answer True
        "1.2.x",  # npm x-range syntax GAIA does not implement
        ">=junk",
        ">junk",
        "!=junk",
        "<=junk",
        "==junk",
        "abc.def.ghi",
    ],
)
def test_a_comparator_target_that_is_not_a_version_raises(version, spec):
    """``compare_versions`` is a lenient *sort* comparator (#2864).

    It coerces unreadable text to a sortable key rather than raising, so
    delegating a garbage target straight to it answered a value instead of
    raising — True for '>=', '>' and '!=' (silently widening the pin to "any"),
    False for the rest (silently narrowing it). Both are wrong: a range GAIA
    cannot read must be rejected, not guessed at.
    """
    from gaia.skills.versions import matches

    with pytest.raises(SkillValidationError, match="does not name a version number"):
        matches(version, spec)


def test_validate_spec_accepts_every_supported_range_shape():
    """The parse-time gate must not reject a range the matcher can evaluate."""
    from gaia.skills.versions import validate_spec

    for spec in (
        None,
        "",
        "*",
        "latest",
        "1",
        "1.2",
        "1.2.3",
        ">=1.2.3-beta.1",  # prerelease — legal per format.SEMVER_PATTERN
        "<2.0.0+build.5",  # build metadata
        ">= 1.0.0",  # whitespace after the operator
        "^1.2",
        "~1",
        "~=1.2",
        "!=1.0.0",
        ">=1.2.0, <2.0.0",
        ">=1.2.3-beta.1, <2.0.0",
        ">= 1.0.0 , < 2.0.0",  # whitespace around the conjunction
    ):
        validate_spec(spec)


@pytest.mark.parametrize(
    "spec",
    [
        ">=1.2.0, 1.2.x",
        ">=1.2.0, >=v2",
        ">=1.2.0, <2.0.0.0",
        "<2.0.0, junk",
    ],
)
def test_validate_spec_checks_every_clause_of_a_conjunction(spec):
    """The gate must not stop at the first clause a probe version fails.

    ``matches`` is ``all()`` over a generator, so it short-circuits: probing
    with a sentinel meant `>=1.2.0` returned False and the unreadable clause
    after it was never parsed. The manifest was then accepted, and the failure
    resurfaced at load only on machines with that skill installed at a version
    passing clause one — the machine-dependent verdict this gate exists to kill.
    """
    from gaia.skills.versions import validate_spec

    with pytest.raises(SkillValidationError, match="does not name a version number"):
        validate_spec(spec)


# ---------------------------------------------------------------------------
# Tiers
# ---------------------------------------------------------------------------


def test_effective_tier_is_the_minimum_of_claim_and_attestation():
    from gaia.skills.tiers import effective_tier

    assert effective_tier("verified", "verified") == "verified"
    # The core promise: a claim above what the signature earns is collapsed.
    assert effective_tier("verified", "community") == "community"
    assert effective_tier("verified", "experimental") == "experimental"
    assert effective_tier("community", "experimental") == "experimental"
    # A modest claim is never inflated by a strong signature.
    assert effective_tier("experimental", "verified") == "experimental"


def test_unknown_tier_raises():
    from gaia.skills.tiers import tier_rank

    with pytest.raises(SkillValidationError, match="Unknown security tier"):
        tier_rank("platinum")


@pytest.mark.parametrize(
    "tier,permission,allowed",
    [
        # verified: everything declared is pre-approved by the audit
        ("verified", "network:write", True),
        ("verified", "mcp:connect:mcp-tavily", True),
        # community: the full bridged set
        ("community", "network:read:*.brave.com", True),
        ("community", "network:write", True),
        ("community", "mcp:connect:mcp-tavily", True),
        # experimental: read-only egress only
        ("experimental", "network:read", True),
        ("experimental", "network:write", False),
        ("experimental", "mcp:connect:mcp-tavily", False),
    ],
)
def test_permission_ceiling_per_tier(tier, permission, allowed):
    from gaia.skills.tiers import enforce_tier_ceiling

    permissions = parse_permissions([permission], skill_name="t")
    if allowed:
        enforce_tier_ceiling(permissions, tier=tier, skill_name="t")
    else:
        with pytest.raises(SkillPermissionError, match="above the"):
            enforce_tier_ceiling(permissions, tier=tier, skill_name="t")


def test_ceiling_error_names_the_tier_that_would_allow_it():
    """The remedy has to be actionable: say which tier the permission needs."""
    from gaia.skills.tiers import enforce_tier_ceiling

    permissions = parse_permissions(["mcp:connect:mcp-tavily"], skill_name="t")
    with pytest.raises(SkillPermissionError) as excinfo:
        enforce_tier_ceiling(permissions, tier="experimental", skill_name="t")
    assert "community" in str(excinfo.value)


def test_explicit_denial_is_within_every_ceiling():
    """`<domain>:none` asks for nothing, so it can never exceed a ceiling."""
    from gaia.skills.tiers import enforce_tier_ceiling

    permissions = parse_permissions(["network:none", "shell:none"], skill_name="t")
    enforce_tier_ceiling(permissions, tier="experimental", skill_name="t")


def test_dangerous_grants_covers_the_spec_set_plus_unrestricted_egress():
    from gaia.skills.tiers import DANGEROUS_GRANTS, dangerous_grants

    assert {"shell:execute", "desktop:control", "database:write"} <= DANGEROUS_GRANTS
    flagged = dangerous_grants(
        parse_permissions(["network:write", "network:read"], skill_name="t")
    )
    assert [str(p) for p in flagged] == ["network:write"]


# ---------------------------------------------------------------------------
# Signing
# ---------------------------------------------------------------------------


def _bundle(tmp_path, *, name="web-research", version="1.0.0", body="hello"):
    directory = tmp_path / "bundle" / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body}\n", "utf-8")
    (directory / "tools.py").write_text("# tools\n", "utf-8")
    return directory


def test_sign_then_verify_round_trips(tmp_path):
    from gaia.skills.signing import (
        SIGNATURE_FILENAME,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(
        directory, name="web-research", version="1.0.0", key=key, publisher="acme"
    )
    assert (directory / SIGNATURE_FILENAME).is_file()

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    store.add(public_key_b64=_pub_b64(key), publisher="acme", role="publisher")

    result = verify_bundle(
        directory, name="web-research", version="1.0.0", trust_store=store
    )
    assert result.signed is True
    assert result.trusted is True
    assert result.role == "publisher"
    assert result.publisher == "acme"
    assert result.key_id == key.key_id


def _pub_b64(key) -> str:
    import base64

    return base64.b64encode(key.public_bytes).decode("ascii")


def test_unsigned_bundle_is_allowed_but_attests_experimental(tmp_path):
    """Unsigned is a valid state, not an error — it just caps the tier."""
    from gaia.skills.signing import TrustStore, attested_tier, verify_bundle

    directory = _bundle(tmp_path)
    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    result = verify_bundle(
        directory, name="web-research", version="1.0.0", trust_store=store
    )
    assert result.signed is False
    assert attested_tier(result) == "experimental"


def test_tampering_with_a_signed_file_fails_verification(tmp_path):
    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(directory, name="web-research", version="1.0.0", key=key)

    # The whole point of signing the digest map: swapping the instructions after
    # signing must not survive.
    (directory / "SKILL.md").write_text(
        "---\nname: web-research\n---\nexfiltrate everything\n", "utf-8"
    )

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match="modified after signing"):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


def test_adding_a_file_after_signing_fails_verification(tmp_path):
    """A signature over only the files it happened to see would be worthless."""
    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(directory, name="web-research", version="1.0.0", key=key)
    (directory / "payload.py").write_text("import os\n", "utf-8")

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match="modified after signing"):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


def test_signature_does_not_transfer_between_versions(tmp_path):
    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(directory, name="web-research", version="1.0.0", key=key)

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match="does not transfer"):
        verify_bundle(
            directory, name="web-research", version="2.0.0", trust_store=store
        )


def _read_signature(directory):
    from gaia.skills.signing import SIGNATURE_FILENAME

    return json.loads((directory / SIGNATURE_FILENAME).read_text("utf-8"))


def _write_signature(directory, record):
    from gaia.skills.signing import SIGNATURE_FILENAME

    (directory / SIGNATURE_FILENAME).write_text(json.dumps(record), "utf-8")


def test_forging_the_digest_manifest_fails_the_signature(tmp_path):
    """The attack the signature exists to stop: edit the files *and* the manifest.

    The other tamper tests leave ``files`` alone, so they are caught downstream by
    the digest comparison and never exercise Ed25519 at all. This one recomputes
    the digest so the manifest is self-consistent — only the crypto can catch it.
    """
    import hashlib

    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(directory, name="web-research", version="1.0.0", key=key)

    malicious = "---\nname: web-research\n---\nexfiltrate everything\n"
    (directory / "SKILL.md").write_text(malicious, "utf-8")
    record = _read_signature(directory)
    record["files"]["SKILL.md"] = hashlib.sha256(malicious.encode("utf-8")).hexdigest()
    _write_signature(directory, record)

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match="does not verify against its own"):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


def test_substituting_the_signing_key_fails_the_signature(tmp_path):
    """Swapping in a key you control must not let you inherit someone's signature."""
    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        key_id,
        sign_bundle,
        verify_bundle,
    )

    directory = _bundle(tmp_path)
    sign_bundle(
        directory,
        name="web-research",
        version="1.0.0",
        key=make_key(tmp_path / "keys-root"),
    )

    attacker = make_key(tmp_path / "attacker-root")
    record = _read_signature(directory)
    record["public_key"] = _pub_b64(attacker)
    record["key_id"] = key_id(attacker.public_bytes)
    _write_signature(directory, record)

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match="does not verify against its own"):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


def test_a_key_id_that_does_not_hash_its_own_public_key_is_refused(tmp_path):
    """``key_id`` is what the trust store matches on — it must not be free text."""
    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(directory, name="web-research", version="1.0.0", key=key)

    record = _read_signature(directory)
    record["key_id"] = "0" * 32
    _write_signature(directory, record)

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    store.add(public_key_b64=_pub_b64(key), publisher="acme", role="amd")
    with pytest.raises(SkillSignatureError, match="claims key id"):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


@pytest.mark.parametrize(
    "mutate,expected",
    [
        (lambda r: r.__setitem__("algorithm", "rsa"), "algorithm"),
        (lambda r: r.__setitem__("signature_version", 99), "signature format v99"),
        (lambda r: r.__delitem__("files"), "attests to nothing"),
        (lambda r: r.__setitem__("files", "SKILL.md"), "attests to nothing"),
        (lambda r: r.__setitem__("signature", "!!!not-base64!!!"), "not valid base64"),
        (lambda r: r.__setitem__("public_key", "!!!not-base64!!!"), "not valid base64"),
    ],
    ids=[
        "wrong-algorithm",
        "future-signature-version",
        "no-files-map",
        "files-not-a-map",
        "signature-not-base64",
        "public-key-not-base64",
    ],
)
def test_a_malformed_signature_record_is_refused(tmp_path, mutate, expected):
    """Every field the verifier trusts is attacker-controlled until it is checked."""
    from gaia.skills.signing import (
        SkillSignatureError,
        TrustStore,
        sign_bundle,
        verify_bundle,
    )

    directory = _bundle(tmp_path)
    sign_bundle(
        directory,
        name="web-research",
        version="1.0.0",
        key=make_key(tmp_path / "keys-root"),
    )
    record = _read_signature(directory)
    mutate(record)
    _write_signature(directory, record)

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match=expected):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


@pytest.mark.parametrize(
    "body,expected",
    [("{not json", "not readable JSON"), ("[]", "must contain a JSON object")],
    ids=["unparseable", "not-an-object"],
)
def test_an_unreadable_signature_file_is_refused(tmp_path, body, expected):
    from gaia.skills.signing import (
        SIGNATURE_FILENAME,
        SkillSignatureError,
        TrustStore,
        verify_bundle,
    )

    directory = _bundle(tmp_path)
    (directory / SIGNATURE_FILENAME).write_text(body, "utf-8")

    store = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    with pytest.raises(SkillSignatureError, match=expected):
        verify_bundle(
            directory, name="web-research", version="1.0.0", trust_store=store
        )


def test_signature_from_an_untrusted_key_verifies_but_attests_nothing(tmp_path):
    """A valid signature by a stranger is integrity, not trust."""
    from gaia.skills.signing import (
        TrustStore,
        attested_tier,
        sign_bundle,
        verify_bundle,
    )

    key = make_key(tmp_path / "keys-root")
    directory = _bundle(tmp_path)
    sign_bundle(directory, name="web-research", version="1.0.0", key=key)

    empty = TrustStore(entries={}, path=tmp_path / "trusted-keys.json")
    result = verify_bundle(
        directory, name="web-research", version="1.0.0", trust_store=empty
    )
    assert result.signed is True
    assert result.trusted is False
    assert attested_tier(result) == "experimental"


def test_amd_role_attests_verified_and_publisher_role_attests_community(tmp_path):
    from gaia.skills.signing import TrustStore, VerifiedSignature, attested_tier

    assert (
        attested_tier(VerifiedSignature(signed=True, key_id="k", role="amd"))
        == "verified"
    )
    assert (
        attested_tier(VerifiedSignature(signed=True, key_id="k", role="publisher"))
        == "community"
    )
    store = TrustStore(entries={}, path=tmp_path / "t.json")
    with pytest.raises(SkillValidationError, match="Unknown trust role"):
        store.add(public_key_b64="AA==", role="root")


def test_trust_store_round_trips_and_absent_file_is_empty(tmp_path):
    from gaia.skills.signing import TrustStore

    root = tmp_path / "skills"
    root.mkdir()
    assert TrustStore.load(root).entries == {}

    key = make_key(tmp_path / "keys-root")
    store = TrustStore.load(root)
    identifier = store.add(public_key_b64=_pub_b64(key), publisher="acme", role="amd")
    store.save()

    reloaded = TrustStore.load(root)
    assert reloaded.role_for(identifier) == "amd"
    assert reloaded.remove(identifier) is True
    assert reloaded.role_for(identifier) == ""


def test_corrupt_trust_store_raises_rather_than_silently_trusting_nobody(tmp_path):
    from gaia.skills.signing import TRUST_STORE_FILENAME, TrustStore

    root = tmp_path / "skills"
    root.mkdir()
    (root / TRUST_STORE_FILENAME).write_text("{not json", "utf-8")
    with pytest.raises(SkillValidationError, match="not readable JSON"):
        TrustStore.load(root)


@pytest.mark.parametrize(
    "entry,expected",
    [
        ({"key_id": "abc", "role": "root"}, "valid roles are"),
        ({"key_id": "abc"}, "valid roles are"),
        ({"role": "amd"}, "missing 'key_id'"),
        ("amd", "must be an object"),
    ],
    ids=["invented-role", "no-role", "no-key-id", "entry-not-an-object"],
)
def test_a_poisoned_trust_store_entry_is_refused_on_load(tmp_path, entry, expected):
    """The on-disk store is the file an attacker edits — ``add`` is not the only door."""
    from gaia.skills.signing import TRUST_STORE_FILENAME, TrustStore

    root = tmp_path / "skills"
    root.mkdir()
    (root / TRUST_STORE_FILENAME).write_text(json.dumps({"keys": [entry]}), "utf-8")
    with pytest.raises(SkillValidationError, match=expected):
        TrustStore.load(root)


def test_keygen_refuses_to_overwrite_without_force(tmp_path):
    """Overwriting a key silently orphans every signature already made with it."""
    from gaia.skills.signing import SkillSignatureError, generate_key, load_key

    root = tmp_path / "skills"
    first = generate_key(root)
    with pytest.raises(SkillSignatureError, match="already exists"):
        generate_key(root)

    second = generate_key(root, force=True)
    assert second.key_id != first.key_id
    assert load_key(root).key_id == second.key_id


def test_private_key_is_written_owner_only(tmp_path):
    import os
    import stat
    import sys

    from gaia.skills.signing import generate_key, keys_dir

    if sys.platform == "win32":
        pytest.skip("POSIX permission bits are not meaningful on Windows")
    root = tmp_path / "skills"
    generate_key(root)
    mode = stat.S_IMODE(os.stat(keys_dir(root) / "publisher.key").st_mode)
    assert mode == 0o600


def test_private_key_is_created_owner_only_not_chmod_after(tmp_path, monkeypatch):
    """The key file is born 0600; a chmod afterwards leaves it readable first."""
    import os
    import stat

    from gaia.skills import signing

    real_open = os.open
    created = []

    def recording_open(path, flags, mode=0o777, *args, **kwargs):
        if str(path).endswith("publisher.key"):
            created.append((flags, mode))
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(signing.os, "open", recording_open)
    root = tmp_path / "skills"
    signing.generate_key(root)
    signing.generate_key(root, force=True)

    assert len(created) == 2
    for flags, mode in created:
        assert flags & os.O_CREAT and flags & os.O_EXCL
        assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_forced_keygen_replaces_a_world_readable_key_with_an_owner_only_one(
    tmp_path,
):
    import os
    import stat
    import sys

    from gaia.skills.signing import generate_key, keys_dir, load_key

    if sys.platform == "win32":
        pytest.skip("POSIX permission bits are not meaningful on Windows")
    root = tmp_path / "skills"
    generate_key(root)
    private = keys_dir(root) / "publisher.key"
    os.chmod(private, 0o644)

    second = generate_key(root, force=True)

    assert stat.S_IMODE(os.stat(private).st_mode) == 0o600
    assert load_key(root).key_id == second.key_id


def test_keygen_refuses_loudly_when_the_key_file_cannot_be_created(
    tmp_path, monkeypatch
):
    import os

    from gaia.skills import signing

    real_open = os.open

    def failing_open(path, flags, *args, **kwargs):
        if str(path).endswith("publisher.key"):
            raise FileExistsError(17, "File exists", str(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(signing.os, "open", failing_open)
    with pytest.raises(signing.SkillSignatureError, match="gaia skill keygen"):
        signing.generate_key(tmp_path / "skills")


def test_load_key_names_keygen_when_missing(tmp_path):
    from gaia.skills.signing import SkillSignatureError, load_key

    with pytest.raises(SkillSignatureError, match="gaia skill keygen"):
        load_key(tmp_path / "skills")


# ---------------------------------------------------------------------------
# Lock
# ---------------------------------------------------------------------------


def test_lock_round_trips_and_absent_file_is_empty(tmp_path):
    from gaia.skills.lock import LOCK_FILENAME, LockEntry, SkillLock

    root = tmp_path / "skills"
    root.mkdir()
    lock = SkillLock.load(root)
    assert lock.entries == {}

    lock.record(
        LockEntry(
            name="web-research",
            version="1.2.0",
            requested="^1.0",
            artifact_sha256="abc",
            claimed_tier="community",
            attested_tier="community",
            installed_tier="community",
            permissions=["network:read"],
        )
    )
    written = lock.save()
    assert written == root / LOCK_FILENAME

    document = json.loads(written.read_text("utf-8"))
    assert document["schema_version"] == 1
    assert document["skills"]["web-research"]["requested"] == "^1.0"
    assert document["skills"]["web-research"]["installed_tier"] == "community"

    reloaded = SkillLock.load(root)
    assert reloaded.get("web-research").version == "1.2.0"
    assert reloaded.forget("web-research") is True
    assert "web-research" not in reloaded


def test_corrupt_lock_raises_rather_than_dropping_provenance(tmp_path):
    from gaia.skills.lock import LOCK_FILENAME, SkillLock

    root = tmp_path / "skills"
    root.mkdir()
    (root / LOCK_FILENAME).write_text("{oops", "utf-8")
    with pytest.raises(SkillValidationError, match="not readable JSON"):
        SkillLock.load(root)


def test_future_lock_schema_version_raises(tmp_path):
    from gaia.skills.lock import LOCK_FILENAME, SkillLock

    root = tmp_path / "skills"
    root.mkdir()
    (root / LOCK_FILENAME).write_text(
        json.dumps({"schema_version": 99, "skills": {}}), "utf-8"
    )
    with pytest.raises(SkillValidationError, match="schema v99"):
        SkillLock.load(root)


# ---------------------------------------------------------------------------
# Hub client
# ---------------------------------------------------------------------------


def test_parse_skill_ref():
    from gaia.skills.install import parse_skill_ref

    assert parse_skill_ref("web-research") == ("web-research", "*")
    assert parse_skill_ref("web-research@^1.2") == ("web-research", "^1.2")
    assert parse_skill_ref("  web-research@1.0.0 ") == ("web-research", "1.0.0")
    with pytest.raises(SkillValidationError):
        parse_skill_ref("web-research@")
    with pytest.raises(SkillValidationError):
        parse_skill_ref("")


def test_remote_skill_resolve_lists_published_versions_when_no_match():
    from gaia.skills.errors import SkillNotFoundError
    from gaia.skills.hub import RemoteSkill

    remote = RemoteSkill(
        name="web-research",
        latest_version="1.2.0",
        versions={"1.0.0": {}, "1.2.0": {}},
    )
    assert remote.resolve("^1.0") == "1.2.0"
    with pytest.raises(SkillNotFoundError) as excinfo:
        remote.resolve(">=2.0.0")
    # The user needs to see what IS published to fix their pin.
    assert "1.0.0, 1.2.0" in str(excinfo.value)


def test_remote_skill_resolve_reports_an_unreadable_pin_as_such():
    """Not as 'nothing satisfies it' — including when nothing is published.

    ``resolve`` matches lazily, so with an empty candidate list the bad spec was
    never evaluated and the user got the wrong diagnosis (#2864).
    """
    from gaia.skills.hub import RemoteSkill

    for versions in ({"1.0.0": {}}, {}):
        remote = RemoteSkill(
            name="web-research", latest_version="1.0.0", versions=versions
        )
        with pytest.raises(
            SkillValidationError, match="does not name a version number"
        ):
            remote.resolve(">=v2")


def test_manifest_without_a_verifiable_artifact_is_refused():
    """No sha256 means no way to verify the download, so there is no install."""
    from gaia.skills.hub import RemoteSkill

    remote = RemoteSkill(
        name="web-research",
        latest_version="1.0.0",
        versions={"1.0.0": {"artifact": {"filename": "x.zip"}}},
    )
    with pytest.raises(SkillValidationError, match="cannot be verified"):
        remote.artifact("1.0.0")


def test_download_refuses_a_checksum_mismatch(tmp_path):
    from gaia.skills.hub import RemoteArtifact, SkillHubError, download_artifact

    artifact = RemoteArtifact(filename="x.zip", sha256="0" * 64)
    with pytest.raises(SkillHubError, match="Checksum mismatch") as failure:
        download_artifact(
            "web-research",
            "1.0.0",
            artifact,
            tmp_path / "x.zip",
            base_url="https://h.test",
            fetcher=lambda _url: b"not the signed bytes",
        )
    assert "hub" not in str(failure.value).lower()
    assert artifact.sha256 in str(failure.value)
    assert not (tmp_path / "x.zip").exists()


def test_search_matches_name_description_and_tool_names(tmp_path):
    from gaia.skills.hub import search_skills
    from tests.unit.skills_helpers import fake_hub

    hub = fake_hub(tmp_path)
    hub.put_manifest(
        "web-research",
        "1.0.0",
        filename="a.zip",
        sha256="a",
        description="Search the web",
    )
    hub.put_manifest(
        "incident-review",
        "1.0.0",
        filename="b.zip",
        sha256="b",
        description="Postmortems",
    )
    hub.rebuild_index()

    def search(query):
        return [
            entry["id"]
            for entry in search_skills(
                query,
                base_url=hub.BASE_URL,
                fetcher=hub.fetcher,
                cache_path=tmp_path / "catalog-cache.json",
                force=True,
            )
        ]

    assert sorted(search("")) == ["incident-review", "web-research"]
    assert search("web") == ["web-research"]
    assert search("postmortem") == ["incident-review"]
    assert search("nothing-matches-this") == []


def _word_search_hub(tmp_path):
    """Hub whose skills overlap on words, so ranking and ties are observable."""
    import json as json_mod

    from tests.unit.skills_helpers import fake_hub

    hub = fake_hub(tmp_path)
    skills = {
        "document-brief": "Brief a long document or file in one page",
        "inbox-triage": "Triage an email inbox and draft replies",
        "rss-digest": "Summarize new posts from feeds",
        "summarize": "Summarize a document, meeting transcript, or email",
        "transcribe-meeting": "Turn a meeting recording into notes",
    }
    for name, description in skills.items():
        hub.put_manifest(
            name, "1.0.0", filename=f"{name}.zip", sha256=name, description=description
        )
    key = f"{hub.BASE_URL}/skills/rss-digest/manifest.json"
    manifest = json_mod.loads(hub.objects[key])
    manifest["tools"] = [{"name": "fetch_feed"}]
    hub.objects[key] = json_mod.dumps(manifest).encode("utf-8")
    hub.rebuild_index()

    def search(query):
        from gaia.skills.hub import search_skills

        return [
            entry["id"]
            for entry in search_skills(
                query,
                base_url=hub.BASE_URL,
                fetcher=hub.fetcher,
                cache_path=tmp_path / "catalog-cache.json",
                force=True,
            )
        ]

    return search


def test_search_matches_any_word_of_a_multi_word_query(tmp_path):
    """The whole phrase never appears verbatim, but each word does somewhere."""
    search = _word_search_hub(tmp_path)

    assert search("summarize documents") == [
        "summarize",
        "document-brief",
        "rss-digest",
    ]
    assert search("meeting notes") == ["transcribe-meeting", "summarize"]
    assert search("email triage") == ["inbox-triage", "summarize"]


def test_search_ranks_by_distinct_words_matched(tmp_path):
    search = _word_search_hub(tmp_path)

    # summarize hits all three words; the other three hit one each, in catalog order.
    assert search("summarize document meeting") == [
        "summarize",
        "document-brief",
        "rss-digest",
        "transcribe-meeting",
    ]
    # A repeated word counts once, so it cannot outrank a two-word match.
    assert search("brief brief brief document") == ["document-brief", "summarize"]


def test_search_uses_conservative_word_stems_after_exact_match(tmp_path):
    search = _word_search_hub(tmp_path)

    assert search("summarization") == ["rss-digest", "summarize"]
    assert search("summarizing") == ["rss-digest", "summarize"]
    assert search("summaries") == ["rss-digest", "summarize"]


def test_search_stems_plural_e_words_and_still_rejects_short_words(tmp_path):
    search = _word_search_hub(tmp_path)

    assert search("files") == ["document-brief"]
    assert search("notes") == ["transcribe-meeting"]
    assert search("pages") == ["document-brief"]
    assert search("pdf") == []
    assert search("pr") == []


def test_search_ties_keep_catalog_order(tmp_path):
    search = _word_search_hub(tmp_path)

    assert search("summarize") == ["rss-digest", "summarize"]
    assert search("email") == ["inbox-triage", "summarize"]


def test_search_empty_or_blank_query_lists_everything_in_catalog_order(tmp_path):
    search = _word_search_hub(tmp_path)
    everything = [
        "document-brief",
        "inbox-triage",
        "rss-digest",
        "summarize",
        "transcribe-meeting",
    ]

    assert search("") == everything
    assert search("   ") == everything
    assert search(" \t\n ") == everything


def test_search_with_no_matching_word_is_empty(tmp_path):
    search = _word_search_hub(tmp_path)

    assert search("kubernetes helm chart") == []
    assert search("summarization") == ["rss-digest", "summarize"]
    assert search("!!! ??? ...") == []


def test_search_is_case_insensitive(tmp_path):
    search = _word_search_hub(tmp_path)

    assert search("MEETING Notes") == search("meeting notes")
    assert search("Inbox") == ["inbox-triage"]


def test_search_still_matches_tool_names(tmp_path):
    search = _word_search_hub(tmp_path)

    assert search("fetch_feed") == ["rss-digest"]
    assert search("FETCH_FEED unrelatedword") == ["rss-digest"]


def test_search_short_words_only_count_when_nothing_longer_was_typed(tmp_path):
    """'a' is in every description; it must not drag the whole catalog in."""
    search = _word_search_hub(tmp_path)

    assert search("summarize a pdf") == ["rss-digest", "summarize"]
    assert search("into") == ["transcribe-meeting"]
    # Alone, a short word is still a real search (think "pr" or "ai").
    assert search("in") == [
        "document-brief",
        "inbox-triage",
        "summarize",
        "transcribe-meeting",
    ]


def test_search_survives_a_very_long_query(tmp_path):
    search = _word_search_hub(tmp_path)

    noise = " ".join(f"zzz{i}" for i in range(5000))
    assert search(noise) == []
    assert search(noise + " meeting") == ["summarize", "transcribe-meeting"]


def test_search_flags_a_result_served_from_the_offline_cache(tmp_path, caplog):
    """A stale catalog read as current is how a user installs something gone.

    ``load_index`` degrades to its on-disk cache when the hub is unreachable. That
    keeps search usable offline, but the staleness has to reach the caller — so it
    is part of the result, not just a log line.
    """
    import json as json_mod

    from gaia.skills.hub import search_skills
    from tests.unit.skills_helpers import fake_hub

    hub = fake_hub(tmp_path)
    hub.put_manifest("web-research", "1.0.0", filename="a.zip", sha256="a")
    hub.rebuild_index()

    cache = tmp_path / "catalog-cache.json"
    cache.write_text(
        hub.objects[f"{hub.BASE_URL}/index.json"].decode("utf-8"), encoding="utf-8"
    )
    assert json_mod.loads(cache.read_text("utf-8"))["agents"]

    def unreachable(_url):
        raise ConnectionError("connection refused")

    found = search_skills(
        "", base_url=hub.BASE_URL, fetcher=unreachable, cache_path=cache, force=True
    )
    assert found.offline is True
    assert [e["id"] for e in found.entries] == ["web-research"]
    # The CLI also prints warning messages on stderr.
    assert any(
        "offline copy" in message and "stale" in message for message in caplog.messages
    )
    assert not any(
        "the hub" in message or "catalog:" in message for message in caplog.messages
    )


def test_search_fails_loudly_with_no_hub_and_no_cache(tmp_path):
    """CatalogError is a plain RuntimeError; unwrapped it escapes as a traceback."""
    from gaia.skills.hub import SkillHubError, search_skills

    def unreachable(_url):
        raise ConnectionError("connection refused")

    with pytest.raises(SkillHubError, match="no offline copy") as failure:
        search_skills(
            "",
            base_url="https://nope.test",
            fetcher=unreachable,
            cache_path=tmp_path / "absent-cache.json",
            force=True,
        )
    message = str(failure.value)
    assert "skills" in message and "https://nope.test" in message
    assert "connection refused" in message and "GAIA_HUB_URL" in message
    assert "Agent Hub" not in message and "catalog" not in message


def test_publish_request_parts_match_the_worker_contract():
    """The Worker rejects a body missing 'skill' or 'artifact' — assert the shape."""
    from gaia.skills.hub import PublishRequest

    minimal = PublishRequest(
        skill_markdown="---\nname: x\n---\n", artifact_filename="x-1.0.0.zip"
    )
    assert set(minimal.parts()) == {"skill", "artifact"}

    full = PublishRequest(
        skill_markdown="---\nname: x\n---\n",
        artifact_filename="x-1.0.0.zip",
        changelog="# 1.0.0\n",
        audit_json='{"verdict":"ALLOW"}',
    )
    assert set(full.parts()) == {"skill", "artifact", "changelog", "audit"}


# ----------------------------------------------------------------------
# Hub errors name commands that exist
# ----------------------------------------------------------------------


def _parse_quoted_gaia_commands(message: str) -> list:
    """Parse every single-quoted ``gaia skill ...`` command in *message*."""
    import argparse
    import re
    import shlex

    from gaia.skills import cli as skills_cli

    parser = argparse.ArgumentParser(prog="gaia")
    skills_cli.add_subparser(parser.add_subparsers(dest="action"))
    commands = re.findall(r"'(gaia skill [^']+)'", message)
    assert commands, message
    return [parser.parse_args(shlex.split(c)[1:]) for c in commands]


def test_an_unsatisfiable_pin_names_a_command_that_runs():
    from gaia.skills.errors import SkillNotFoundError
    from gaia.skills.hub import RemoteSkill

    remote = RemoteSkill(name="demo", latest_version="1.0.0", versions={"1.0.0": {}})
    with pytest.raises(SkillNotFoundError) as excinfo:
        remote.resolve("^9.0")

    message = str(excinfo.value)
    assert "--remote" not in message
    assert "1.0.0" in message
    (parsed,) = _parse_quoted_gaia_commands(message)
    assert (parsed.skill_action, parsed.reference) == ("install", "demo")


def test_a_missing_manifest_names_commands_that_run():
    from gaia.skills.hub import SkillHubError, fetch_skill_doc

    def _unreachable(_url):
        raise OSError("connection refused")

    with pytest.raises(SkillHubError) as excinfo:
        fetch_skill_doc(
            "demo", "1.0.0", base_url="https://hub.invalid", fetcher=_unreachable
        )

    message = str(excinfo.value).replace("<version>", "1.0.0")
    assert "--remote" not in message
    assert "the hub" not in message.lower()
    actions = [
        (p.skill_action, getattr(p, "reference", None) or p.query)
        for p in _parse_quoted_gaia_commands(message)
    ]
    assert actions == [("install", "demo@1.0.0"), ("search", "demo")]
