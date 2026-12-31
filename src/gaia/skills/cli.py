# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
CLI for ``gaia skill
{list|info|create|import|add|export|migrate|audit|search|install|remove|lock|publish|keygen|trust}``.

Three groups of verbs, all real:

* **Local authoring** — ``list`` / ``info`` / ``create`` / ``import`` / ``export``
  (#888), plus ``migrate`` for converting OpenClaw / Hermes skills. No network,
  no registry.
* **Pre-publish gate** — ``audit`` (#2468) runs the same security engine the hub
  runs at publish time, so an author self-checks instead of discovering a
  rejection.
* **Marketplace** (#2467) — ``search`` / ``install`` / ``remove`` / ``publish``,
  plus the ``keygen`` / ``trust`` key management the tier ladder rests on. These
  talk to the Agent Hub's skills lane. ``lock`` reads ``skill-lock.json`` back
  and reports (or re-records) drift between it and what is installed.

Exit codes are shared by all: ``0`` ok, ``2`` usage, ``3`` not found, ``4``
invalid (a malformed skill, a refused install, a rejected publish). ``audit``
additionally uses ``5`` for REVIEW and ``6`` for BLOCK.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from gaia.home import gaia_home
from gaia.logger import get_logger
from gaia.skills.errors import SkillError, SkillNotFoundError, SkillValidationError
from gaia.skills.format import (
    SKILL_FILENAME,
    SKILL_TOOLS_FILENAME,
    GaiaMetadata,
    Skill,
    SkillTool,
)
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import ACCESS_LEVELS, SOURCE_HUB, SkillLock, forget_skill
from gaia.skills.manager import SkillManager, default_project_dir
from gaia.skills.migrate import (
    VENDORS,
    MigrationOutcome,
    find_source_skills,
    format_report,
    install_migrated,
    migrate_skill_dir,
)
from gaia.skills.naming import skill_directory, validated_skill_name
from gaia.skills.private import refuse_private
from gaia.skills.signing import ROLE_AMD, ROLE_PUBLISHER
from gaia.skills.tiers import LOWEST_TIER
from gaia.utils.archive import ArchiveError, ArchiveSizeError, safe_extract

if TYPE_CHECKING:  # pragma: no cover - typing only
    # Runtime imports of drift stay inside the two verbs that need it, to keep
    # its cost off every other `gaia skill` invocation.
    from gaia.skills.drift import RelockResult

log = get_logger(__name__)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_INVALID = 4
#: ``gaia skill audit`` verdicts. Distinct codes so CI can hold a skill for
#: review without treating it as a rejection (issue #2468).
EXIT_REVIEW = 5
EXIT_BLOCK = 6

_DEFAULT_DESCRIPTION = (
    "Describe what this skill does and when the model should use it. "
    "This text is the trigger signal."
)


def _agent_skills_dir(value: str) -> Path:
    """Map ``--agent-dir`` to the ``skills/`` folder that agent package ships."""
    skills = Path(value).expanduser() / "skills"
    if not skills.is_dir():
        raise argparse.ArgumentTypeError(
            f"no skills/ folder at {skills}. Pass the agent package directory, "
            "the one that holds agent.py and its skills/ folder."
        )
    return skills


def _add_agent_dir_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--agent-dir",
        action="append",
        type=_agent_skills_dir,
        dest="agent_skill_dirs",
        metavar="DIR",
        default=None,
        help="Also discover the skills bundled in this agent package's skills/ "
        "folder, at agent-bundled precedence. Repeatable.",
    )


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia skill`` and its subcommands."""
    p = subparsers.add_parser(
        "skill",
        help="Author and manage agent skills (SKILL.md capabilities)",
        description=(
            "Discover, inspect, scaffold, import, and export SKILL.md skills. "
            "Search for published skills, install them, or publish your own. "
            "Skills are discovered from agent-bundled skills/, ~/.gaia/skills/, "
            "and (read-only) .claude/skills/."
        ),
    )
    sub = p.add_subparsers(
        dest="skill_action", metavar="<subcommand>", help="Subcommand"
    )

    p_list = sub.add_parser("list", help="List every discovered skill and its root")
    p_list.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON instead of a table",
    )
    p_list.add_argument(
        "--root",
        default=None,
        help="Only show skills from this discovery root "
        "(agent-bundled | user | claude-project | claude-import)",
    )
    _add_agent_dir_argument(p_list)

    p_info = sub.add_parser("info", help="Show one skill's manifest in detail")
    p_info.add_argument("name", help="Skill name (== its directory name)")
    p_info.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON instead of text"
    )
    p_info.add_argument(
        "--body", action="store_true", help="Also print the Markdown instructions"
    )
    _add_agent_dir_argument(p_info)

    # Adaptive skills (#2674): inspect/approve/revert the learned overlay.
    from gaia.skills.deltas_cli import add_deltas_parser

    add_deltas_parser(sub)

    p_create = sub.add_parser("create", help="Scaffold a new skill directory")
    p_create.add_argument("name", help="Skill name (lowercase-with-hyphens)")
    p_create.add_argument(
        "--dir",
        dest="directory",
        default=None,
        help="Parent directory for the new skill (default: ~/.gaia/skills)",
    )
    p_create.add_argument(
        "--description", default=None, help="Description / trigger signal"
    )
    p_create.add_argument(
        "--with-tools",
        action="store_true",
        help=f"Also scaffold {SKILL_TOOLS_FILENAME} with an example @tool function",
    )
    p_create.add_argument(
        "--force", action="store_true", help="Overwrite an existing skill directory"
    )

    p_import = sub.add_parser(
        "import",
        help="Audit and copy a skill folder, .zip, or https URL into ~/.gaia/skills/ "
        "(stamped experimental)",
    )
    p_import.add_argument(
        "source", help="Path to a skill directory or .zip, or an https URL"
    )
    p_import.add_argument(
        "--name", default=None, help="Install under this name instead of the source's"
    )
    p_import.add_argument(
        "--force", action="store_true", help="Overwrite an existing installed skill"
    )
    p_import.add_argument(
        "--allow-experimental",
        action="store_true",
        help=f"Required to import a skill that ships code ({SKILL_TOOLS_FILENAME} "
        "or scripts/); that code runs in your agent's process",
    )

    p_add = sub.add_parser(
        "add",
        help="Add one skill or a whole skills library from a link (GitHub repo or "
        "folder, owner/repo, skills.sh, or an https .zip)",
    )
    p_add.add_argument("link", help="The link to the skill or skills library")
    p_add.add_argument(
        "--skill",
        action="append",
        dest="skills",
        default=None,
        help="Add only this skill (repeatable). Default: every skill behind the link",
    )
    p_add.add_argument(
        "--list",
        action="store_true",
        dest="list_only",
        help="Show the skills behind the link and their audit results; add nothing",
    )
    p_add.add_argument(
        "--allow-code",
        action="store_true",
        help=f"Also add skills that ship code ({SKILL_TOOLS_FILENAME} or scripts/); "
        "that code runs on this PC",
    )
    p_add.add_argument(
        "--force", action="store_true", help="Replace skills already installed"
    )
    p_add.add_argument(
        "--yes", action="store_true", help="Skip the confirmation prompt"
    )
    p_add.add_argument(
        "--pin", help="Require the exact version reviewed with --list --json"
    )
    p_add.add_argument("--json", action="store_true", dest="as_json")

    p_export = sub.add_parser(
        "export", help="Export a skill to a .zip bundle, preferring your own copy"
    )
    p_export.add_argument("name", help="Skill name to export")
    p_export.add_argument(
        "--output", default=None, help="Destination .zip (default: ./<name>.zip)"
    )

    _add_audit_parser(sub)
    p_private = sub.add_parser(
        "private",
        help="Keep an added skill from being exported or published, or allow it",
        description=(
            "A skill you added from a file, folder or link is private: export and "
            "publish refuse it, and 'gaia diagnostics' leaves out log lines about "
            "it. --off allows sharing it."
        ),
    )
    p_private.add_argument("name", help="Skill name")
    p_private.add_argument(
        "--off", action="store_true", help="Allow this skill to be shared"
    )

    p_access = sub.add_parser(
        "access",
        help="Show or set what an added skill may do: off, read-only or read-write",
        description=(
            "Without a level, shows the skill's level and the 'Always run' answers "
            "kept for it. 'read-only' lets it look things up; 'read-write' lets it "
            "change things, asking first unless you chose Always run. Applies to "
            "every chat from the skill's next command."
        ),
    )
    p_access.add_argument("name", help="Skill name")
    p_access.add_argument("level", nargs="?", choices=ACCESS_LEVELS)
    p_access.add_argument(
        "--yes", action="store_true", help="Confirm read-write without being asked"
    )
    p_access.add_argument(
        "--forget-always-run",
        action="store_true",
        help="Ask again for every command you chose 'Always run' for",
    )
    p_access.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON instead of text"
    )

    p_migrate = sub.add_parser(
        "migrate",
        help="Convert an OpenClaw or Hermes skill to GAIA format (stamped experimental)",
        description=(
            "Convert a foreign skill to GAIA's SKILL.md. Point it at one skill "
            "directory or at a directory of them (a ClawHub checkout). Vendor fields "
            "GAIA does not model are preserved under metadata.<vendor> and reported. "
            "Every migrated skill lands at the experimental security tier."
        ),
    )
    p_migrate.add_argument(
        "source", help="Skill directory, its SKILL.md, or a directory of skills"
    )
    p_migrate.add_argument(
        "--from",
        dest="vendor",
        default="auto",
        choices=[*VENDORS, "auto"],
        help="Source format (default: auto-detect from metadata.<vendor>)",
    )
    p_migrate.add_argument(
        "--out",
        dest="out",
        default=None,
        help="Write migrated skills here instead of installing into ~/.gaia/skills",
    )
    p_migrate.add_argument(
        "--name",
        default=None,
        help="Migrate under this name (single-skill sources only)",
    )
    p_migrate.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing skill of the same name",
    )
    p_migrate.add_argument(
        "--allow-experimental",
        action="store_true",
        help=f"Required to migrate a skill that ships code ({SKILL_TOOLS_FILENAME} "
        "or scripts/); that code runs in your agent's process",
    )
    p_migrate.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be migrated without writing anything",
    )
    p_migrate.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit the migration report as JSON",
    )

    _add_marketplace_subparsers(sub)


def _add_audit_parser(sub: argparse._SubParsersAction) -> None:
    """Register ``gaia skill audit`` (issue #2468).

    Kept in its own function so the marketplace verbs landing alongside it in
    this file stay easy to merge.
    """
    from gaia.skills.audit import SEVERITY_ORDER
    from gaia.skills.format import SECURITY_TIERS

    p_audit = sub.add_parser(
        "audit",
        help="Run the pre-publish security audit on a skill directory",
        description=(
            "Scan a skill's code and its instruction body, then print an "
            "ALLOW / REVIEW / BLOCK verdict with file:line findings. This is "
            "the same engine used at publish time, so a clean local "
            "audit is what a successful publish requires. Exit codes: "
            f"{EXIT_OK} allow, {EXIT_REVIEW} review, {EXIT_BLOCK} block, "
            f"{EXIT_INVALID} the skill could not be parsed."
        ),
    )
    p_audit.add_argument("path", help="Skill directory (the one containing SKILL.md)")
    p_audit.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit the machine-readable report on stdout (the 'audit' part of "
        "the publish request)",
    )
    p_audit.add_argument(
        "--output",
        default=None,
        help="Write the JSON report to this file as well",
    )
    p_audit.add_argument(
        "--sarif",
        default=None,
        help="Write SARIF 2.1.0 to this file, for upload to GitHub code scanning",
    )
    p_audit.add_argument(
        "--path-prefix",
        default=None,
        dest="path_prefix",
        help="Prefix SARIF result paths with this repository-relative directory, "
        "so code scanning anchors findings to real files when the skill is "
        "nested in a checkout (default: the audited path itself)",
    )
    p_audit.add_argument(
        "--tier",
        default=None,
        choices=SECURITY_TIERS,
        help="Audit against this tier instead of the one the skill declares — "
        "check a claim before making it",
    )
    p_audit.add_argument(
        "--fail-on",
        default=None,
        dest="fail_on",
        choices=[s for s in SEVERITY_ORDER if s != "info"],
        help="Exit non-zero when any finding reaches this severity, even if the "
        "tier's own gate would allow it",
    )
    p_audit.add_argument(
        "--show-snippets",
        action="store_true",
        dest="show_snippets",
        help="Include the offending source text. Withheld by default so "
        "exploitable detail stays out of shared logs and artifacts.",
    )


def _add_marketplace_subparsers(sub: argparse._SubParsersAction) -> None:
    """Register the marketplace verbs: search / install / remove / publish / keys.

    Kept in its own function so the marketplace lane (#2467) stays a localized,
    additive block rather than edits threaded through every parser above.
    """
    p_search = sub.add_parser("search", help="Search published GAIA skills")
    p_search.add_argument(
        "query", nargs="?", default="", help="Words to match (omit to list all)"
    )
    p_search.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit JSON instead of a table",
    )
    p_search.add_argument("--hub-url", default=None, help="Skill download server URL")

    p_install = sub.add_parser(
        "install", help="Install a published skill into ~/.gaia/skills/"
    )
    p_install.add_argument(
        "reference", help="Skill to install: <name> or <name>@<version-range>"
    )
    p_install.add_argument(
        "--allow-experimental",
        action="store_true",
        help="Required to install a skill whose signature attests only 'experimental'",
    )
    p_install.add_argument(
        "--force", action="store_true", help="Replace an already-installed copy"
    )
    p_install.add_argument(
        "--yes",
        action="store_true",
        dest="assume_yes",
        help="Grant dangerous permissions without prompting (for CI)",
    )
    p_install.add_argument("--hub-url", default=None, help="Skill download server URL")
    p_install.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON instead of text"
    )

    p_remove = sub.add_parser("remove", help="Remove an installed skill")
    p_remove.add_argument("name", help="Skill name to remove")

    p_lock = sub.add_parser(
        "lock",
        help="Check installed skills against skill-lock.json, or re-record it",
        description=(
            "Compare every skill in ~/.gaia/skills against skill-lock.json: its "
            "version, the security tier install enforced, and a digest of its "
            "files. Reports skills the lock has lost track of and skills it "
            "tracks that are gone. Exits "
            f"{EXIT_INVALID} when anything differs, {EXIT_OK} when the lock and "
            "the disk agree. Untracked skills are expected right after "
            "'gaia skill create' — --relock records them; until then they are "
            "held to the experimental tier's permission ceiling."
        ),
    )
    lock_mode = p_lock.add_mutually_exclusive_group()
    lock_mode.add_argument(
        "--check",
        action="store_true",
        help="Report drift without changing anything (the default)",
    )
    lock_mode.add_argument(
        "--relock",
        action="store_true",
        help="Re-record the current state as intended. Refuses to re-record a "
        "signature-backed skill whose files changed — that would launder an "
        "attestation the new bytes never had.",
    )
    p_lock.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON instead of text"
    )

    p_promote = sub.add_parser(
        "promote",
        help="Trust a CAPTURED skill's code after a clean security audit",
        description=(
            "Re-run the full static security audit on a skill captured via the "
            "agent's capture_skill tool and, only on an ALLOW verdict, mark its "
            "code trusted so the next load registers its tools. Until then a "
            "captured skill loads instruction-only — its tools.py/scripts are "
            "inert. REVIEW/BLOCK verdicts print the findings and refuse (exit "
            f"codes {EXIT_REVIEW}/{EXIT_BLOCK}). Distinct from 'gaia skill "
            "trust', which manages the SIGNING KEYS this machine accepts — "
            "promote trusts THIS local skill's code, audit-gated, nothing else."
        ),
    )
    p_promote.add_argument("name", help="Captured skill name to promote")

    p_publish = sub.add_parser(
        "publish", help="Validate, audit, sign, and publish a skill"
    )
    p_publish.add_argument("directory", help="Skill folder to publish")
    p_publish.add_argument(
        "--hub-url", default=None, help="Publishing server URL (default: GAIA_HUB_URL)"
    )
    p_publish.add_argument(
        "--key-name",
        default="publisher",
        help="Signing key to use (default: publisher)",
    )
    p_publish.add_argument(
        "--publisher", default="", help="Publisher identity recorded in the signature"
    )
    p_publish.add_argument(
        "--unsigned",
        action="store_true",
        help=f"Publish without a signature (only valid for '{LOWEST_TIER}')",
    )
    p_publish.add_argument(
        "--audit-report",
        default=None,
        help="Use this security-audit report JSON instead of running the audit engine",
    )
    p_publish.add_argument(
        "--dry-run",
        action="store_true",
        help="Run every gate and build the upload, but do not send it",
    )

    p_keygen = sub.add_parser(
        "keygen", help="Generate an Ed25519 publisher key for signing skills"
    )
    p_keygen.add_argument(
        "--key-name", default="publisher", help="Key name (default: publisher)"
    )
    p_keygen.add_argument(
        "--force", action="store_true", help="Overwrite an existing key of that name"
    )

    p_trust = sub.add_parser(
        "trust", help="Manage the public keys whose signatures this machine trusts"
    )
    trust_sub = p_trust.add_subparsers(dest="trust_action", metavar="<action>")
    trust_sub.add_parser("list", help="List trusted signing keys")
    p_trust_add = trust_sub.add_parser("add", help="Trust a public key")
    p_trust_add.add_argument(
        "public_key", help="Base64 Ed25519 public key, or a path to a .pub file"
    )
    p_trust_add.add_argument(
        "--publisher", default="", help="Publisher name shown for this key"
    )
    p_trust_add.add_argument(
        "--role",
        default=ROLE_PUBLISHER,
        choices=[ROLE_PUBLISHER, ROLE_AMD],
        help=f"'{ROLE_PUBLISHER}' attests 'community'; '{ROLE_AMD}' attests 'verified'",
    )
    p_trust_remove = trust_sub.add_parser("remove", help="Stop trusting a key")
    p_trust_remove.add_argument("key_id", help="Key id to remove (see 'trust list')")


#: Subcommands that land, trust or sign skill code: never run by an agent.
_TRUST_CHANGING = frozenset(
    {
        "promote",
        "install",
        "import",
        "add",
        "migrate",
        "create",
        "keygen",
        "publish",
        "private",
    }
)


def _changes_trust(action: str, args: argparse.Namespace) -> bool:
    """Whether ``gaia skill <action>`` changes which skills are trusted."""
    if action == "trust":
        return getattr(args, "trust_action", None) in ("add", "remove")
    if action == "lock":
        return bool(getattr(args, "relock", False))
    return action in _TRUST_CHANGING


def handle(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``gaia skill ...`` command. Returns an exit code."""
    from gaia.skills.human_only import require_user_terminal

    action = getattr(args, "skill_action", None)
    if action is None:
        sys.stderr.write("gaia skill: missing subcommand. Try 'gaia skill --help'.\n")
        return EXIT_USAGE

    handlers = {
        "list": _handle_list,
        "info": _handle_info,
        "deltas": _handle_deltas,
        "create": _handle_create,
        "import": _handle_import,
        "add": _handle_add,
        "export": _handle_export,
        "private": _handle_private,
        "access": _handle_access,
        "migrate": _handle_migrate,
        # Pre-publish security gate (#2468)
        "audit": _handle_audit,
        # Marketplace lane (#2467)
        "search": _handle_search,
        "install": _handle_install,
        "remove": _handle_remove,
        "lock": _handle_lock,
        # Trust step for captured skills (code inert until promoted)
        "promote": _handle_promote,
        "publish": _handle_publish,
        "keygen": _handle_keygen,
        "trust": _handle_trust,
    }
    handler = handlers.get(action)
    if handler is None:
        sys.stderr.write(f"gaia skill: unknown subcommand {action!r}\n")
        return EXIT_USAGE

    if getattr(args, "as_json", False):
        # stdout carries machine-readable JSON; keep log lines off it.
        from gaia.logger import route_console_logging_to_stderr

        route_console_logging_to_stderr()

    try:
        if _changes_trust(action, args):
            require_user_terminal(f"gaia skill {action}")
        return handler(args)
    except SkillNotFoundError as exc:
        sys.stderr.write(f"❌ {exc}\n")
        return EXIT_NOT_FOUND
    except SkillValidationError as exc:
        sys.stderr.write(f"❌ {exc}\n")
        return EXIT_INVALID
    except SkillError as exc:
        sys.stderr.write(f"❌ {exc}{_local_copy_remedy(exc)}\n")
        return EXIT_INVALID


def _local_copy_remedy(exc: SkillError) -> str:
    """For a link with nothing behind it: how to add a copy from this command line."""
    from gaia.skills.link import CLI_LOCAL_COPY_REMEDY, SkillLinkNotFoundError

    return (
        f" {CLI_LOCAL_COPY_REMEDY}" if isinstance(exc, SkillLinkNotFoundError) else ""
    )


def _manager() -> SkillManager:
    return SkillManager(project_dir=default_project_dir())


def _manager_for(args: argparse.Namespace) -> SkillManager:
    """The CLI manager, plus GAIA's built-in skills and any ``--agent-dir`` ones."""
    dirs = list(getattr(args, "agent_skill_dirs", None) or [])
    builtin = _builtin_skills_dir()
    if builtin is not None:
        dirs.append(str(builtin))
    if not dirs:
        return _manager()
    return SkillManager(project_dir=default_project_dir(), agent_skill_dirs=dirs)


def _builtin_skills_dir() -> Optional[Path]:
    """The skills the installed agent carries, where it last unpacked them.

    gaiacpp marks its own pack on every start, so the newest is the one in use
    (``embedded_skills.cpp``). None until the agent has run once.
    """
    packs = (gaia_home() / "cache" / "gaiacpp-skills").glob("*/.complete")
    return max((p.parent for p in packs), key=lambda p: p.stat().st_mtime, default=None)


def _handle_list(args: argparse.Namespace) -> int:
    from gaia.skills.drift import DRIFT_UNRECORDED, DRIFT_UNTRACKED, check_drift

    manager = _manager_for(args)
    skills = manager.list_skills()
    if args.root:
        skills = [s for s in skills if s.root == args.root]
    # A broken skill in ~/.claude/skills is another tool's file: warn, don't fail.
    import_errors = manager.import_discovery_errors
    errors = {
        path: message
        for path, message in manager.discovery_errors.items()
        if path not in import_errors
    }

    # A damaged lock is reported beside the inventory, not instead of it — the
    # skills are still there, and the user needs the list to act on the error.
    drift = None
    lock_error = ""
    try:
        drift = check_drift(manager.user_root)
    except SkillValidationError as exc:
        lock_error = str(exc)

    # An untracked skill is already a row in the table below; re-flagging it here
    # would bury the drifts that are not otherwise visible.
    notable = [d for d in drift.drifts if d.kind != DRIFT_UNTRACKED] if drift else []

    if getattr(args, "as_json", False):
        payload = {
            "roots": [
                {"label": r.label, "path": str(r.path), "exists": r.path.is_dir()}
                for r in manager.roots
            ],
            "skills": [_skill_summary(s) for s in skills],
            "shadowed": [_skill_summary(s) for s in manager.shadowed()],
            "errors": errors,
            "import_errors": import_errors,
            "drift": drift.to_dict() if drift else None,
            "lock_error": lock_error,
        }
        print(json.dumps(payload, indent=2))
        return EXIT_INVALID if errors or lock_error else EXIT_OK

    builtin = _builtin_skills_dir()
    if not skills:
        print("No skills found. Searched:")
        for root in manager.roots:
            mark = "" if root.path.is_dir() else "  (missing)"
            print(f"  {root.label:<14} {root.path}{mark}")
        print("\nCreate one with: gaia skill create my-skill")
    else:
        print(f"{'NAME':<28} {'VERSION':<10} {'TIER':<13} {'ROOT':<14} TOOLS")
        for skill in skills:
            tools = ", ".join(skill.tool_names) or "-"
            root = skill.root or "-"
            if builtin is not None and Path(skill.directory).parent == builtin:
                root = "built-in"
            print(
                f"{skill.name:<28} {skill.version or '-':<10} "
                f"{skill.security_tier:<13} {root:<14} {tools}"
            )
    if builtin is None:
        print("\nGAIA's built-in skills are listed here once gaiacpp has run.")

    for shadow in manager.shadowed():
        print(
            f"  ↳ '{shadow.name}' in {shadow.directory} is shadowed by the "
            f"higher-precedence copy",
            file=sys.stderr,
        )

    if lock_error:
        print(f"\n❌ {lock_error}", file=sys.stderr)

    if notable:
        # "Cannot be verified" and "does not match" are different findings; one
        # message for both tells every upgrading user their files were edited.
        unverifiable = [d for d in notable if d.kind == DRIFT_UNRECORDED]
        differing = [d for d in notable if d.kind != DRIFT_UNRECORDED]
        if unverifiable:
            names = ", ".join(sorted({d.skill for d in unverifiable}))
            print(
                f"\n⚠ {len(unverifiable)} skill(s) predate content digests, so "
                f"{drift.lock_file.name} cannot verify them ({names}). Record them "
                "with 'gaia skill lock --relock'; it refuses signature-backed "
                "skills — 'gaia skill lock --check' says what those need.",
                file=sys.stderr,
            )
        if differing:
            blocking = sum(1 for d in differing if d.fatal)
            names = ", ".join(sorted({d.skill for d in differing}))
            print(
                f"\n⚠ {len(differing)} skill(s) no longer match "
                f"{drift.lock_file.name} ({names}"
                f"{f'; {blocking} will refuse to load' if blocking else ''}). "
                "Details: gaia skill lock --check",
                file=sys.stderr,
            )

    if import_errors:
        print(
            f"\n⚠ {len(import_errors)} imported skill folder(s) were skipped — "
            "they are read-only Claude Code skills, so fix them there:",
            file=sys.stderr,
        )
        for path, message in import_errors.items():
            print(f"  {path}: {message}", file=sys.stderr)
    if errors:
        print(f"\n{len(errors)} skill folder(s) failed to load:", file=sys.stderr)
        for path, message in errors.items():
            print(f"  {path}: {message}", file=sys.stderr)
    return EXIT_INVALID if errors or lock_error else EXIT_OK


def _handle_info(args: argparse.Namespace) -> int:
    manager = _manager_for(args)
    skill = manager.load(args.name)

    if getattr(args, "as_json", False):
        payload = _skill_summary(skill)
        payload["frontmatter"] = skill.to_frontmatter()
        if getattr(args, "body", False):
            payload["body"] = skill.body
        print(json.dumps(payload, indent=2, default=str))
        return EXIT_OK

    print(f"{skill.name}  {skill.version or '(unversioned)'}")
    print(f"  {skill.description}")
    print(f"  path         : {skill.directory}")
    print(f"  root         : {skill.root}{' (read-only)' if skill.read_only else ''}")
    print(f"  license      : {skill.license or '-'}")
    print(f"  security tier: {skill.security_tier}")
    print(f"  permissions  : {', '.join(skill.gaia.permissions) or 'none'}")
    if skill.gaia.tools:
        print("  provides     :")
        for tool in skill.gaia.tools:
            params = ", ".join(
                f"{n}{'' if spec.get('required') else '?'}"
                for n, spec in tool.parameters.items()
            )
            print(f"    {skill.name}/{tool.name}({params})  {tool.description}")
    else:
        print("  provides     : (instruction-only)")
    if skill.gaia.tools_required:
        print(f"  consumes     : {', '.join(skill.gaia.tools_required)}")

    shadowed = manager.shadowed(skill.name)
    for shadow in shadowed:
        print(f"  shadows      : {shadow.directory} ({shadow.root})")

    if getattr(args, "body", False) and skill.body:
        print("\n--- instructions ---")
        print(skill.body)
    return EXIT_OK


def _handle_deltas(args: argparse.Namespace) -> int:
    """Inspect and control the learned overlay on a skill (#2674)."""
    from gaia.skills.deltas_cli import handle_deltas

    return handle_deltas(args, _manager_for(args).load(args.name))


def _handle_create(args: argparse.Namespace) -> int:
    parent = Path(args.directory) if args.directory else _manager().user_root
    name = validated_skill_name(args.name, source="create")
    target = skill_directory(parent, name, source="create")

    if target.exists() and not args.force:
        sys.stderr.write(
            f"❌ {target} already exists. Pass --force to overwrite it, or pick "
            "another name.\n"
        )
        return EXIT_INVALID

    gaia_meta = GaiaMetadata()
    if args.with_tools:
        gaia_meta.tools = [
            SkillTool(
                name="example_tool",
                description="Replace this with what your tool does.",
                parameters={"text": {"type": "string", "required": True}},
                returns={"type": "object"},
            )
        ]

    skill = Skill(
        name=name,
        description=args.description or _DEFAULT_DESCRIPTION,
        version="0.1.0",
        license="MIT",
        gaia=gaia_meta,
        body=_scaffold_body(name, with_tools=args.with_tools),
    )
    # Validate the scaffold through the real parser before writing it, so
    # 'gaia skill create' can never emit a SKILL.md that 'gaia skill info' rejects.
    from gaia.skills.format import parse_skill

    parse_skill(skill.to_markdown(), source=f"<scaffold {name}>")

    def write() -> None:
        skill.write(target / SKILL_FILENAME)
        if args.with_tools:
            (target / SKILL_TOOLS_FILENAME).write_text(
                _SCAFFOLD_TOOLS, encoding="utf-8"
            )

    if target.exists():
        from gaia.skills.install import replacing, sign_out_replaced

        replaced = SkillLock.load(parent).get(name)
        if replaced is not None and replaced.source != SOURCE_HUB:
            require_user_terminal("gaia skill create --force")
        with replacing(target):
            if replaced is not None:
                sign_out_replaced(parent, replaced)
            write()
            forget_skill(parent, name)
    else:
        target.mkdir(parents=True)
        write()

    print(f"✅ Created skill '{name}' at {target}")
    print(f"   Edit {target / SKILL_FILENAME}, then: gaia skill info {name}")
    return EXIT_OK


def _handle_import(args: argparse.Namespace) -> int:
    from gaia.skills.capture import import_bundle, refuse_hub_url

    refuse_hub_url(args.source)
    with tempfile.TemporaryDirectory(prefix="gaia-skill-import-") as tmp:
        source_dir = _materialize_source(args.source, Path(tmp))
        result = import_bundle(
            source_dir,
            origin=args.source,
            name=args.name,
            manager=_manager(),
            force=args.force,
            allow_experimental=getattr(args, "allow_experimental", False),
        )

    print(f"✅ Imported skill '{result.name}' into {result.path}")
    if result.previous_tier != LOWEST_TIER:
        print(
            f"   Security tier reset: {result.previous_tier} → {LOWEST_TIER} "
            "(imported skills re-earn trust)."
        )
    if result.review_findings:
        print(f"   Audit verdict {result.verdict}:")
        for line in result.review_findings:
            print(f"     {line}")
    if result.has_code and not result.code_trusted:
        print(
            "   Its code stays inert until you review the findings and run: "
            f"gaia skill promote {result.name}"
        )
    print(f"   Inspect it with: gaia skill info {result.name}")
    return EXIT_OK


def _handle_add(args: argparse.Namespace) -> int:
    from gaia.skills.link import SECURITY_WARNING, add_from_link, preview_link

    preview = preview_link(args.link, manager=_manager())
    if args.pin is not None and (not args.pin or args.pin != preview.pin):
        raise SkillError(
            "This link changed after review. Preview it again before adding skills."
        )
    if args.as_json and args.list_only:
        print(json.dumps(preview.to_dict(), indent=2))
        return EXIT_OK
    if not args.as_json:
        print(f"Skills at {preview.source}:")
        for s in preview.skills:
            mark = "✗" if s.error else ("⚙" if s.has_code else "•")
            note = s.error or ("ships code" if s.has_code else "")
            if s.installed and not s.error:
                state = "will update" if s.update else "installed from elsewhere"
                note = (note + ", " if note else "") + state
            print(f"  {mark} {s.name}" + (f"  ({note})" if note else ""))
            if s.description:
                print(f"      {s.description}")
            if s.permissions:
                print("      permissions :")
                for grant in s.permissions:
                    print(f"        - {grant['text']} ({grant['grant']})")
            elif s.permissions_unreadable:
                print("      permissions : could not be read")
            else:
                print("      permissions : none declared")
            for finding in s.findings:
                print(f"      audit       : {finding}")
        print(f"\n⚠️  {SECURITY_WARNING}")
    if args.list_only:
        return EXIT_OK

    if not args.yes:
        if not sys.stdin.isatty():
            sys.stderr.write(
                "❌ Refusing to add skills without confirmation. Re-run with --yes "
                "once you have reviewed them.\n"
            )
            return EXIT_USAGE
        count = len(args.skills) if args.skills else "these"
        answer = input(f"Add {count} skill(s)? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Nothing was added.")
            return EXIT_OK

    result = add_from_link(
        args.link,
        args.skills,
        allow_code=args.allow_code,
        force=args.force,
        pin=preview.pin,
        manager=_manager(),
    )
    if args.as_json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        for added in result.added:
            print(f"✅ Added '{added['name']}'")
        for name, why in result.failed.items():
            print(f"❌ {name}: {why}")
    return EXIT_OK if result.added or not result.failed else EXIT_INVALID


def _handle_export(args: argparse.Namespace) -> int:
    # Preserve the copy export used before bundled skills became discoverable.
    # A pack ranks first at runtime, but must not replace a user's edits in a backup.
    manager = _manager()
    available = manager.discover()
    local_error = manager.discovery_errors.get(str(manager.user_root / args.name))
    if local_error:
        raise SkillValidationError(f"Cannot export '{args.name}': {local_error}")
    if args.name not in available:
        manager = _manager_for(args)
    skill = manager.load(args.name)
    source = skill.directory
    if source is None:  # pragma: no cover - discovery always sets a path
        raise SkillNotFoundError(f"Skill '{args.name}' has no directory on disk.")

    refuse_private(manager.user_root, "export", name=skill.name, directory=source)

    output = Path(args.output) if args.output else Path.cwd() / f"{skill.name}.zip"
    output.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                bundle.write(path, arcname=f"{skill.name}/{path.relative_to(source)}")

    print(f"✅ Exported skill '{skill.name}' to {output}")
    print(f"   Import it elsewhere with: gaia skill import {output}")
    return EXIT_OK


def _handle_private(args: argparse.Namespace) -> int:
    """Set or clear the mark that keeps an added skill from being shared."""
    from gaia.skills.private import set_private

    set_private(_manager().user_root, args.name, not args.off)
    if args.off:
        print(
            f"✅ '{args.name}' is no longer private: it can be exported and published."
        )
    else:
        print(f"✅ '{args.name}' is private: GAIA won't export or publish it.")
    return EXIT_OK


def _handle_access(args: argparse.Namespace) -> int:
    """Show or set an added skill's level and its kept "Always run"s."""
    from gaia.skills.access import (
        SkillAccessConfirmError,
        drop_always_run,
        get_access,
        set_level,
    )

    root = _manager().user_root
    view = get_access(root, args.name)
    if args.forget_always_run:
        view = drop_always_run(root, args.name)
    if args.level:
        try:
            view = set_level(root, args.name, args.level, confirmed=args.yes)
        except SkillAccessConfirmError as exc:
            if args.as_json or not sys.stdin.isatty():
                sys.stderr.write(f"❌ {exc} Add --yes.\n")
                return EXIT_INVALID
            print(str(exc))
            if input("Turn on read-write? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return EXIT_INVALID
            view = set_level(root, args.name, args.level, confirmed=True)

    if args.as_json:
        print(json.dumps(view, indent=2))
        return EXIT_OK
    print(
        f"{view['name']}: {view['level'] or 'not reviewed, so it follows the usual rules'}"
    )
    for grant in view["always_run"]:
        what = "every change" if grant["all_changes"] else grant["label"]
        print(f"   always run: {what}")
    return EXIT_OK


def _handle_audit(args: argparse.Namespace) -> int:
    """Run the pre-publish security audit (issue #2468)."""
    from gaia.skills.audit import (
        SEVERITY_ORDER,
        audit_skill,
        render_json,
        render_sarif,
        render_text,
    )

    # The tier override goes into the audit, not onto the report afterwards, so
    # the verdict and its tier-claim findings always agree with each other.
    report = audit_skill(args.path, tier=getattr(args, "tier", None))

    show_snippets = getattr(args, "show_snippets", False)

    if getattr(args, "as_json", False):
        print(render_json(report, include_snippets=show_snippets))
    else:
        print(render_text(report, include_snippets=show_snippets))

    if getattr(args, "output", None):
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            render_json(report, include_snippets=show_snippets), encoding="utf-8"
        )

    if getattr(args, "sarif", None):
        destination = Path(args.sarif)
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Default the prefix to the audited path so SARIF uploaded from a repo
        # checkout anchors to the real file, not a bare 'tools.py' at the root.
        prefix = getattr(args, "path_prefix", None)
        if prefix is None:
            prefix = _repo_relative_prefix(args.path)
        destination.write_text(
            render_sarif(report, include_snippets=show_snippets, path_prefix=prefix),
            encoding="utf-8",
        )

    fail_on = getattr(args, "fail_on", None)
    if fail_on and report.worst is not None:
        if SEVERITY_ORDER.index(report.worst) >= SEVERITY_ORDER.index(fail_on):
            return EXIT_BLOCK

    return {"ALLOW": EXIT_OK, "REVIEW": EXIT_REVIEW, "BLOCK": EXIT_BLOCK}[
        report.verdict
    ]


def _repo_relative_prefix(audited_path: str) -> str:
    """The audited directory relative to the repo root, for SARIF paths.

    Falls back to an empty prefix (paths relative to the skill) when the skill is
    outside the working directory — an absolute or ``../`` SARIF path would be
    rejected by code scanning, so no prefix is better than a wrong one.
    """
    try:
        relative = Path(audited_path).resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        return ""
    return relative.as_posix()


def _handle_promote(args: argparse.Namespace) -> int:
    """Trust a captured skill's code — the one human gate on captured code.

    Not to be confused with ``gaia skill trust``: *trust* manages the signing
    keys this machine accepts for hub installs; *promote* audits and trusts one
    local **captured** skill's code so ``load_skill`` may register its tools.
    """
    from gaia.skills.capture import promote_skill

    result = promote_skill(args.name)
    if result.promoted:
        print(f"✅ Promoted skill '{result.name}': audit verdict ALLOW.")
        print(
            "   Its tools will register on the next load "
            f"(load_skill('{result.name}') in a session, after unloading if "
            "currently loaded)."
        )
        return EXIT_OK

    sys.stderr.write(
        f"❌ Promote of '{result.name}' refused: audit verdict "
        f"{result.verdict}. {result.reason}\n"
    )
    for line in result.findings:
        sys.stderr.write(f"   {line}\n")
    sys.stderr.write(
        "   The skill stays loadable instruction-only; its code remains "
        "inert. Fix the findings and re-run 'gaia skill promote', or remove "
        f"the skill with 'gaia skill remove {result.name}'.\n"
    )
    return EXIT_REVIEW if result.verdict == "REVIEW" else EXIT_BLOCK


def _handle_migrate(args: argparse.Namespace) -> int:
    sources = find_source_skills(args.source)
    if len(sources) > 1 and args.name:
        sys.stderr.write(
            f"❌ --name applies to a single skill, but {args.source} holds "
            f"{len(sources)} skills. Migrate them one at a time to rename, or drop "
            "--name to keep each skill's own name.\n"
        )
        return EXIT_USAGE

    destination = Path(args.out).expanduser() if args.out else _manager().user_root
    outcomes: list[MigrationOutcome] = []
    for source in sources:
        try:
            outcomes.append(
                migrate_skill_dir(source, vendor=args.vendor, name=args.name)
            )
        except SkillError as exc:
            # One undetectable skill must not hide the report for the rest of a
            # collection — the same treatment no-frontmatter sources already get.
            outcomes.append(
                MigrationOutcome(
                    source=Path(source), vendor="unknown", blockers=[str(exc)]
                )
            )

    installed: dict[str, str] = {}
    install_errors: dict[str, str] = {}
    if not args.dry_run:
        for outcome in outcomes:
            if not outcome.migrated:
                continue
            try:
                target = install_migrated(
                    outcome,
                    destination,
                    force=args.force,
                    allow_experimental=getattr(args, "allow_experimental", False),
                )
            except SkillError as exc:
                # One collision must not hide the report for the rest of a batch.
                # Tracked apart from `blockers`: the skill migrated fine, it just
                # could not be written, which is a different thing to tell a user.
                install_errors[outcome.name] = f"{exc}"
                continue
            installed[outcome.name] = str(target)

    migrated = [o for o in outcomes if o.migrated]
    refused = [o for o in outcomes if not o.migrated]

    if getattr(args, "as_json", False):
        payload = {
            "source": str(args.source),
            "destination": None if args.dry_run else str(destination),
            "dry_run": bool(args.dry_run),
            "total": len(outcomes),
            "migrated": len(migrated),
            "unmigratable": len(refused),
            "install_errors": install_errors,
            "skills": [
                {
                    **o.to_dict(),
                    "installed_at": installed.get(o.name),
                    "install_error": install_errors.get(o.name),
                }
                for o in outcomes
            ],
        }
        print(json.dumps(payload, indent=2))
        return EXIT_INVALID if (refused or install_errors) else EXIT_OK

    report = format_report(outcomes)
    if report:
        print(report, end="")

    verb = "Would migrate" if args.dry_run else "Migrated"
    print(f"{verb} {len(migrated)}/{len(outcomes)} skill(s) to GAIA format.")
    if installed and not args.dry_run:
        print(f"   Installed {len(installed)} into {destination}")
        print(
            "   Every migrated skill is at the experimental tier — review it, then: "
            f"gaia skill info {next(iter(installed))}"
        )
    if install_errors:
        print(
            f"\n{len(install_errors)} skill(s) migrated but could not be written:",
            file=sys.stderr,
        )
        for name, message in install_errors.items():
            print(f"  {name}: {message}", file=sys.stderr)
        if not refused:
            return EXIT_INVALID
    if refused:
        print(
            f"\n{len(refused)} skill(s) could not be migrated (see ✗ above). A "
            "migrated skill lands at the experimental tier and gets the same checks "
            "as 'gaia skill import', so a skill needing a CLI, files, or another "
            "capability above that tier is refused rather than silently stripped "
            "of the permission. Install a published copy signed at a higher tier.",
            file=sys.stderr,
        )
        return EXIT_INVALID
    return EXIT_OK


# ----------------------------------------------------------------------
# Marketplace verbs (#2467)
# ----------------------------------------------------------------------


def _handle_search(args: argparse.Namespace) -> int:
    from gaia.skills.hub import search_skills

    found = search_skills(args.query, base_url=args.hub_url)
    results = found.entries

    if getattr(args, "as_json", False):
        print(
            json.dumps(
                {
                    "query": args.query,
                    "offline": found.offline,
                    "generated_at": found.generated_at,
                    "age_seconds": found.age_seconds,
                    "age_text": found.age_text,
                    "stale": found.stale,
                    "skills": results,
                },
                indent=2,
            )
        )
        return EXIT_OK

    # Say so before the results, not after: a stale list read as current is how a
    # user ends up installing something that was unpublished.
    if found.stale:
        from gaia.hub.catalog import CACHE_STALE_AFTER_SECONDS

        days = round(CACHE_STALE_AFTER_SECONDS / 86400)
        print(
            f"⚠ This offline copy was last refreshed {found.age_text} — over {days} "
            "days old. New skills may be missing, listed skills may no longer be "
            "available, and a skill's security tier may have changed. Reconnect "
            "and try again, or check GAIA_HUB_URL.",
            file=sys.stderr,
        )
    elif found.offline:
        print(
            "⚠ GAIA couldn't refresh the list of skills. Showing an offline "
            f"copy from {found.age_text}. It may be stale.",
            file=sys.stderr,
        )

    if not results:
        target = f" matching {args.query!r}" if args.query else ""
        print(f"No published skills{target}.")
        if args.query:
            print(
                "  Try a broader query or run 'gaia skill search' to list all skills."
            )
        return EXIT_OK

    print(f"{'NAME':<28} {'VERSION':<10} {'TIER':<13} {'TOOLS':<6} DESCRIPTION")
    for entry in results:
        metadata = entry.get("skill_metadata") or {}
        tools = len(metadata.get("tools") or [])
        description = (entry.get("description") or "").replace("\n", " ")
        if len(description) > 48:
            description = description[:45] + "..."
        print(
            f"{entry.get('id', '?'):<28} {entry.get('latest_version', '-'):<10} "
            f"{entry.get('security_tier', '-'):<13} {tools:<6} {description}"
        )
    origin = "Offline copy last refreshed" if found.offline else "Results fetched"
    print(f"\n{origin} {found.age_text}.")
    print("Install one with: gaia skill install <name>")
    return EXIT_OK


def _handle_install(args: argparse.Namespace) -> int:
    from gaia.skills.install import install_skill

    result = install_skill(
        args.reference,
        manager=_manager(),
        base_url=args.hub_url,
        allow_experimental=args.allow_experimental,
        force=args.force,
        assume_yes=args.assume_yes,
    )

    if getattr(args, "as_json", False):
        print(
            json.dumps(
                {
                    "name": result.name,
                    "version": result.version,
                    "path": str(result.path),
                    "requested": result.requested,
                    "claimed_tier": result.claimed_tier,
                    "attested_tier": result.attested_tier,
                    "installed_tier": result.installed_tier,
                    "signature": (
                        result.signature.describe() if result.signature else "unsigned"
                    ),
                    "permissions": result.permissions,
                },
                indent=2,
            )
        )
        return EXIT_OK

    print(f"✅ Installed skill '{result.name}' {result.version} → {result.path}")
    print(f"   requested   : {result.requested}")
    print(
        f"   provenance  : {result.signature.describe() if result.signature else 'unsigned'}"
    )
    print(f"   tier        : {result.installed_tier}")
    if result.downgraded:
        print(
            f"   ⚠ tier reduced: claimed '{result.claimed_tier}', but its signature "
            f"attests only '{result.attested_tier}'."
        )
    if result.permissions:
        print(f"   permissions : {', '.join(result.permissions)}")
    if result.replaced_version:
        print(f"   replaced    : {result.replaced_version}")
    print(f"   Inspect it with: gaia skill info {result.name}")
    return EXIT_OK


def _handle_remove(args: argparse.Namespace) -> int:
    from gaia.skills.install import remove_skill

    result = remove_skill(args.name, manager=_manager())
    version = f" {result.version}" if result.version else ""
    print(f"✅ Removed skill '{result.name}'{version} from {result.path}")
    if not result.was_locked:
        print("   (no lock entry was tracked for this skill)")
    return EXIT_OK


def _handle_lock(args: argparse.Namespace) -> int:
    """Check the user root against ``skill-lock.json``, or re-record it."""
    from gaia.skills.drift import (
        DRIFT_REAUDIT,
        DRIFT_UNRECORDED,
        DRIFT_UNTRACKED,
        check_drift,
        relock,
    )

    root = _manager().user_root

    if getattr(args, "relock", False):
        return _render_relock(relock(root), root, as_json=args.as_json)

    report = check_drift(root)

    if getattr(args, "as_json", False):
        print(json.dumps(report.to_dict(), indent=2))
        return EXIT_OK if report.clean else EXIT_INVALID

    if report.clean:
        print(f"✅ {report.lock_file} matches what is installed in {root}")
        return EXIT_OK

    # Untracked is excluded from the verdict, not from the report: it is the
    # expected residue of create/import/migrate, and one of them must not turn
    # "your skills predate digests" back into "your skills differ".
    unrecorded = [d for d in report.drifts if d.kind == DRIFT_UNRECORDED]
    notable = [d for d in report.drifts if d.kind != DRIFT_UNTRACKED]
    if unrecorded and len(unrecorded) == len(notable):
        untracked = len(report.drifts) - len(unrecorded)
        also = f", plus {untracked} the lock does not track" if untracked else ""
        print(
            f"⚠ {len(unrecorded)} skill(s) in {root} predate content digests, so "
            f"{report.lock_file.name} cannot verify them{also}:\n",
            file=sys.stderr,
        )
        print(report.render(), file=sys.stderr)
        return EXIT_INVALID

    reaudit = [d for d in report.drifts if d.kind == DRIFT_REAUDIT]
    if reaudit and len(reaudit) == len(notable):
        print(
            f"⚠ {len(reaudit)} skill(s) in {root} were checked by an older GAIA "
            "and need re-auditing under this version's rules. Their files are "
            "unchanged; their code stays off until you re-check them:\n",
            file=sys.stderr,
        )
        print(report.render(), file=sys.stderr)
        return EXIT_INVALID

    fatal, warnings = len(report.fatal), len(report.warnings)
    print(
        f"⚠ {len(report.drifts)} difference(s) between {root} and "
        f"{report.lock_file.name} ({fatal} blocking, {warnings} advisory):\n",
        file=sys.stderr,
    )
    print(report.render(), file=sys.stderr)
    if fatal:
        print(
            "\nThe blocking ones are signature-backed skills whose files changed, "
            "so they will refuse to load until reinstalled — the tier they carry "
            "was earned by different bytes.",
            file=sys.stderr,
        )
    print(
        "\nRe-record the state you intended with: gaia skill lock --relock",
        file=sys.stderr,
    )
    return EXIT_INVALID


def _render_relock(result: "RelockResult", root: Path, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result.to_dict(), indent=2))
        return EXIT_INVALID if result.refused else EXIT_OK

    if not result.changed and not result.refused:
        print(f"✅ Nothing to re-record — {result.lock_file} already matches {root}")
        return EXIT_OK

    if result.changed:
        print(f"✅ Re-recorded {result.lock_file}")
        if result.updated:
            print(f"   updated : {', '.join(result.updated)}")
        if result.added:
            print(f"   now tracked (source: local) : {', '.join(result.added)}")
        if result.removed:
            print(f"   dropped (no longer installed) : {', '.join(result.removed)}")

    if not result.refused:
        return EXIT_OK

    names = ", ".join(sorted({d.skill for d in result.refused}))
    print(
        f"\n❌ Refused to re-record {names}: installed at a signature-backed tier "
        "over bytes this lock cannot vouch for. Writing a digest now would leave "
        "the lock asserting a publisher signature over content nothing verified.",
        file=sys.stderr,
    )
    for drift in result.refused:
        print(f"  ✗ [{drift.kind}] {drift.skill}: {drift.summary}", file=sys.stderr)
        print(f"      → {drift.remediation}", file=sys.stderr)
    return EXIT_INVALID


def _handle_publish(args: argparse.Namespace) -> int:
    from gaia.hub.publisher import PublisherError, get_hub_token
    from gaia.skills.publish import publish_skill

    try:
        # A dry run uploads nothing, so an unreadable keyring must not stop it.
        token = "" if args.dry_run else get_hub_token() or ""
    except PublisherError as exc:
        sys.stderr.write(f"❌ {exc}\n")
        return EXIT_INVALID
    result = publish_skill(
        Path(args.directory),
        token=token,
        hub_url=args.hub_url,
        key_name=args.key_name,
        publisher=args.publisher,
        unsigned=args.unsigned,
        audit_report=Path(args.audit_report) if args.audit_report else None,
        dry_run=args.dry_run,
    )

    verb = "Would publish" if args.dry_run else "Published"
    print(f"✅ {verb} skill '{result.name}' {result.version}")
    print(f"   artifact    : {result.artifact_filename}")
    print(f"   tier        : {result.security_tier}")
    provenance = f"signed with key {result.key_id}" if result.signed else "unsigned"
    print(f"   signature   : {provenance}")
    if result.audit is not None:
        print(
            f"   audit       : {result.audit.verdict} "
            f"({result.audit.engine}, {len(result.audit.findings)} finding(s))"
        )
    published = (result.response or {}).get("published") or {}
    if published.get("latest_version"):
        print(f"   latest      : {published['latest_version']}")
    if args.dry_run:
        print("   Nothing was uploaded (--dry-run).")
    else:
        print(f"   Find it with: gaia skill search {result.name}")
    return EXIT_OK


def _handle_keygen(args: argparse.Namespace) -> int:
    from gaia.skills.signing import generate_key, keys_dir

    root = _manager().user_root
    key = generate_key(root, name=args.key_name, force=args.force)
    directory = keys_dir(root)
    print(f"✅ Generated signing key '{args.key_name}' ({key.key_id})")
    print(f"   private : {directory / f'{args.key_name}.key'}  (keep this secret)")
    print(f"   public  : {directory / f'{args.key_name}.pub'}")
    print(
        "\n   Share the PUBLIC key with anyone who should trust your skills; they "
        "run:\n"
        "     gaia skill trust add <public-key> --publisher <you>"
    )
    return EXIT_OK


def _handle_trust(args: argparse.Namespace) -> int:
    from gaia.skills.signing import BUILTIN_TRUSTED_KEYS, TrustStore

    action = getattr(args, "trust_action", None)
    if action is None:
        sys.stderr.write(
            "gaia skill trust: missing action. Try 'gaia skill trust --help'.\n"
        )
        return EXIT_USAGE

    root = _manager().user_root
    store = TrustStore.load(root)

    if action == "list":
        print(f"{'KEY ID':<34} {'ROLE':<11} {'ATTESTS':<13} PUBLISHER")
        builtin = {
            k: v for k, v in BUILTIN_TRUSTED_KEYS.items() if k not in store.entries
        }
        for source, entries in (("built-in", builtin), ("", store.entries)):
            for entry in entries.values():
                attests = "verified" if entry["role"] == ROLE_AMD else "community"
                publisher = entry.get("publisher") or "-"
                if source:
                    publisher = f"{publisher} ({source})"
                print(
                    f"{entry['key_id']:<34} {entry['role']:<11} {attests:<13} "
                    f"{publisher}"
                )
        return EXIT_OK

    if action == "add":
        material = args.public_key
        candidate = Path(material).expanduser()
        if candidate.is_file():
            material = candidate.read_text(encoding="utf-8").strip()
        identifier = store.add(
            public_key_b64=material, publisher=args.publisher, role=args.role
        )
        store.save()
        attests = "verified" if args.role == ROLE_AMD else "community"
        print(f"✅ Trusting key {identifier} (role={args.role}, attests '{attests}')")
        print(f"   Trust store: {store.path}")
        return EXIT_OK

    if args.key_id in BUILTIN_TRUSTED_KEYS and args.key_id not in store.entries:
        sys.stderr.write(
            f"❌ Key {args.key_id} is built into GAIA (it signs the skills GAIA "
            "publishes), so it cannot be removed from the trust store. To stop "
            "using a skill signed by it, run 'gaia skill remove <name>'.\n"
        )
        return EXIT_USAGE
    if not store.remove(args.key_id):
        sys.stderr.write(
            f"❌ Key {args.key_id} is not in the trust store at {store.path}. List "
            "trusted keys with 'gaia skill trust list'.\n"
        )
        return EXIT_NOT_FOUND
    store.save()
    print(f"✅ Removed key {args.key_id} from the trust store")
    print(
        "   Skills signed by it now attest only "
        f"'{LOWEST_TIER}'; already-installed copies keep the tier they were "
        "installed at (see skill-lock.json)."
    )
    return EXIT_OK


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _skill_summary(skill: Skill) -> dict:
    return {
        "name": skill.name,
        "description": skill.description,
        "version": skill.version,
        "license": skill.license,
        "security_tier": skill.security_tier,
        "root": skill.root,
        "read_only": skill.read_only,
        "path": str(skill.directory) if skill.directory else None,
        "instruction_only": skill.is_instruction_only,
        "tools": [skill.namespaced_tool_name(n) for n in skill.tool_names],
        "tools_required": list(skill.gaia.tools_required),
        "permissions": list(skill.gaia.permissions),
    }


def _materialize_source(source: str, workdir: Path) -> Path:
    """Return a directory containing the source skill, downloading/unzipping."""
    scheme = source.split("://", 1)[0].lower() if "://" in source else ""
    if scheme == "https":
        archive = _download(source, workdir / "download.zip")
        return _unpack(archive, workdir / "unpacked")
    if scheme:
        raise SkillValidationError(
            f"Refusing to import {source!r}: only https URLs are accepted, because "
            "a skill fetched over an unencrypted connection can be altered in "
            "transit. Use the https:// form of the URL, or download the .zip "
            "yourself and pass its local path."
        )

    path = Path(source).expanduser()
    if path.is_dir():
        return path
    if path.suffix == ".zip" and path.is_file():
        return _unpack(path, workdir / "unpacked")

    raise SkillValidationError(
        f"Cannot import {source!r}: it is neither a directory, a .zip bundle, nor an "
        "https URL. Point 'gaia skill import' at a skill folder containing "
        f"{SKILL_FILENAME}, at a .zip produced by 'gaia skill export', or at a URL "
        "serving one."
    )


def _download(url: str, destination: Path) -> Path:
    import requests

    log.info("Downloading skill bundle from %s", url)
    try:
        response = requests.get(url, timeout=60, stream=True)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise SkillError(
            f"Could not download {url}: {exc}. Check the URL and your network, then "
            "retry — or download the .zip yourself and pass the local path."
        ) from exc

    if not str(response.url).lower().startswith("https://"):
        response.close()
        raise SkillValidationError(
            f"Refusing to import {url}: it redirected to {response.url}, which is "
            "not https. Ask the publisher for an https download link, or download "
            "the .zip yourself and pass its local path."
        )

    final_url = str(response.url)
    if final_url != url:
        from gaia.skills.capture import refuse_hub_url

        # A redirect can land on the hub, same as capture's fetch.
        try:
            refuse_hub_url(final_url)
        except SkillError:
            response.close()
            raise

    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as handle:
        for chunk in response.iter_content(chunk_size=65536):
            handle.write(chunk)
    return destination


def _unpack(archive: Path, destination: Path) -> Path:
    """Extract a skill .zip, refusing unsafe entries, and return its root."""
    from gaia.skills import install as skill_install

    try:
        safe_extract(
            archive,
            destination,
            kind="zip",
            max_member_bytes=skill_install.BUNDLE_MAX_MEMBER_BYTES,
            max_total_bytes=skill_install.BUNDLE_MAX_TOTAL_BYTES,
        )
    except ArchiveSizeError as exc:
        raise SkillValidationError(
            f"Refusing to extract {archive}: {exc}. The bundle is larger than "
            "GAIA allows for a skill; nothing was imported."
        ) from exc
    except ArchiveError as exc:
        raise SkillValidationError(
            f"Refusing to extract {archive}: {exc}. The bundle is malformed or "
            "hostile."
        ) from exc
    except zipfile.BadZipFile as exc:
        raise SkillValidationError(
            f"{archive} is not a valid .zip bundle: {exc}. Export it with "
            "'gaia skill export <name>' and retry."
        ) from exc

    return _find_skill_root(destination, archive)


def _find_skill_root(directory: Path, origin: Path) -> Path:
    """Locate the directory holding SKILL.md inside an extracted bundle."""
    if (directory / SKILL_FILENAME).is_file():
        return directory
    candidates = sorted(directory.glob(f"*/{SKILL_FILENAME}"))
    if len(candidates) == 1:
        return candidates[0].parent
    if not candidates:
        raise SkillValidationError(
            f"No {SKILL_FILENAME} found in {origin}. A skill bundle must contain "
            f"{SKILL_FILENAME} at its root or one level down."
        )
    names = ", ".join(c.parent.name for c in candidates)
    raise SkillValidationError(
        f"{origin} contains more than one skill ({names}). Import them one at a time "
        "by extracting the bundle and pointing 'gaia skill import' at a single folder."
    )


def _scaffold_body(name: str, *, with_tools: bool) -> str:
    title = name.replace("-", " ").title()
    if with_tools:
        return (
            f"# {title}\n\n"
            "Explain when the model should reach for this skill and how to use its "
            "tools.\n\n"
            f"1. Call `{name}/example_tool` with the text to process.\n"
            "2. Summarize the result for the user.\n"
        )
    return (
        f"# {title}\n\n"
        "Write the procedure the model should follow. Keep it concrete — numbered "
        "steps beat prose.\n\n"
        "1. First step.\n2. Second step.\n3. What 'done' looks like.\n"
    )


_SCAFFOLD_TOOLS = '''# Tools provided by this skill.
# Every function here must have a matching entry in metadata.gaia.tools —
# a mismatch makes the skill fail to load (by design, no partial loads).

from gaia.agents.base.tools import tool


@tool
def example_tool(text: str) -> dict:
    """Replace this with what your tool does."""
    return {"echo": text}
'''
