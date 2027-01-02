# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Skill package operations for one native chat. Activation stays in gaiacpp."""

import base64
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from gaia.agents.base.call_risk import (
    EXACT_TEXT_ARG,
    NEEDS_PERSON_ARG,
    NEW_FILES_ARG,
    RISK_NOTE_ARG,
)
from gaia.agents.base.surfaces import AGENT_UI, in_app
from gaia.agents.base.tool_grants import (
    BROWSER_PANE_SKILL,
    DEV_SERVER_TOOL,
    SITE_ARG,
    grant_scope,
)
from gaia.agents.base.tool_outcome import (
    FAILED_STATUSES,
    tool_result_dict,
    tool_result_error_fields,
    tool_result_failed,
    watch_changes,
)
from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin
from gaia.agents.tools.email_tools import EmailToolsMixin
from gaia.agents.tools.skill_library_tools import (
    SkillLibraryToolsMixin,
    hub_install,
)
from gaia.browser._pane_bridge import DISCOVERY_ENV
from gaia.connectors.activations import FLAGSHIP_AGENT_ID
from gaia.connectors.context import _agent_context
from gaia.native_service import json_value, run_service, serve_requests
from gaia.security import PathValidator
from gaia.skills.manager import SkillManager
from gaia.skills.saves import SavesFiles, saves_unasked

_OPERATIONS = {
    "search_skill_hub": {"query"},
    "check_skill_install": {"name", "version"},
    "install_skill": {"name", "version"},
    "capture_skill": {"source", "name"},
    "remove_skill": {"name"},
}


def _copy_installed_tool(params, target):
    from gaia.skills.audit.findings import auditable_files, content_digest
    from gaia.skills.capture import code_is_deferred
    from gaia.skills.lock import SkillLock
    from gaia.skills.manager import ROOT_USER

    args = params["args"]
    manager = SkillManager(include_claude_roots=False)
    skill = manager.load(args["skill"])
    folder = skill.directory
    if (
        skill.root != ROOT_USER
        or folder is None
        or folder.is_symlink()
        or folder.resolve() != manager.user_root.resolve() / skill.name
        or folder.resolve() != Path(params["directory"]).resolve()
    ):
        raise PermissionError(
            "Only the active installed user skill can supply Python tools"
        )
    if args["tool"] not in skill.tool_names:
        raise ValueError("Tool is not declared by this skill")
    entry = SkillLock.load(manager.user_root).get(skill.name)
    if not entry or not entry.code_trusted or code_is_deferred(skill):
        raise PermissionError(
            "Skill code is not trusted. Install through GAIA or promote a captured skill first."
        )
    expected = entry.code_digest if entry.captured else entry.content_digest
    if not expected:
        raise PermissionError(
            "No recorded skill digest. Reinstall or promote the skill."
        )
    # Import only bytes covered by the lock, without stale bytecode or links.
    # Rehash the private copy so an edit between the check and import is refused.
    for source in auditable_files(folder):
        destination = target / source.relative_to(folder)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    if content_digest(target) != expected:
        raise PermissionError(
            "Skill files changed. Reinstall or promote the skill again."
        )

    # The loader looks beside the skill for its installed tier. Carry that
    # record with the verified bytes so a temporary folder cannot lose it.
    snapshot = SkillLock.load(target.parent)
    snapshot.record(entry)
    snapshot.save()


def _check_connectors(permissions, name):
    from gaia.connectors.activations import is_agent_active
    from gaia.connectors.grants import check_agent_grant
    from gaia.skills.permissions import NETWORK_CONNECTOR_ID, connector_requirements

    for requirement in connector_requirements(permissions, skill_name=name):
        connector = requirement.connector_id
        if connector == NETWORK_CONNECTOR_ID:
            # Ordinary web access has no account. The online switch, explicit
            # call approval and installed tier still apply.
            continue
        if requirement.required_scopes:
            if not check_agent_grant(
                connector, FLAGSHIP_AGENT_ID, list(requirement.required_scopes)
            ):
                raise PermissionError(
                    f"Skill {name} requires a grant for {connector} with scopes {', '.join(requirement.required_scopes)}"
                )
        elif not is_agent_active(connector, FLAGSHIP_AGENT_ID):
            # mcp:connect requires an activation. An empty scope list would
            # pass a grant check even when this agent has no grants at all.
            raise PermissionError(
                f"Activate {connector} for {FLAGSHIP_AGENT_ID} before using {name}"
            )


def _copy_starter(bundle, target):
    # Only the native host supplies starter bytes, outside the model arguments.
    for relative, encoded in bundle.items():
        path = Path(relative)
        if path.anchor or ".." in path.parts or ":" in relative or "\\" in relative:
            raise ValueError("Invalid starter file path")
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(base64.b64decode(encoded, validate=True))


class _NativeConsole:
    """What a skill may ask about who answers. The native app shows the card."""

    asks_past_preapproval = True
    background_mode = False

    def __init__(self, attended, sites):
        self.answers_confirmations = attended
        # The sites this chat's pane may already read, as "always" answers on them.
        scopes = [grant_scope("browser_open", {SITE_ARG: site}) for site in sites]
        self._grants = {key for scope in scopes if scope for key in scope.keys}
        self.preapproved = False

    def auto_approve_confirmations_enabled(self):
        return self.preapproved

    def session_grants(self):
        return self._grants

    def call_is_granted(self, tool, args):
        scope = grant_scope(tool, args)
        return scope is not None and all(key in self._grants for key in scope.keys)


class _SkillHost(EmailToolsMixin, BrowserUseToolsMixin):
    """The agent a skill's tools run for: its mailbox, browser pane, folders and gate."""

    def __init__(self, params):
        self.config = SimpleNamespace(
            surface=params.get("surface"), ui_session_id=params.get("session")
        )
        self.console = _NativeConsole(
            params.get("attended", True), params.get("sites", ())
        )
        # Sites the chat may read inside a page, but not act on.
        self._read_sites = frozenset(params.get("read_sites", ()))
        self.path_validator = PathValidator(
            allowed_paths=params["roots"], interactive_check=lambda: False
        )
        self._email_uncertain_by_call = set(params.get("uncertain", ()))
        self._skill_files_made = dict(params.get("made", {}))
        self._completion_evidence = None
        self._tool_overrides = {}
        self.tools = {}

    def _granted_frames(self, tool_name):
        granted = super()._granted_frames(tool_name)
        if tool_name != "browser_screenshot" or not self._read_sites:
            return granted
        return lambda origin: origin in self._read_sites or bool(
            granted and granted(origin)
        )

    def confirmation_hooks(self):
        return self.CONFIRMATION_HOOKS

    def track_saves(self, scratch):
        """check_write records the resolved target and its state before any write."""
        from gaia.agents.base.completion import CompletionEvidence

        self._completion_evidence = CompletionEvidence(
            "", os.getcwd(), scratch=scratch, validator=self.path_validator
        )
        return self._completion_evidence

    def _tool_requires_confirmation(self, name, args=None):
        entry = self.tools.get(name) or {}
        # Read-only by default, these tools can also save results to disk.
        output = {
            "slide-decks/verify_deck": "render_dir",
            "log-triage/triage_logs": "output_path",
        }.get(name)
        saves = bool(output and args and args.get(output))
        if saves or entry.get("requires_confirmation"):
            return not saves_unasked(self, entry, args)
        return self.browser_call_needs_confirmation(name, args)


class _SkillImports:
    """Gives one call its own helper modules and forgets them when it ends."""

    def __init__(self, folder, scratch):
        found = {
            path.stem if path.is_file() else path.name
            for path in folder.iterdir()
            if path.suffix == ".py" or (path.is_dir() and any(path.glob("*.py")))
        }
        self._names = found - sys.stdlib_module_names - {"gaia", "__main__"}
        self._scratch = self._real(scratch) + os.sep
        self._before = dict(sys.modules)
        # A same-named module from elsewhere would be used instead of the copy.
        for name in self._before:
            if self._supplied(name):
                del sys.modules[name]

    def close(self):
        """Call before the folder is deleted: a deleted short path can't resolve."""
        dropped = [
            name
            for name, module in list(sys.modules.items())
            if module is not self._before.get(name)
            and (self._supplied(name) or self._in_scratch(module))
        ]
        for name in dropped:
            del sys.modules[name]
        for name, module in self._before.items():
            if name in dropped or self._supplied(name):
                sys.modules[name] = module

    def _supplied(self, name):
        return name.partition(".")[0] in self._names

    def _in_scratch(self, module):
        # Read the dict: getattr can trigger a lazy module's import.
        found = getattr(module, "__dict__", {})
        paths = [found.get("__file__"), *(found.get("__path__") or ())]
        return any(
            isinstance(path, str) and self._real(path).startswith(self._scratch)
            for path in paths
        )

    @staticmethod
    def _real(path):
        return os.path.normcase(os.path.realpath(path))


class _SkillCall:
    """One call: checked first, then run once the native app has its approval."""

    def __init__(self, params):
        self._params = params
        args = params["args"]
        if set(args) != {"skill", "tool", "arguments"} or not isinstance(
            args["arguments"], dict
        ):
            raise ValueError(
                "Expected a skill, a declared tool and an arguments object"
            )
        self._name = args["skill"]
        self._tool = args["tool"]
        self._kwargs = args["arguments"]
        if (
            not isinstance(self._name, str)
            or not self._name
            or self._name in (".", "..")
            or any(c in self._name for c in "/\\:")
        ):
            raise ValueError("Invalid skill name")
        self._scratch = tempfile.TemporaryDirectory(prefix="gaia-skill-call-")
        self._skill = None
        self._host = None
        self._call = None
        self._bound = None
        self._entry = None
        self._changes = False
        self._imports = None

    def close(self):
        if self._bound is not None:
            self._bound.__exit__(None, None, None)
            self._bound = None
        if self._entry is not None:
            from gaia.skills.loader import unregister_skill_tools

            self._entry = None
            unregister_skill_tools(self._name)
        if self._imports is not None:
            self._imports.close()
            self._imports = None
        self._scratch.cleanup()

    def prepare(self):
        """What the card shows and whether to ask, or the skill's own refusal."""
        from gaia.skills.binaries import resolve_binary_policies
        from gaia.skills.context import path_argument_refusal
        from gaia.skills.format import parse_skill_file
        from gaia.skills.manager import ROOT_AGENT_BUNDLED, ROOT_USER

        starter = "starter" in self._params
        target = Path(self._scratch.name) / self._name
        target.mkdir()
        if starter:
            _copy_starter(self._params["starter"], target)
            root = ROOT_AGENT_BUNDLED
        else:
            _copy_installed_tool(self._params, target)
            root = ROOT_USER
        self._skill = parse_skill_file(target, root=root)
        if self._skill.name != self._name or self._tool not in self._skill.tool_names:
            raise PermissionError("Skill declaration changed before execution")
        permissions = self._skill.parsed_permissions()
        _check_connectors(permissions, self._name)
        resolve_binary_policies(permissions, skill_name=self._name)
        if self._params.get("pane_file"):
            # The chat's own window: another GAIA may share this agent program.
            os.environ[DISCOVERY_ENV] = self._params["pane_file"]
        self._host = _SkillHost(self._params)
        os.chdir(self._params["cwd"])
        refusal = path_argument_refusal(self._host, self._kwargs)
        if refusal:
            raise PermissionError(refusal["error"])
        if not starter:
            # An installed skill's code is not imported before a person says yes.
            return {"asks": True}
        refused, shown, asks = self._check()
        if refused is not None:
            return {"refused": refused}
        reply = {"asks": asks, "changes": self._changes, "shown": shown}
        # Whether "always" may answer this tool's later calls in this chat.
        if getattr(self._entry.get("preflight"), "chat_grant", False):
            reply["chat_grant"] = True
        return reply

    def _check(self):
        """The skill's own check: ``(refusal, what the card shows, whether to ask)``."""
        from gaia.skills.context import bind
        from gaia.skills.loader import register_skill_tools

        host, qualified = self._host, self._skill.namespaced_tool_name(self._tool)
        self._imports = _SkillImports(self._skill.directory, self._scratch.name)
        host.tools = register_skill_tools(self._skill)
        self._entry = host.tools[qualified]
        if self._params.get("session"):
            host.register_browser_use_tools()
        self._bound = bind(host, self._skill)
        self._call = self._bound.__enter__()
        check = self._entry.get("preflight")
        if check is not None:
            refusal = check(self._kwargs)
            if refusal is not None:
                reply = self._reply(refusal, failed=True)
                reply["acted"] = False  # Refused before the tool ran.
                return reply, None, None
        shown = dict(host.confirmation_args_for_call(qualified, self._kwargs))
        shown.pop(NEW_FILES_ARG, None)  # GAIA's own finding, never the model's
        prompt_args_of = getattr(check, "prompt_args_of", None)
        if callable(prompt_args_of):
            # Asked as if tools were pre-approved: does this still need a person?
            host.console.preapproved = True
            try:
                shown.update(prompt_args_of(self._kwargs))
            finally:
                host.console.preapproved = False
        # After the card's own check, which finds the files a call would save.
        asks = host._tool_requires_confirmation(qualified, self._kwargs)
        one_time = any(
            shown.get(key) for key in (RISK_NOTE_ARG, NEEDS_PERSON_ARG, EXACT_TEXT_ARG)
        )
        # An unattended save or a chat grant can remove the question, not the change.
        self._changes = asks or one_time or bool(shown.get(NEW_FILES_ARG))
        if one_time:
            shown.pop(NEW_FILES_ARG, None)  # nothing but this card may answer
        asks = asks and not host.console.call_is_granted(qualified, shown)
        return None, shown, asks or one_time

    def run(self):
        if self._entry is None:
            refused, shown, _ = self._check()
            if refused is not None:
                return refused
            if any(shown.get(key) for key in (RISK_NOTE_ARG, EXACT_TEXT_ARG)):
                raise PermissionError(
                    "This skill's tool describes what it will do on the approval card. "
                    "Only the skills that ship with GAIA can do that here, so nothing ran."
                )
        self._host.browser_call_failed = False
        self._host.browser_call_refused = False
        evidence = None
        if (
            "starter" in self._params
            and self._params.get("surface") == AGENT_UI
            and self._params.get("report_saved_files") is True
            and isinstance(self._entry.get("preflight"), SavesFiles)
        ):
            evidence = self._host.track_saves(self._scratch.name)
        with watch_changes() as changed:
            result = self._call.wrap(self._entry["function"])(**self._kwargs)
        # Judge the result the caller will see. The tool has already run.
        result = json_value(result)
        failed = self._host.browser_call_failed or tool_result_failed(
            result, FAILED_STATUSES
        )
        reply = self._reply(result, failed=failed, changed=changed)
        if (
            evidence is not None
            and not failed
            and reply.get("acted") is not False
            and not reply.get("may_have_acted")
        ):
            # Never let tool arguments, a returned path or the chat's earlier
            # saves nominate a file. Check only this call's authorized writes.
            evidence.record("run_skill_tool", {}, {}, successful=True)
            confirmed = {path for path, sure in changed if sure}
            saved = [
                evidence.written_as[key]
                for key in evidence.written_files()
                if key not in evidence.uninspectable
                and evidence.written_as[key] in confirmed
            ]
            if saved:
                reply["saved_files"] = saved
        return reply

    def _write_outcome(self, parsed, changed, *, failed):
        """What a changing call did, when it wasn't plainly what it was asked for."""
        # An installed tool can return any fields and change things GAIA can't see.
        if "starter" not in self._params:
            return {"may_have_acted": True} if failed else {}
        # A preview can reuse another chat's server after approval. Only
        # starting the command counts, regardless of how the page load ends.
        if not changed and (self._name, self._tool) == (
            BROWSER_PANE_SKILL,
            DEV_SERVER_TOOL,
        ):
            return {"acted": False}
        parsed = parsed or {}
        if not failed:
            if parsed.get("acted") is False:
                return {"acted": False}
            unsure = changed and not any(sure for _, sure in changed)
            return {"may_have_acted": True} if unsure else {}
        # A reply may have left a draft without sending anything.
        draft = parsed.get("draft_created")
        if draft is True or draft == "unknown":
            return {"draft_created": draft}
        host = self._host
        in_browser = host.browser_call_failed and not host.browser_call_refused
        if parsed.get("sent") is False or not (changed or in_browser):
            return {"acted": False}
        return {"may_have_acted": True}

    def _reply(self, result, *, failed, changed=None):
        parsed = tool_result_dict(result)
        result = result if parsed is None else parsed
        reply = {
            "status": "error" if failed else "success",
            "skill_tool": self._skill.namespaced_tool_name(self._tool),
            "result": result,
            "uncertain": sorted(self._host._email_uncertain_sends),
            "made": self._host._skill_files_made,
        }
        if changed is not None and self._changes:
            reply.update(self._write_outcome(parsed, changed, failed=failed))
        if failed:
            fields = tool_result_error_fields(result)
            reply["error"] = str(
                fields.get("error") or fields.get("message") or "Skill tool failed"
            )
        return reply


class SkillService(SkillLibraryToolsMixin):
    def __init__(self):
        self.config = SimpleNamespace(surface="cli")
        self.skill_manager = SkillManager(include_claude_roots=False)
        self.path_validator = PathValidator(allowed_paths=[])
        self._tools = {}
        self._call = None
        self.register_skill_library_tools(registry=self._tools)

    def close(self):
        if self._call is not None:
            self._call.close()
            self._call = None

    def dispatch(self, method, params):
        if method == "prepare_skill_tool":
            self.close()
            if not params["online"]:
                raise PermissionError(
                    "Python skill tools are unavailable with internet access off"
                )
            # Bind before importing any package code, including decorators.
            with _agent_context(FLAGSHIP_AGENT_ID):
                self._call = _SkillCall(params)
                try:
                    return self._call.prepare()
                except BaseException:
                    self.close()
                    raise
        if method == "cancel_skill_tool":
            self.close()
            return {}
        if method == "run_skill_tool":
            if self._call is None:
                raise PermissionError(
                    "This skill call was not checked, so it did not run"
                )
            with _agent_context(FLAGSHIP_AGENT_ID):
                try:
                    return self._call.run()
                finally:
                    self.close()
        if method not in _OPERATIONS:
            raise ValueError("Unsupported skill package operation")
        args = params["args"]
        if not isinstance(args, dict) or set(args) - _OPERATIONS[method]:
            raise ValueError("Unexpected skill arguments")
        if not all(
            isinstance(value, str) and "\x00" not in value for value in args.values()
        ):
            raise ValueError("Expected text arguments")
        if "name" in args and args["name"] != args["name"].strip():
            raise ValueError("Skill names must not contain surrounding whitespace")
        if not params["online"] and (
            method in {"search_skill_hub", "check_skill_install", "install_skill"}
            or args.get("source", "").strip().startswith(("http://", "https://"))
        ):
            raise PermissionError("Internet access is off")
        # The native client supplies the surface per request. An older caller
        # that omits it must not inherit the previous chat's app wording.
        self.config.surface = params.get("surface", "cli")
        self.config.skill_catalog_offline = not params["online"]
        if method == "check_skill_install":
            # Asked before the approval card. Nothing is written, and the
            # install after a yes runs every check again.
            result, refusal = hub_install(self, **args, check_only=True)
            if refusal is not None:
                return {"refused": refusal}
            return {"version": result.version}
        if method == "remove_skill":
            from gaia.skills.errors import SkillError
            from gaia.skills.install import remove_skill

            # The native engine owns the loaded set and the tools it exposes.
            # This worker only removes the files and cannot offer list_skills.
            try:
                removed = remove_skill(args["name"], manager=self.skill_manager)
            except SkillError as exc:
                app_message = exc.app_message if in_app(self) else None
                return {
                    "status": "error",
                    "action": method,
                    "error_type": type(exc).__name__,
                    "error": app_message or str(exc),
                }
            return {
                "status": "success",
                "name": removed.name,
                "version": removed.version,
                "path": str(removed.path),
            }
        if method == "capture_skill":
            if not args.get("source", "").strip():
                raise ValueError("A skill source is required")
            # A sidecar can switch chat folders between calls. The child has
            # its own cwd and processes exactly one request at a time.
            os.chdir(params["cwd"])
        result = self._tools[method]["function"](**args)
        if result["status"] == "success" and method in {
            "install_skill",
            "capture_skill",
        }:
            result["next_step"] = (
                "Installed. Call load_skill to use its instructions now. "
                "Declared Python tools require trusted code and approval on each call."
            )
        return result


def serve(reader, writer):
    service = SkillService()
    try:
        serve_requests(reader, writer, service.dispatch)
    finally:
        service.close()


if __name__ == "__main__":
    run_service(serve)
