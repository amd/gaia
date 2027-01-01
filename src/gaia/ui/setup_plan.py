# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What first-run setup will do on this PC, and the choices that change it.

Answers the setup screen's questions — which Lemonade, which models, how much
to download, whether it fits — with the same functions ``gaia init`` decides
them with (:func:`resolve_init_chat_model`, :func:`with_chat_model`,
:func:`pending_download_sizes`), so the Agent UI, the TUI (``gaia init --plan
--json``) and ``gaia init`` itself can never disagree. Nothing here loads or
downloads a model; :func:`remove_model` is the one call that deletes one, and
only when asked.
"""

from __future__ import annotations

import copy
import os
from typing import Any, Dict, List, Optional

from gaia.installer import model_choice
from gaia.logger import get_logger

logger = get_logger(__name__)

PROFILE = "gaia"


class SetupPlanError(Exception):
    """The plan could not be worked out, with what to do next."""


class ServerNotRunning(SetupPlanError):
    """The answer needs the model server, which isn't running yet."""


class UnknownModel(SetupPlanError):
    """The model can't be used that way: unknown, not downloaded, not planned."""


class CantRunHere(SetupPlanError):
    """Nothing on this PC can run the model (no usable NPU or backend); its text is for the user."""


# Re-exported: the router and CLI answer a needed confirmation from here.
NeedsAcknowledgement = model_choice.NeedsAcknowledgement


def _lemonade() -> Dict[str, Any]:
    """The server ``gaia init`` will use: the user's, or GAIA's own.

    GAIA's own has no address until it runs. ``url`` is None then, never the
    default port: that may be another Lemonade, whose downloads aren't GAIA's.
    """
    from gaia.config import GaiaConfigError
    from gaia.llm import lemonade_choice as choice
    from gaia.llm.lemonade_client import running_embedded_lemonade_url

    try:
        info = choice.describe()
    except (choice.LemonadeChoiceError, GaiaConfigError) as e:
        raise SetupPlanError(str(e)) from e
    external = info["mode"] == choice.MODE_EXTERNAL
    lemonade = {
        "mode": info["mode"],
        "url": info["base_url"] if external else running_embedded_lemonade_url(),
    }
    lemonade["remote"] = not _is_local(lemonade)
    if not external:
        from gaia.config import GaiaConfig

        folder = GaiaConfig.load().lemonade_models_dir
        lemonade["models_folder"] = folder
        # Lemonade starts without it and only lists no models.
        lemonade["models_folder_missing"] = bool(folder) and not os.path.isdir(folder)
    return lemonade


def _client(url: Optional[str]):
    """A client for *url* when its server answers, else None."""
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    if url is None:
        return None
    client = LemonadeClient(base_url=url, verbose=False)
    try:
        client.health_check()
    except LemonadeClientError as e:
        logger.info("Setup plan: no Lemonade at %s yet (%s)", url, e)
        return None
    return client


def _read_once(client):
    """A copy of *client* that asks the server for each thing once.

    For one plan only: its helpers each read the same hardware and catalog, and a
    busy server takes seconds per answer. Nothing that changes the server may use it.
    """
    from gaia.llm.lemonade_client import LemonadeClientError

    def once(read):
        answers: Dict[Any, Any] = {}

        def ask(*args, timeout=None, **kwargs):
            key = (args, tuple(sorted(kwargs.items())))
            if key not in answers:
                limit = {} if timeout is None else {"timeout": timeout}
                try:
                    answers[key] = read(*args, **limit, **kwargs)
                except LemonadeClientError as e:
                    answers[key] = e
            if isinstance(answers[key], LemonadeClientError):
                raise answers[key]
            return answers[key]

        return ask

    reader = copy.copy(client)
    for name in ("health_check", "get_system_info", "list_models"):
        setattr(reader, name, once(getattr(client, name)))
    return reader


class _NoServer:
    """Stands in for a server that isn't running, so nothing else is asked."""

    def get_system_info(self, **_kwargs):
        from gaia.llm.lemonade_client import LemonadeClientError

        raise LemonadeClientError("the model server is not running yet")

    def check_model_available(self, _model_id: str) -> bool:
        return False


def _registry_size(model_id: str) -> Optional[float]:
    from gaia.llm.lemonade_client import find_model_requirement

    mr = find_model_requirement(model_id)
    return mr.size_gb if mr and mr.size_gb else None


_FREE_MEMORY_UNREAD = (
    "GAIA couldn't read this PC's free memory, so it can't tell whether this "
    "model would load now. Details are in the GAIA server log."
)


def _options(client, capacity, *, embedder_available: bool) -> List[Dict[str, Any]]:
    """Each default chat model, and whether it may be this PC's default.

    Even the smallest model gets a verdict. Picking it when nothing larger
    fits is not a promise that it leaves room for the user's other apps.
    """
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_LADDER,
        _model_ids_match,
        ladder_verdict,
    )

    catalog: Dict[str, float] = {}
    if client is not None:
        for entry in client.list_models(show_all=True).get("data", []):
            for model_id in DEFAULT_MODEL_LADDER:
                if _model_ids_match(entry.get("id"), model_id) and entry.get("size"):
                    catalog[model_id] = float(entry["size"])

    options = []
    for model_id in DEFAULT_MODEL_LADDER:
        size = _registry_size(model_id)
        fits: Optional[bool] = None
        reason = None
        if capacity is not None and size:
            fits, reason = ladder_verdict(
                client,
                model_id,
                capacity,
                judge_free_memory=client is not None,
                embedder_available=embedder_available,
            )
            if fits is None:
                # The screen shows numbers; the reading error goes to the log.
                logger.warning("Setup plan: %s: %s", model_id, reason)
                reason = _FREE_MEMORY_UNREAD
        options.append(
            {
                "id": model_id,
                "size_gb": model_choice.download_size_gb(
                    model_id, catalog.get(model_id)
                ),
                "fits": fits,
                "reason": reason,
            }
        )
    return options


def _left_for_apps_gb(capacity, entry: Optional[Dict[str, Any]]) -> Optional[float]:
    """Decimal GB of RAM other apps keep with *entry*'s model loaded: installed
    RAM less the model, or less the GPU's carve-out when that is larger, since
    apps never get the carve-out. None on a PC whose model has memory of its
    own (a discrete GPU), whose RAM is unknown, or when the model's need is."""
    from gaia.llm.model_fit import app_reserve_gb

    if capacity is None or not app_reserve_gb(capacity) or not entry:
        return None
    need = entry.get("need_gb")
    if need is None:
        return None
    ram = model_choice.to_decimal_gb(capacity.installed_ram_gb)
    held = max(need, model_choice.to_decimal_gb(capacity.carve_out_gb))
    return round(max(0.0, ram - held), 1)


def _is_local(lemonade: Dict[str, Any]) -> bool:
    """GAIA's own server, or the user's on this PC: its model drive is readable here."""
    from gaia.llm.lemonade_client import _is_local_url

    return lemonade["mode"] != "external" or bool(
        lemonade["url"] and _is_local_url(lemonade["url"])
    )


def _known_chat_models(
    capacity=None, listed=None, *, experimental: bool = False, keep=()
) -> List[str]:
    """GAIA's chat models, with its NPU ones on a PC whose NPU holds them.
    *listed*, *experimental* and *keep* are ``npu_chat_models_that_fit``'s.
    An experimental one follows the ladder."""
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_LADDER,
        EXPERIMENTAL_CHAT_MODELS,
        FLASH_OPTION_MODEL_NAME,
        OPTIONAL_CHAT_MODELS,
        npu_chat_models_that_fit,
    )

    npu = (
        npu_chat_models_that_fit(capacity, listed, experimental=experimental, keep=keep)
        if capacity is not None
        else []
    )
    return [
        *(m for m in DEFAULT_MODEL_LADDER if m not in EXPERIMENTAL_CHAT_MODELS),
        *(m for m in DEFAULT_MODEL_LADDER if m in EXPERIMENTAL_CHAT_MODELS),
        *npu,
        *OPTIONAL_CHAT_MODELS,
        FLASH_OPTION_MODEL_NAME,
    ]


def _profile_models(profile: str, client) -> List[str]:
    from gaia.installer.init_command import INIT_PROFILES

    config = INIT_PROFILES[profile]
    if config["models"]:
        return list(config["models"])
    if client is None:
        raise ServerNotRunning(
            f"The '{profile}' profile's models come from the model server, which "
            "is not running yet. Start setup first, then try again."
        )
    return client.get_required_models(config["agent"])


def _display_name(model_id: str) -> str:
    """The name the model picker and the sidebar show, so a model reads the same everywhere."""
    from gaia.ui.local_models import friendly_name

    return friendly_name(model_id)


def _model_source(entry: Optional[Dict[str, Any]]) -> Optional[str]:
    """Where a model downloads from, as Lemonade's catalog names it."""
    checkpoint = (entry or {}).get("checkpoint")
    if not isinstance(checkpoint, str) or "/" not in checkpoint:
        return None
    return f"huggingface.co/{checkpoint.split(':')[0]}"


#: The Vulkan llama.cpp build Lemonade picks on most PCs; other builds differ a lot.
_VULKAN_BACKEND_GB = 0.141


def _llamacpp_component(system_info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The llama.cpp build Lemonade will use here, as its /system-info reports it."""
    llamacpp = ((system_info or {}).get("recipes") or {}).get("llamacpp") or {}
    name = llamacpp.get("default_backend")
    backend = (llamacpp.get("backends") or {}).get(name) or {}
    release = backend.get("release_url")
    source = "github.com/ggml-org/llama.cpp"
    if isinstance(release, str) and "/releases/" in release:
        source = release.split("/releases/")[0].removeprefix("https://")
    state = backend.get("state")
    return {
        "id": "backend",
        "version": backend.get("version"),
        "size_gb": _VULKAN_BACKEND_GB if name == "vulkan" else None,
        "source": source,
        "installed": state == "installed" if state else None,
    }


def _native_agent_source() -> str:
    """Show the actual download host without exposing mirror credentials."""
    from urllib.parse import urlsplit

    from gaia.daemon.sidecars import gaiacpp_fetch
    from gaia.daemon.sidecars.errors import PlatformError

    base = os.environ.get(gaiacpp_fetch.ASSETS_URL_ENV, "").strip()
    if base:
        try:
            return urlsplit(base).hostname or "local files"
        except ValueError as exc:
            raise SetupPlanError("Check the URL in GAIA_GAIACPP_ASSETS_URL.") from exc
    try:
        tag = gaiacpp_fetch.release_tag()
    except PlatformError:
        return "local build"
    return f"github.com/amd/gaia/releases/tag/{tag}"


def _components(
    lemonade: Dict[str, Any],
    skip_models: bool,
    system_info: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Everything besides the models that setup fetches, so the screen can say
    what comes to this PC, how big it is and from where. ``size_gb`` is None
    when nothing here can know it before the download starts."""
    from gaia.daemon.sidecars import gaiacpp_fetch
    from gaia.llm.lemonade_embedded import (
        BUNDLED_ARCHIVE_DIR_ENV,
        GITHUB_RELEASE_BASE,
        EmbeddedLemonade,
    )
    from gaia.version import LEMONADE_VERSION

    components: List[Dict[str, Any]] = []
    if lemonade["mode"] != "external":
        bundled = bool(os.environ.get(BUNDLED_ARCHIVE_DIR_ENV))
        components.append(
            {
                "id": "server",
                "version": LEMONADE_VERSION,
                "size_gb": 0.007,
                # Read after "From " by a client that doesn't know ``bundled``.
                "source": (
                    "the GAIA installer"
                    if bundled
                    else GITHUB_RELEASE_BASE.removeprefix("https://")
                ),
                "bundled": bundled,
                "installed": EmbeddedLemonade().is_installed(),
            }
        )
    if not skip_models:
        components.append(_llamacpp_component(system_info))
    agent_version = gaiacpp_fetch.ready_version()
    components.append(
        {
            "id": "agent",
            "version": agent_version,
            "size_gb": None,
            "source": _native_agent_source(),
            "installed": agent_version is not None,
        }
    )
    return components


def _devices(system_info: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each processor Lemonade found: CPU, GPUs and NPU, with what it calls them."""
    found: List[Dict[str, Any]] = []
    for kind, entries in ((system_info or {}).get("devices") or {}).items():
        for device in entries if isinstance(entries, list) else [entries]:
            if not isinstance(device, dict) or not device.get("name"):
                continue
            found.append(
                {
                    "kind": kind,
                    "name": device["name"],
                    "family": device.get("family"),
                    "available": bool(device.get("available")),
                    "integrated": device.get("integrated"),
                    "cores": device.get("cores"),
                    "threads": device.get("threads"),
                }
            )
    return found


def _system_summary(system_info: Optional[Dict[str, Any]], client) -> Dict[str, Any]:
    """What setup found across the stack, for the user to check: GAIA, the
    model server, this PC. None where nothing here could find out."""
    from gaia.daemon.sidecars import gaiacpp_fetch
    from gaia.home import gaia_home
    from gaia.llm.lemonade_client import lemonade_server_version
    from gaia.version import build_info

    info = system_info or {}
    agent_version = gaiacpp_fetch.ready_version()
    return {
        # A release, a release candidate, or a build from a checkout, and which.
        "gaia_build": build_info(),
        "gaia_version": build_info()["version"],
        # Settings, chats, logs and GAIA's own Lemonade all live here.
        "gaia_home": str(gaia_home()),
        "agent_version": agent_version,
        "lemonade_version": lemonade_server_version(client) if client else None,
        "os": info.get("OS Version"),
        "processor": info.get("Processor"),
        "physical_memory": info.get("Physical Memory"),
        "devices": _devices(system_info),
    }


def _backends(system_info: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each backend Lemonade reports for this PC, and whether it is here yet."""
    backends = []
    for recipe, info in ((system_info or {}).get("recipes") or {}).items():
        default = info.get("default_backend")
        for name, backend in (info.get("backends") or {}).items():
            backends.append(
                {
                    "recipe": recipe,
                    "backend": name,
                    "state": backend.get("state"),
                    "version": backend.get("version"),
                    "default": name == default,
                }
            )
    return backends


def _npu_status(capacity) -> Optional[Dict[str, Any]]:
    """Whether this PC has an NPU, and what stops a model running on it yet.

    None when capacity couldn't be read: unchecked, not "no NPU"."""
    from gaia.llm.model_fit import npu_problems

    if capacity is None:
        return None
    present = bool(capacity.has_npu)
    problems = [p.as_dict() for p in npu_problems(capacity)]
    return {"present": present, "ready": present and not problems, "problems": problems}


def _catalog(
    client,
    profile: str,
    chat_id: str,
    planned: List[str],
    recommended: Optional[str],
    capacity,
    store_path: Optional[str],
    skipped: List[str],
    selected: List[str],
    system_info: Optional[Dict[str, Any]] = None,
    *,
    experimental: bool,
    embedder_available: bool = True,
    allow_backend_install: bool = True,
) -> List[Dict[str, Any]]:
    """Every model setup can pull or use: the plan, GAIA's chat models, each
    chat model already downloaded in this Lemonade (FLM included), and each
    image model Settings › Models › Image creation offers that is on this PC.

    *system_info* is Lemonade's ``/system-info``: a model whose backend can't
    run on this PC doesn't fit. None when it couldn't be read. A chat model on
    an engine GAIA hasn't tested is listed only when *experimental*, or when
    the user already chose it."""
    from gaia.installer.init_command import (
        INIT_PROFILES,
        bytes_already_on_disk,
        is_embedding_model_id,
        remaining_download_gb,
    )
    from gaia.llm.backend_support import model_experimental, recipe_untested
    from gaia.llm.custom_models import list_custom_models
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_LADDER,
        FLASH_OPTION_MODEL_NAME,
        hidden_engine_models,
        is_cloud_model_entry,
        lemonade_server_version,
        preinstalled_engine_recipe,
        runs_on_npu,
    )
    from gaia.sd.settings import DEFAULT_IMAGE_MODEL, image_model_choices

    same = model_choice.ids_match
    saved = [chat_id, *model_choice.saved_chat_models()]
    added = [e["id"] for e in list_custom_models()]
    lemonade_list = (
        client.list_models(show_all=True).get("data", []) if client is not None else []
    )

    def entry_for(model_id: str) -> Optional[Dict[str, Any]]:
        return next((e for e in lemonade_list if same(e.get("id"), model_id)), None)

    def listed(model_id: str, ids: List[str]) -> bool:
        return any(same(model_id, m) for m in ids)

    def chat_entry(entry: Dict[str, Any]) -> bool:
        model_id = entry.get("id") or ""
        # The Settings model list's rule: only proven NPU builds, or the user's own.
        if model_choice.withheld_npu_build(model_id, [*saved, *added]):
            return False
        offered = experimental or listed(model_id, saved)
        return model_choice.is_chat_catalog_entry(entry, experimental=offered)

    order: List[str] = []
    offered = [
        m
        for m in [*model_choice.VISION_ONLY_MODELS, *model_choice.OPTIONAL_MODELS]
        # One already downloaded stays listed, so Settings can still remove it.
        if not model_choice.withheld_reason(m) or (entry_for(m) or {}).get("downloaded")
    ]
    # Listed so Settings can remove them; setup never offers to download one.
    image_models = [
        c["id"]
        for c in image_model_choices(lemonade_list, system_info)
        if c["downloaded"]
    ]
    gaia_chat = _known_chat_models(
        capacity,
        [e.get("id") for e in lemonade_list if e.get("id")],
        experimental=experimental,
        keep=saved,
    )
    known = [*planned, *gaia_chat, *offered, *image_models]
    # GAIA's own models: a Lemonade-only model the user made the chat model is
    # planned, but stays in the Lemonade list where they found it.
    gaia_known = [
        *(m for m in planned if not same(m, chat_id)),
        *(INIT_PROFILES[profile]["models"] or []),
        *gaia_chat,
        *offered,
        *image_models,
    ]
    for model_id in known:
        if not listed(model_id, order):
            order.append(model_id)
    for e in lemonade_list:
        model_id = e.get("id")
        if (
            model_id
            and e.get("downloaded")
            and chat_entry(e)
            # Lemonade marks every cloud model downloaded; none is on this PC.
            and not is_cloud_model_entry(e)
            and not listed(model_id, order)
        ):
            order.append(model_id)

    pending = [
        m
        for m in order
        if client is not None and not (entry_for(m) or {}).get("downloaded")
    ]
    on_disk = bytes_already_on_disk(client, pending, store_path) if pending else {}
    base = INIT_PROFILES[profile]["models"] or []

    hidden = hidden_engine_models(
        system_info,
        lemonade_server_version(client) if client and allow_backend_install else None,
    )
    catalog = []
    for model_id in order:
        entry = entry_for(model_id)
        downloaded = bool(entry.get("downloaded")) if entry else False
        full = entry.get("size") if entry else None
        # The plan's fit checks run on the server's size for setup's own models;
        # any other model shows the one size Settings shows for it.
        if not isinstance(full, (int, float)) or not listed(
            model_id, [*base, *DEFAULT_MODEL_LADDER]
        ):
            full = model_choice.download_size_gb(model_id, full)
        partial_gb = 0.0 if downloaded else round((on_disk.get(model_id) or 0) / 1e9, 2)
        remaining: Optional[float] = (
            0.0 if downloaded else remaining_download_gb(full, on_disk.get(model_id))
        )
        is_planned = listed(model_id, planned)
        is_image = listed(model_id, image_models)
        roles = (
            [model_choice.ROLE_IMAGE_CREATION]
            if is_image
            else model_choice.roles_for(model_id, chat_id)
        )
        # The fit check needs the engine's memory cost even before installation.
        recipe = (
            (entry or {}).get("recipe")
            or hidden.get(model_id)
            or ("flm" if runs_on_npu(model_id) else None)
        )
        fit = model_choice.backend_fit(
            model_choice.memory_fit(
                model_id, full, capacity, recipe, embedder_available=embedder_available
            ),
            recipe,
            system_info,
        )
        catalog.append(
            {
                "id": model_id,
                "name": _display_name(model_id),
                "roles": roles,
                "purpose": model_choice.purpose(roles),
                "if_skipped": (
                    model_choice.if_skipped(model_id, roles)
                    if is_planned or set(roles) - {model_choice.ROLE_CHAT}
                    else None
                ),
                "recipe": recipe,
                "size_gb": remaining,
                # Shown only: Settings' decimal GB, not the server's GiB figure.
                "full_size_gb": model_choice.download_size_gb(model_id, full),
                # Nothing left to fetch is not an interrupted download to resume.
                "partial": partial_gb > 0 and bool(remaining),
                "partial_gb": partial_gb,
                "downloaded": downloaded if client is not None else None,
                "in_lemonade": entry is not None,
                "recommended": bool(
                    (recommended and same(model_id, recommended))
                    or listed(model_id, base)
                ),
                "planned": is_planned,
                # GAIA's own model, not one only this Lemonade has.
                "gaia_model": listed(model_id, gaia_known),
                "selected": listed(model_id, selected),
                "skipped": model_choice.is_skipped(model_id, skipped),
                "chat_choice": not is_embedding_model_id(model_id)
                and not model_choice.optional_role(model_id)
                and not model_choice.is_vision_only(model_id)
                and (entry is None or chat_entry(entry)),
                "support": None if is_image else model_choice.support_label(model_id),
                # Its engine isn't one GAIA has tested; separate from ``support``.
                "backend_untested": entry is not None and recipe_untested(entry),
                # Tagged Experimental with a crash warning; never setup's own pick.
                "experimental": model_experimental(model_id),
                "reads_images": model_choice.reads_images(model_id),
                # An image model already on the server, offered beside SDXL-Turbo.
                "image_choice": is_image
                and downloaded
                and not same(model_id, DEFAULT_IMAGE_MODEL),
                # Lemonade's label: never auto-picked; choosable with untested backends on.
                "vision_label": "vision"
                in {str(label).lower() for label in (entry or {}).get("labels") or []},
                "feature_tier": model_choice.feature_tier(model_id),
                "source": _model_source(entry),
                # Only what runs here, never config-only Flash; the user's own stays.
                "setup_offer": same(model_id, chat_id)
                or (
                    fit["fits"] is not False
                    and not same(model_id, FLASH_OPTION_MODEL_NAME)
                    and (
                        client is None
                        or entry is not None
                        or not preinstalled_engine_recipe(model_id)
                        or model_id in hidden
                    )
                ),
                **fit,
            }
        )
    return catalog


def build_plan(
    profile: str = PROFILE,
    skip_chat_model: Optional[bool] = None,
    extra_models: Optional[List[str]] = None,
    *,
    skip_embedding_model: Optional[bool] = None,
) -> Dict[str, Any]:
    """The Lemonade, models and downloads ``gaia init --profile <profile>`` will use.

    Until the server setup will use answers, the hardware cannot be read, so the
    chat model is the one setup starts from and ``decided_after_server`` says
    the final pick comes once the server answers. ``catalog`` is every model
    the user can pick from; ``models`` is what setup will download, without
    the ones in ``skipped_models``. *extra_models* are downloaded beside the
    profile's, as ``gaia init --download-model`` does. *skip_chat_model* None
    skips the chat model's download while chat runs on a cloud model.
    """
    from gaia.config import GaiaConfigError
    from gaia.installer.init_command import (
        INIT_PROFILES,
        is_embedding_model_id,
        resolve_init_chat_model,
        with_chat_model,
    )
    from gaia.llm.backend_support import experimental_backends_on
    from gaia.llm.lemonade_client import (
        DEFAULT_EMBEDDING_MODEL,
        LemonadeClientError,
        recommend_default_chat_model,
        recommend_npu_chat_model,
    )
    from gaia.llm.model_fit import DISK_RESERVE_GB, ModelFitError, with_app_headroom

    if profile not in INIT_PROFILES:
        raise SetupPlanError(
            f"Unknown profile '{profile}'. Valid profiles: {', '.join(INIT_PROFILES)}"
        )
    lemonade = _lemonade()
    client = _client(lemonade["url"])
    if client is not None:
        client = _read_once(client)
    lemonade["reachable"] = client is not None
    try:
        if skip_chat_model is None:
            skip_chat_model = client is not None and _chat_on_cloud(lemonade["url"])
        # With no server this still answers: the user's model, else the floor.
        choice = resolve_init_chat_model(
            client or _NoServer(),
            reset_corrupt=False,
            enforce_fit=False,
            profile=profile,
        )
        # A Gemma kept from before an update is the user's model, not today's pick.
        chat = {
            "id": choice.model_id,
            "user_set": choice.user_set or bool(choice.kept_over),
        }
        planned = with_chat_model(
            profile, _profile_models(profile, client), lambda: choice
        )
        if skip_chat_model:
            planned = [m for m in planned if is_embedding_model_id(m)]
        for model_id in extra_models or []:
            if not any(model_choice.ids_match(model_id, m) for m in planned):
                planned.append(model_id)
        skipped = model_choice.skipped_models()
        if skip_embedding_model is not None:
            # Preview the unsaved checkbox without changing the user's config.
            skipped = [
                m
                for m in skipped
                if not model_choice.ids_match(m, DEFAULT_EMBEDDING_MODEL)
            ]
            if skip_embedding_model:
                skipped.append(DEFAULT_EMBEDDING_MODEL)
        selected, _ = model_choice.split_skipped(planned, skipped)
        embedder_available = model_choice.embedder_available(client, selected)
        system_info = None
        if client is None:
            recommended, capacity = None, None
        else:
            recommend = (
                recommend_npu_chat_model
                if profile == "npu"
                else recommend_default_chat_model
            )
            recommended, _, capacity = recommend(client)
            try:
                system_info = client.get_system_info(timeout=15)
            except LemonadeClientError as e:
                logger.warning("Setup plan: /system-info failed: %s", e)
        disk = model_choice.model_store(system_info, local=_is_local(lemonade))
        experimental = experimental_backends_on()
        catalog = _catalog(
            client,
            profile,
            chat["id"],
            planned,
            recommended,
            capacity,
            disk["path"] if disk["source"] == "lemonade" else None,
            skipped,
            selected,
            system_info,
            experimental=experimental,
            embedder_available=embedder_available,
            allow_backend_install=lemonade["mode"] != "external",
        )
    except (GaiaConfigError, ModelFitError) as e:
        raise SetupPlanError(str(e)) from e
    except LemonadeClientError as e:
        raise SetupPlanError(
            f"The Lemonade Server at {lemonade['url']} answered but could not "
            f"list its models: {e}"
        ) from e

    by_id = {e["id"]: e for e in catalog}
    models = [
        {**by_id[m], "role": "embedding" if is_embedding_model_id(m) else "chat"}
        for m in selected
    ]
    chat_entry = by_id.get(chat["id"]) or {}
    chat["size_gb"] = chat_entry.get("size_gb", _registry_size(chat["id"]))
    chat["downloaded"] = chat_entry.get("downloaded") if client else None
    sizes = [m["size_gb"] for m in models]
    shortfall = model_choice.disk_shortfall(
        [(m["id"], m["size_gb"]) for m in models], disk
    )
    # The setup summary reports the budget for defaults. A user can still
    # accept a tight model that fits the whole pool in the catalog.
    budget = (
        model_choice.to_decimal_gb(with_app_headroom(capacity).memory_gb)
        if capacity
        else None
    )
    return {
        "profile": profile,
        "lemonade": lemonade,
        "chat_model": chat,
        "recommended_model": recommended,
        "decided_after_server": client is None and not chat["user_set"],
        "left_for_apps_gb": _left_for_apps_gb(
            capacity, by_id.get(recommended) if recommended else None
        ),
        "memory_gb": round(budget) if budget is not None else None,
        "memory_source": capacity.memory_source if capacity else None,
        # The GPU that memory is; None for system RAM or an unnamed GPU.
        "gpu_name": capacity.gpu_name if capacity else None,
        "capacity_gb": round(budget, 1) if budget is not None else None,
        # What the low-disk warning keeps free, so a client applies the same rule.
        "disk": {**disk, "reserve_gb": DISK_RESERVE_GB},
        "download_gb": (
            round(sum(s for s in sizes if s), 1)
            if all(s is not None for s in sizes)
            else None
        ),
        "disk_warning": shortfall["message"] if shortfall else None,
        "skipped_models": skipped,
        "experimental_backends": experimental,
        "options": _options(client, capacity, embedder_available=embedder_available),
        "models": models,
        "catalog": catalog,
        "components": _components(lemonade, skip_models=False, system_info=system_info),
        "backends": _backends(system_info),
        "npu": _npu_status(capacity),
        "system": _system_summary(system_info, client),
        "vision_model": _saved_vision_model(),
        "image_model": _saved_image_model(),
    }


def run_disk_warning(
    profile: str = PROFILE,
    skip_chat_model: bool = False,
    extra_models: Optional[List[str]] = None,
    check_disk: bool = True,
    check_chat_model: bool = False,
) -> Optional[Dict[str, Any]]:
    """The low-disk warning for the selected downloads, or None when they fit.

    *check_chat_model* raises :class:`CantRunHere` when nothing on this PC can
    run the chat model setup would set up, such as an NPU model saved by
    ``gaia init --profile npu`` where FastFlowLM can't run.
    """
    if not (check_disk or check_chat_model):
        return None
    plan = build_plan(profile, skip_chat_model, extra_models)
    if check_chat_model and not skip_chat_model:
        _refuse_unrunnable(plan)
    if not check_disk:
        return None
    return model_choice.disk_shortfall(
        [(m["id"], m["size_gb"]) for m in plan["models"]], plan["disk"]
    )


def _refuse_unrunnable(plan: Dict[str, Any]) -> None:
    """Raise :class:`CantRunHere` when *plan*'s chat model can't run on this PC."""
    chat_id = plan["chat_model"]["id"]
    entry = next((e for e in plan["catalog"] if e["id"] == chat_id), None)
    reason = model_choice.cant_run_reason(entry) if entry is not None else None
    if reason is None:
        return
    raise CantRunHere(
        f"Setup's chat model, {_display_name(chat_id)}, can't run on this PC: "
        f"{reason}. Choose another chat model under Customize, "
        "then start setup again."
    )


def _refuse_withheld(model_id: str) -> None:
    """Raise :class:`CantRunHere` for a model GAIA doesn't offer on this PC."""
    reason = model_choice.withheld_reason(model_id)
    if reason:
        raise CantRunHere(f"Setup can't download {_display_name(model_id)}. {reason}")


def check_extra_models(model_ids: List[str]) -> List[str]:
    """*model_ids* as the catalog names them; raises for one nobody has."""
    if not model_ids:
        return []
    for model_id in model_ids:
        _refuse_withheld(model_id)
    catalog = build_plan()["catalog"]
    out = []
    for model_id in model_ids:
        entry = next(
            (e for e in catalog if model_choice.ids_match(e["id"], model_id)), None
        )
        if entry is None:
            raise UnknownModel(
                f"{model_id} is not a model GAIA knows or one in this Lemonade "
                "Server, so setup can't download it."
            )
        out.append(entry["id"])
    return out


def extra_model_fit_warnings(model_ids: List[str]) -> List[str]:
    """One line for each of *model_ids* the plan says may not fit this PC."""
    if not model_ids:
        return []
    catalog = build_plan()["catalog"]
    out = []
    for model_id in model_ids:
        entry = next(
            (e for e in catalog if model_choice.ids_match(e["id"], model_id)), None
        )
        if entry is not None and entry.get("fits") is False:
            reason = entry.get("fit_reason")
            out.append(
                f"{_display_name(entry['id'])} may not fit this PC"
                + (f" ({reason})" if reason else "")
                + ". Setup downloads it anyway, since you asked for it by name."
            )
    return out


def _require_client(action: str):
    """A client for the server setup uses; raises when it isn't running yet."""
    client = _client(_lemonade()["url"])
    if client is None:
        raise ServerNotRunning(
            f"The model server is not running yet, so GAIA can't {action}. "
            "Start setup first; this works once the server is up."
        )
    return client


def chat_model_warning(model_id: str) -> Optional[Dict[str, Any]]:
    """The ``no_fit`` warning for *model_id*, or None when nothing needs confirming.

    Raises :class:`SetupPlanError` when it can't be the chat model at all.
    """
    try:
        choose_chat_model(model_id, acknowledge_no_fit=False, save=False)
    except NeedsAcknowledgement as e:
        return dict(e.detail)
    return None


def choose_chat_model(
    model_id: str, acknowledge_no_fit: bool = False, save: bool = True
) -> None:
    """Make *model_id* the chat model setup uses, saved as ``default_model``.

    Any of GAIA's chat models, or any chat model this Lemonade has downloaded
    (FLM included). The hardware's own recommendation clears ``default_model``
    instead, which keeps setup's own behaviour for it — but only while the
    memory free now picks it too, since that is the pick `gaia init` makes.
    One that may not fit this PC raises :class:`NeedsAcknowledgement` until
    *acknowledge_no_fit*.
    Choosing a model also takes it off ``skipped_models``. ``save=False``
    only checks.
    """
    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.llm.backend_support import experimental_backends_on, npu_build_untested
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_LADDER,
        NPU_OPTIONAL_CHAT_MODELS,
        LemonadeClientError,
        below_gemma,
        recommend_default_chat_model,
        runs_on_npu,
    )

    client = _require_client("check this PC's memory for that model")
    try:
        recommended, _, _ = recommend_default_chat_model(
            client, judge_free_memory=False
        )
    except LemonadeClientError as e:
        raise SetupPlanError(
            f"Could not read this PC's memory from Lemonade: {e}"
        ) from e
    plan = build_plan()
    entry = next(
        (e for e in plan["catalog"] if model_choice.ids_match(e["id"], model_id)),
        None,
    )
    if (
        entry is None
        and npu_build_untested(model_id)
        and not experimental_backends_on()
        and not any(
            model_choice.ids_match(model_id, m)
            for m in model_choice.saved_chat_models()
        )
    ):
        raise UnknownModel(
            f"GAIA hasn't tested {_display_name(model_id)}, so it is offered only "
            "with Experimental backends on (Settings → Advanced → Model server). "
            "Choose another chat model, or turn that on first."
        )
    if entry is None and any(
        model_choice.ids_match(model_id, m) for m in NPU_OPTIONAL_CHAT_MODELS
    ):
        raise CantRunHere(
            f"{_display_name(model_id)} can't be the chat model on this PC: it needs "
            "a Ryzen AI NPU with the memory to hold it and a Lemonade Server that "
            "lists it. Choose another chat model."
        )
    if entry is None and model_choice.withheld_npu_build(model_id, ()):
        raise UnknownModel(
            f"{_display_name(model_id)} is an NPU build GAIA hasn't tested, so it "
            "can't be the chat model. Choose another chat model in Settings → "
            "Models → Model provider."
        )
    if entry is None and runs_on_npu(model_id):
        # The plan lists NPU models only on a PC whose NPU can run them.
        raise CantRunHere(
            f"{_display_name(model_id)} runs only on a Ryzen AI NPU, and this PC "
            "has none GAIA can use. Choose another chat model."
        )
    if entry is None or not entry["chat_choice"]:
        raise UnknownModel(
            f"{model_id} is not a chat model GAIA knows or one this Lemonade "
            "Server has downloaded. Download it first (Settings → Models → Model provider in the "
            "Agent UI), then pick it."
        )
    model_id = entry["id"]
    fits, reason = entry["fits"], entry["fit_reason"]
    cant_run = model_choice.cant_run_reason(entry)
    if cant_run is not None:
        # Not a memory estimate to accept: nothing on this PC can run it.
        raise CantRunHere(
            f"{_display_name(model_id)} can't run on this PC: {cant_run}. "
            "Choose another chat model."
        )
    runs = fits
    if model_id in DEFAULT_MODEL_LADDER:
        # The ladder also judges room for other apps and the memory free now.
        option = next(o for o in plan["options"] if o["id"] == model_id)
        fits, reason = option["fits"], option["reason"]
    if fits is False and not acknowledge_no_fit:
        message = (
            f"{model_id} would leave your other apps little memory: {reason}."
            if runs and entry.get("tight")
            else f"{model_id} may not run on this PC: {reason}."
        )
        raise NeedsAcknowledgement(
            {
                "code": "no_fit",
                "message": message,
                "model_id": model_id,
                "need_gb": entry["need_gb"],
                "capacity_gb": (
                    plan["capacity_gb"] if entry.get("tight") else entry["capacity_gb"]
                ),
                "acknowledge": "acknowledge_no_fit",
            }
        )
    if not save:
        return
    try:
        # gaia init re-picks by free memory; clear only when it would pick this.
        # A pick below Gemma is always saved: with no default_model every agent
        # falls back to Gemma, which a PC that small does not download.
        hand_back = (
            model_id == recommended
            and not below_gemma(model_id)
            and recommend_default_chat_model(client)[0] == model_id
        )
    except LemonadeClientError as e:
        raise SetupPlanError(
            f"Could not read this PC's free memory from Lemonade: {e}"
        ) from e
    try:
        GaiaConfig.save_key("default_model", None if hand_back else model_id)
        if entry["skipped"]:
            model_choice.set_skipped(model_id, False)
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e


def _saved_image_model() -> Optional[str]:
    """The image-creation model Settings saved; None is SDXL-Turbo, GAIA's own."""
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        return GaiaConfig.load().image_model
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e


def _saved_vision_model() -> Optional[str]:
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        return GaiaConfig.load().vision_model
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e


def _untested_vision_allowed(model_id: str) -> bool:
    """An untested vision-labelled model is accepted only with untested backends on,
    or when it is already the saved choice."""
    from gaia.llm.backend_support import experimental_backends_on

    saved = _saved_vision_model()
    return experimental_backends_on() or bool(
        saved and model_choice.ids_match(saved, model_id)
    )


def choose_vision_model(model_id: Optional[str]) -> None:
    """Save the model that reads images; None goes back to GAIA's choice."""
    from gaia.config import GaiaConfig, GaiaConfigError

    if model_id is not None:
        entry = next(
            (
                e
                for e in build_plan()["catalog"]
                if model_choice.ids_match(e["id"], model_id)
            ),
            None,
        )
        if entry is None or not (
            entry["reads_images"]
            or model_choice.ROLE_VISION in entry["roles"]
            or (entry.get("vision_label") and _untested_vision_allowed(entry["id"]))
        ):
            raise UnknownModel(f"{model_id} can't read images.")
        model_id = entry["id"]
    try:
        GaiaConfig.save_key("vision_model", model_id)
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e


def _chat_on_cloud(base_url: Optional[str] = None) -> bool:
    """Whether chat runs on a cloud model, so no local chat model is needed."""
    from gaia.llm.lemonade_client import is_cloud_model_with_catalog, resolve_chat_model

    model = resolve_chat_model()
    return model.startswith("claude-") or is_cloud_model_with_catalog(model, base_url)


def _job_model(job: str) -> Optional[str]:
    """The model *job* would load now, or None when no local model is involved."""
    from gaia.llm.lemonade_client import (
        resolve_chat_model,
        resolve_default_vision_model,
    )

    if job == model_choice.ROLE_CHAT:
        return None if _chat_on_cloud() else resolve_chat_model()
    if job == model_choice.ROLE_VISION:
        return resolve_default_vision_model()
    if job == model_choice.ROLE_EMBEDDING:
        from gaia.agents.registry import machine_embedding_model

        return machine_embedding_model()
    return next(
        (m for m, role in model_choice.OPTIONAL_MODELS.items() if role == job), None
    )


def _is_downloaded(model_id: str) -> bool:
    """Whether the Lemonade setup uses lists *model_id* as downloaded."""
    from gaia.llm.lemonade_client import LemonadeClientError

    client = _client(_lemonade()["url"])
    if client is None:
        return False
    try:
        listed = client.list_models(show_all=True).get("data", [])
    except LemonadeClientError as e:
        raise SetupPlanError(f"Lemonade could not list its models: {e}") from e
    return any(
        e.get("downloaded") and model_choice.ids_match(e.get("id"), model_id)
        for e in listed
    )


def model_disk_state(model_id: str) -> Dict[str, Any]:
    """Whether *model_id* is on this PC, GB of it already here, and its drive.

    ``downloaded`` is None when nothing could say: the server setup uses isn't
    running yet, or couldn't list its models. ``disk`` is the drive the plan
    measures (:func:`model_choice.model_store`).
    """
    from gaia.config import GaiaConfigError
    from gaia.installer.init_command import bytes_already_on_disk
    from gaia.llm.lemonade_client import LemonadeClientError

    lemonade = _lemonade()
    client = _client(lemonade["url"])
    system_info = None
    downloaded: Optional[bool] = None
    listed_size = None
    on_disk_gb = 0.0
    if client is not None:
        try:
            system_info = client.get_system_info(timeout=15)
        except LemonadeClientError as e:
            logger.warning("Model disk check: /system-info failed: %s", e)
    try:
        disk = model_choice.model_store(system_info, local=_is_local(lemonade))
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e
    if client is not None:
        try:
            entries = [
                e
                for e in client.list_models(show_all=True).get("data", [])
                if model_choice.ids_match(e.get("id"), model_id)
            ]
            downloaded = any(e.get("downloaded") for e in entries)
            listed_size = next((e["size"] for e in entries if e.get("size")), None)
            if not downloaded and disk["source"] == "lemonade":
                found = bytes_already_on_disk(client, [model_id], disk["path"])
                on_disk_gb = (found.get(model_id) or 0) / 1e9
        except LemonadeClientError as e:
            logger.warning("Model disk check: could not list models: %s", e)
    return {
        "downloaded": downloaded,
        "on_disk_gb": on_disk_gb,
        "size_gb": model_choice.download_size_gb(model_id, listed_size),
        "disk": disk,
    }


def provider_download_warning(model_id: str, force: bool) -> Optional[Dict[str, Any]]:
    """Check a provider's pull, including models outside the setup catalog."""
    from gaia.installer.init_command import remaining_download_gb

    state = model_disk_state(model_id)
    if state["downloaded"] and not force:
        return None
    # A repair can replace the entire file. A resume needs only the missing bytes.
    present = 0 if force else state["on_disk_gb"] * 1e9
    remaining = remaining_download_gb(state["size_gb"], present)
    return model_choice.disk_shortfall([(model_id, remaining)], state["disk"])


def model_need(job: str) -> Dict[str, Any]:
    """Whether *job* needs a model that isn't here, and which: the prompt's facts.

    With no server reachable nothing can be said, so nothing is asked and the
    job reports the server's own error.
    """
    from gaia.config import GaiaConfigError
    from gaia.llm.lemonade_client import LemonadeClientError
    from gaia.llm.model_fit import DISK_RESERVE_GB

    try:
        model_id = _job_model(job)
    except (GaiaConfigError, LemonadeClientError) as e:
        raise SetupPlanError(str(e)) from e
    if job == model_choice.ROLE_VISION and model_id is None:
        # Chat runs on an NPU model that reads no images: say so, offer nothing.
        return {
            "job": job,
            "needed": False,
            "model": None,
            "disk_free_gb": None,
            "off": "npu",
        }
    nothing_needed = {
        "job": job,
        "needed": False,
        "model": None,
        "disk_free_gb": None,
    }
    # Every send asks this, so the full plan waits until a model is missing.
    if model_id is None or _is_downloaded(model_id):
        return nothing_needed
    plan = build_plan()
    if not plan["lemonade"]["reachable"]:
        return nothing_needed
    entry = next(
        (e for e in plan["catalog"] if model_choice.ids_match(e["id"], model_id)),
        None,
    )
    if entry is None or entry["downloaded"]:
        return nothing_needed
    return {
        "job": job,
        "needed": True,
        "model": {
            "id": entry["id"],
            "name": entry["name"],
            "size_gb": entry["size_gb"],
            "source": entry["source"],
        },
        "disk_free_gb": (plan.get("disk") or {}).get("free_gb"),
        "disk_reserve_gb": DISK_RESERVE_GB,
    }


def set_model_skipped(
    model_id: str,
    skipped: bool,
    profile: str = PROFILE,
    skip_chat_model: Optional[bool] = None,
) -> None:
    """Skip one of *profile*'s models, or take it back; saved in ``skipped_models``."""
    from gaia.config import GaiaConfigError

    if not skipped:
        _refuse_withheld(model_id)
    if skipped:
        plan = build_plan(profile, skip_chat_model)
        # A vision model already on disk is skippable too: setup would test it.
        skippable = [
            e["id"]
            for e in plan["catalog"]
            if e["planned"]
            or (model_choice.ROLE_VISION in e["roles"] and e["downloaded"])
        ]
        if not any(model_choice.ids_match(model_id, m) for m in skippable):
            raise UnknownModel(
                f"{model_id} is not one of the models setup downloads "
                f"({', '.join(skippable)}), so there is nothing to skip."
            )
    try:
        model_choice.set_skipped(model_id, skipped)
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e


def remove_model(model_id: str) -> float:
    """Delete *model_id* from Lemonade at the user's request; returns GB freed.

    It joins ``skipped_models`` so the next setup does not pull it back.
    """
    from gaia.config import GaiaConfigError
    from gaia.llm.lemonade_client import LemonadeClientError, listed_download_gb

    client = _require_client(f"remove {model_id}")
    try:
        entry = next(
            (
                e
                for e in client.list_models(show_all=True).get("data", [])
                if model_choice.ids_match(e.get("id"), model_id)
            ),
            None,
        )
        if entry is None or not entry.get("downloaded"):
            raise UnknownModel(
                f"{model_id} is not downloaded, so there is nothing to remove."
            )
        client.delete_model(entry["id"])
    except LemonadeClientError as e:
        raise SetupPlanError(f"Lemonade could not remove {model_id}: {e}") from e
    try:
        model_choice.set_skipped(model_id, True)
    except GaiaConfigError as e:
        raise SetupPlanError(
            f"{model_id} was removed, but GAIA could not record it as skipped, so "
            f"the next setup downloads it again: {e}"
        ) from e
    size = listed_download_gb(model_id, entry.get("size"))
    return round(float(size), 1) if isinstance(size, (int, float)) else 0.0


def _download_entry(model_id: str):
    _refuse_withheld(model_id)
    plan = build_plan()
    entry = next(
        (e for e in plan["catalog"] if model_choice.ids_match(e["id"], model_id)),
        None,
    )
    if entry is None:
        raise UnknownModel(
            f"{model_id} is not a model GAIA knows or one in this Lemonade "
            "Server. Add it in Settings → Models → Model provider first."
        )
    return plan, entry


def download_disk_warning(model_id: str) -> Optional[Dict[str, Any]]:
    """The low-disk warning for downloading *model_id* now, or None."""
    plan, entry = _download_entry(model_id)
    return model_choice.disk_shortfall([(entry["id"], entry["size_gb"])], plan["disk"])


def prepare_download(model_id: str, acknowledge_low_disk: bool = False):
    """``(client, model id)`` for downloading one model now, taken off
    ``skipped_models``. Raises :class:`NeedsAcknowledgement` when it would leave
    the model drive too full and nobody confirmed."""
    from gaia.config import GaiaConfigError

    _, entry = _download_entry(model_id)
    if not acknowledge_low_disk:
        shortfall = download_disk_warning(entry["id"])
        if shortfall:
            raise NeedsAcknowledgement(shortfall)
    client = _require_client(f"download {entry['id']}")
    try:
        model_choice.set_skipped(entry["id"], False)
    except GaiaConfigError as e:
        raise SetupPlanError(str(e)) from e
    return client, entry["id"]
