# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Images, speech and transcription on a cloud provider the user added.

Each feature runs on this PC unless the user picks a cloud model for it in the
Agent UI's settings. A pick is saved in ``config.json`` as
``"<provider id>:<model id>"`` under the feature's key, and every request
re-reads it, so a change applies to the next image, reply or recording.

Only models GAIA benchmarked against its local ones, and found better, are
offered (``PROVEN``, keyed by the provider's host; see
docs/plans/cloud-modalities.mdx). The requests go straight to the provider:
Lemonade's cloud backend routes chat only. A failure is raised with what to do
about it; nothing falls back to the local model, or the other way round.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import requests

from gaia.logger import get_logger

log = get_logger(__name__)

IMAGE = "image"
SPEECH = "speech"
TRANSCRIPTION = "transcription"
FEATURES = (IMAGE, SPEECH, TRANSCRIPTION)

#: ``config.json`` key holding each feature's ``"<provider>:<model>"`` pick.
CONFIG_KEYS = {
    IMAGE: "image_cloud_model",
    SPEECH: "speech_cloud_model",
    TRANSCRIPTION: "transcription_cloud_model",
}

#: Where each feature's choice lives, for error messages.
SETTINGS_PLACE = {
    IMAGE: "Settings › Images",
    SPEECH: "Settings › Voice",
    TRANSCRIPTION: "Settings › Voice",
}

_FEATURE_NOUN = {
    IMAGE: "Image generation",
    SPEECH: "Reading aloud",
    TRANSCRIPTION: "Transcription",
}

_CHOICE_RE = re.compile(
    r"([a-z0-9][a-z0-9_]{0,31}):([A-Za-z0-9][A-Za-z0-9._/-]{0,127})"
)

#: Seconds one image or speech request may take before it is reported as stuck.
REQUEST_TIMEOUT = 300


@dataclass(frozen=True)
class ProvenModel:
    """A cloud model GAIA measured against its local one and offers."""

    id: str
    label: str
    price: str
    sizes: Tuple[str, ...] = ()
    voices: Tuple[str, ...] = ()
    default_voice: str = ""
    #: Sample rate of the model's raw 16-bit ``pcm`` speech.
    pcm_rate: int = 0


_KOKORO_VOICES = (
    "af_alloy", "af_aoede", "af_bella", "af_heart", "af_jadzia", "af_jessica",
    "af_kore", "af_nicole", "af_nova", "af_river", "af_sarah", "af_sky",
    "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam", "am_michael",
    "am_onyx", "am_puck", "am_santa", "bf_alice", "bf_emma", "bf_lily",
    "bm_daniel", "bm_fable", "bm_george", "bm_lewis", "ef_dora", "em_alex",
    "em_santa", "ff_siwis", "hf_alpha", "hf_beta", "hm_omega", "hm_psi",
    "if_sara", "im_nicola", "jf_alpha", "jf_gongitsune", "jf_nezumi",
    "jf_tebukuro", "jm_kumo", "pf_dora", "pm_alex", "pm_santa", "zf_xiaobei",
    "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi", "zm_yunjian", "zm_yunxi",
    "zm_yunxia", "zm_yunyang",
)  # fmt: skip

_XAI_VOICES = (
    "altair", "ara", "atlas", "carina", "castor", "celeste", "cosmo", "eve",
    "helios", "helix", "iris", "kepler", "leo", "lumen", "luna", "lux", "naksh",
    "orion", "perseus", "rex", "rigel", "sal", "sirius", "ursa", "zagan",
    "zenith",
)  # fmt: skip

#: Benchmarked models per provider host (2026-12-02, docs/plans/cloud-modalities.mdx §6).
PROVEN: Dict[str, Dict[str, Tuple[ProvenModel, ...]]] = {
    "api.venice.ai": {
        IMAGE: (
            ProvenModel(
                "z-image-turbo",
                "Z-Image Turbo",
                "$0.01 per image",
                sizes=("1024x1024", "1536x1024", "1024x1536", "512x512"),
            ),
        ),
        SPEECH: (
            ProvenModel(
                "tts-xai-v1",
                "xAI voice",
                "$0.019 per 1,000 characters",
                voices=_XAI_VOICES,
                default_voice="eve",
                pcm_rate=24000,
            ),
            ProvenModel(
                "tts-kokoro",
                "Kokoro",
                "$0.0035 per 1,000 characters",
                voices=_KOKORO_VOICES,
                default_voice="af_bella",
                pcm_rate=24000,
            ),
        ),
        TRANSCRIPTION: (
            ProvenModel(
                "openai/whisper-large-v3",
                "Whisper Large v3",
                "$0.36 per audio hour",
            ),
        ),
    },
}


class CloudMediaError(RuntimeError):
    """A cloud image, speech or transcription request can't be made or failed."""


def _check_feature(feature: str) -> str:
    if feature not in FEATURES:
        raise ValueError(f"Unknown feature {feature!r}; use one of {FEATURES}.")
    return feature


def parse_choice(value: str) -> Tuple[str, str]:
    """``(provider, model)`` from a saved ``"<provider>:<model>"``; raises ValueError."""
    match = _CHOICE_RE.fullmatch(str(value).strip())
    if not match:
        raise ValueError(
            f"A cloud model is saved as <provider>:<model>, such as "
            f"venice:z-image-turbo, got {value!r}."
        )
    return match.group(1), match.group(2)


def proven_models(base_url: str, feature: str) -> Tuple[ProvenModel, ...]:
    """The models GAIA offers for *feature* on the provider at *base_url*."""
    host = (urlsplit(base_url).hostname or "").lower()
    return PROVEN.get(host, {}).get(_check_feature(feature), ())


@dataclass(frozen=True)
class CloudChoice:
    """A usable pick: the added provider, its proven model and its key."""

    feature: str
    provider: str
    provider_name: str
    base_url: str
    model: ProvenModel
    auth_header_name: str
    auth_header_prefix: str

    @property
    def value(self) -> str:
        return f"{self.provider}:{self.model.id}"

    def headers(self) -> Dict[str, str]:
        """The provider's auth header; raises when its key is gone."""
        from gaia.llm import cloud_keys

        key = cloud_keys.recall_key(self.provider)
        if not key:
            raise CloudMediaError(
                f"{_FEATURE_NOUN[self.feature]} is set to {self.provider_name}, but "
                f"GAIA has no API key for {self.provider_name}. Add the key in "
                "Settings › Agent & model, or choose This PC in "
                f"{SETTINGS_PLACE[self.feature]}."
            )
        return {self.auth_header_name: f"{self.auth_header_prefix}{key}"}


def saved_value(feature: str) -> Optional[str]:
    """The feature's saved pick, or None for this PC. Reads config.json fresh."""
    from gaia.config import GaiaConfig

    return getattr(GaiaConfig.load(), CONFIG_KEYS[_check_feature(feature)])


def resolve(feature: str, value: Optional[str] = None) -> Optional[CloudChoice]:
    """The cloud pick for *feature*, or None when it runs on this PC.

    *value* defaults to the saved pick.

    Raises:
        CloudDisabledError: The network policy keeps GAIA off cloud models.
        CloudMediaError: The provider was removed, or the model isn't one GAIA
            offers for it.
    """
    from gaia.llm import cloud_providers
    from gaia.llm.local_only import assert_provider_permitted

    value = saved_value(feature) if value is None else value
    if not value:
        return None
    try:
        provider, model_id = parse_choice(value)
    except ValueError as e:
        raise CloudMediaError(f"{e} Choose again in {SETTINGS_PLACE[feature]}.") from e
    assert_provider_permitted(provider)
    entry = cloud_providers.find(provider)
    place = SETTINGS_PLACE[feature]
    if entry is None:
        raise CloudMediaError(
            f"{_FEATURE_NOUN[feature]} is set to run on '{provider}', which is no "
            "longer an added provider. Add it again in Settings › Agent & model, "
            f"or choose This PC in {place}."
        )
    model = next(
        (m for m in proven_models(entry["base_url"], feature) if m.id == model_id),
        None,
    )
    if model is None:
        raise CloudMediaError(
            f"GAIA hasn't tested {model_id} on {entry['name']} for "
            f"{_FEATURE_NOUN[feature].lower()}, so it doesn't use it. Choose another "
            f"model in {place}."
        )
    return CloudChoice(
        feature=feature,
        provider=provider,
        provider_name=entry["name"],
        base_url=entry["base_url"].rstrip("/"),
        model=model,
        auth_header_name=entry["auth_header_name"],
        auth_header_prefix=entry["auth_header_prefix"],
    )


def choices(feature: str) -> List[Dict[str, Any]]:
    """Every proven model on an added provider, for the settings screens.

    Empty under Local only or Offline, where no cloud model may be picked.
    """
    from gaia.llm import cloud_keys, cloud_providers
    from gaia.llm.local_only import cloud_blocked

    if cloud_blocked():
        return []
    out = []
    for entry in cloud_providers.list_providers():
        for model in proven_models(entry["base_url"], feature):
            out.append(
                {
                    "value": f"{entry['id']}:{model.id}",
                    "provider": entry["id"],
                    "provider_name": entry["name"],
                    "model": model.id,
                    "label": model.label,
                    "price": model.price,
                    "sizes": list(model.sizes),
                    "voices": list(model.voices),
                    "default_voice": model.default_voice or None,
                    "has_key": bool(cloud_keys.recall_key(entry["id"])),
                }
            )
    return out


def check_choice(feature: str, value: Optional[str]) -> Optional[str]:
    """*value* when it can be saved for *feature* now; raises CloudMediaError.

    Used when a setting is changed: the provider must be added, the model one
    GAIA offers for it, and the network policy must allow the cloud.
    """
    if not value:
        return None
    choice = resolve(feature, value)
    return choice.value if choice else None


def _detail(response: requests.Response) -> str:
    """The provider's own error text, without anything that could echo a header."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        message = error or body.get("message") or body.get("detail")
        if isinstance(message, str):
            return message[:300]
    return ""


def raise_for_status(
    choice: CloudChoice, response: requests.Response, what: str, error_cls=None
) -> None:
    """Raise *error_cls* (default CloudMediaError) naming the fix for a failed reply."""
    error_cls = error_cls or CloudMediaError
    code = response.status_code
    if code < 400:
        return
    name, place = choice.provider_name, SETTINGS_PLACE[choice.feature]
    if code in (401, 403):
        message = (
            f"{name} refused GAIA's API key ({code}) for {what}. Check the key in "
            "Settings › Agent & model."
        )
    elif code == 402:
        message = (
            f"{name} says the account is out of credit (402), so it made no "
            f"{what}. Add credit with {name}, or choose This PC in {place}."
        )
    elif code == 404:
        message = (
            f"{name} no longer offers {choice.model.id} (404). Choose another "
            f"model in {place}."
        )
    elif code == 429:
        message = (
            f"{name} is rate-limiting requests (429). Wait a minute and try again."
        )
    else:
        detail = _detail(response)
        message = f"{name} returned {code} for {what}" + (
            f": {detail}" if detail else "."
        )
    raise error_cls(message)


def post(
    choice: CloudChoice,
    path: str,
    what: str,
    timeout: float = REQUEST_TIMEOUT,
    error_cls=None,
    **kwargs: Any,
) -> requests.Response:
    """POST to the provider with its key, raising an actionable error on failure."""
    from gaia.llm.local_only import assert_provider_permitted

    error_cls = error_cls or CloudMediaError
    assert_provider_permitted(choice.provider)
    url = f"{choice.base_url}{path}"
    try:
        response = requests.post(
            url,
            headers=choice.headers(),
            timeout=timeout,
            allow_redirects=False,
            **kwargs,
        )
    except requests.Timeout as e:
        raise error_cls(
            f"{choice.provider_name} took longer than {timeout:.0f}s to answer the "
            f"{what} request. Try again, or choose This PC in "
            f"{SETTINGS_PLACE[choice.feature]}."
        ) from e
    except requests.ConnectionError as e:
        raise ConnectionError(
            f"Couldn't reach {choice.provider_name} at "
            f"{urlsplit(choice.base_url).hostname} for {what}. Check the internet "
            f"connection, or choose This PC in {SETTINGS_PLACE[choice.feature]}."
        ) from e
    raise_for_status(choice, response, what, error_cls)
    return response


def generate_image(choice: CloudChoice, prompt: str, size: str) -> bytes:
    """One PNG for *prompt* at *size* from the provider.

    Raises:
        CloudMediaError: The size isn't one the model takes, the provider
            refused, blurred the image, or sent no image.
    """
    import base64

    if size not in choice.model.sizes:
        raise CloudMediaError(
            f"{choice.model.label} on {choice.provider_name} makes "
            f"{', '.join(choice.model.sizes)} images, not {size}."
        )
    response = post(
        choice,
        "/images/generations",
        "image",
        json={
            "model": choice.model.id,
            "prompt": prompt,
            "n": 1,
            "size": size,
            "response_format": "b64_json",
            "output_format": "png",
        },
    )
    if response.headers.get("x-venice-is-blurred", "").lower() == "true":
        raise CloudMediaError(
            f"{choice.provider_name}'s safety filter blurred this image, so GAIA "
            "didn't save it. Rephrase the request, or choose This PC in "
            f"{SETTINGS_PLACE[IMAGE]}."
        )
    try:
        data = response.json()["data"][0]["b64_json"]
        return base64.b64decode(data, validate=True)
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise CloudMediaError(
            f"{choice.provider_name} answered the image request without an image "
            f"({type(e).__name__}). Try again."
        ) from e
