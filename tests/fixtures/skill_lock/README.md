# Skill lock fixture

Both agents share `~/.gaia/skills`, so each must accept what the other installs.
These files are what the Python install path really wrote, and both test suites
are held to them:

| Suite | File |
|---|---|
| Python | `tests/unit/test_cpp_skill_lock_fixture.py` |
| gaiacpp | `cpp/tests/test_skill_library.cpp`, `cpp/tests/test_skill_signing.cpp` |

## Files

- `bundle/lock-demo/` is a small skill signed with a throwaway key
  (`gaia.skills.signing.sign_bundle`). `refs/notes.md` holds a CRLF and a
  non-ASCII character on purpose: the digest covers raw bytes.
- `trust/trusted-keys.json` trusts that key as a publisher, so the skill installs
  at `community`.
- `skill-lock.json` is the lock `gaia.skills.install.install_skill` wrote for the
  bundle. `generated_at`, `installed_at` and `path` are fixed stand-ins, and
  `artifact_sha256` is the archive of the run that wrote it; every other field is
  compared exactly.
- `ceilings.json` is the permission ceiling of each tier (`gaia.skills.tiers`)
  and every grant the grammar defines.

Every file here is marked `-text` in `.gitattributes`, so a Windows checkout
hashes the same bytes as a Linux one.

Regenerate the two JSON files after a deliberate change to the lock format:

```bash
GAIA_WRITE_FIXTURES=1 python -m pytest tests/unit/test_cpp_skill_lock_fixture.py
```

Don't regenerate them to make a test pass. A changed digest means the digest
rule changed: bump `AUDIT_ENGINE` and change `cpp/src/skill_library.cpp` with it.
