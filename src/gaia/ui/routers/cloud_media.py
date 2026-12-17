# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where images, reading aloud and transcription run: this PC or an added provider.

Each feature runs on this PC unless the user picks one of the cloud models GAIA
benchmarked (:data:`gaia.llm.cloud_media.PROVEN`) on a provider they added.
"""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from gaia.config import GaiaConfig, GaiaConfigError

router = APIRouter(tags=["cloud-media"])

Feature = Literal["image", "speech", "transcription"]


class CloudModelChoice(BaseModel):
    value: str
    provider: str
    provider_name: str
    model: str
    label: str
    price: str
    sizes: List[str]
    voices: List[str]
    default_voice: Optional[str] = None
    has_key: bool


class FeatureChoice(BaseModel):
    #: ``"<provider>:<model>"``, or None when the feature runs on this PC.
    value: Optional[str] = None
    voice: Optional[str] = None
    size: Optional[str] = None
    choices: List[CloudModelChoice]
    #: Why the saved choice can't be used right now, or None.
    problem: Optional[str] = None


class CloudMediaSettings(BaseModel):
    #: Local only or Offline is on: nothing may be moved to the cloud.
    blocked: bool
    image: FeatureChoice
    speech: FeatureChoice
    transcription: FeatureChoice


class CloudMediaUpdate(BaseModel):
    feature: Feature
    #: ``"<provider>:<model>"``, or empty for this PC.
    value: Optional[str] = None
    voice: Optional[str] = None
    size: Optional[str] = None


def _feature(feature: str, config: GaiaConfig) -> FeatureChoice:
    from gaia.llm import cloud_media
    from gaia.llm.local_only import CloudDisabledError

    value = getattr(config, cloud_media.CONFIG_KEYS[feature])
    problem = None
    if value:
        try:
            cloud_media.resolve(feature, value)
        except (cloud_media.CloudMediaError, CloudDisabledError) as e:
            problem = str(e)
    return FeatureChoice(
        value=value,
        voice=config.speech_cloud_voice if feature == cloud_media.SPEECH else None,
        size=config.image_cloud_size if feature == cloud_media.IMAGE else None,
        choices=[CloudModelChoice(**c) for c in cloud_media.choices(feature)],
        problem=problem,
    )


def _settings(config: GaiaConfig) -> CloudMediaSettings:
    from gaia.llm.local_only import cloud_blocked

    return CloudMediaSettings(
        blocked=cloud_blocked(),
        image=_feature("image", config),
        speech=_feature("speech", config),
        transcription=_feature("transcription", config),
    )


def _load_config() -> GaiaConfig:
    try:
        return GaiaConfig.load()
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/cloud-media/settings", response_model=CloudMediaSettings)
def get_cloud_media_settings() -> CloudMediaSettings:
    """Each feature's choice, with the cloud models that may be picked for it."""
    return _settings(_load_config())


def _values(body: CloudMediaUpdate, config: GaiaConfig) -> Dict[str, Optional[str]]:
    """The config keys *body* sets; raises CloudMediaError or CloudDisabledError."""
    from gaia.llm import cloud_media

    feature = body.feature
    key = cloud_media.CONFIG_KEYS[feature]
    value = config.get(key) if body.value is None else body.value.strip() or None
    choice = cloud_media.resolve(feature, value) if value else None
    values: Dict[str, Optional[str]] = {key: choice.value if choice else None}
    if feature == cloud_media.SPEECH:
        voice = body.voice if body.voice is not None else config.speech_cloud_voice
        if choice is None or not voice or voice not in choice.model.voices:
            if body.voice:
                raise cloud_media.CloudMediaError(
                    f"{body.voice!r} is not a voice of "
                    f"{choice.model.label if choice else 'a cloud model'}."
                )
            voice = None
        values["speech_cloud_voice"] = voice
    if feature == cloud_media.IMAGE:
        size = body.size if body.size is not None else config.image_cloud_size
        if choice is None or not size or size not in choice.model.sizes:
            if body.size:
                raise cloud_media.CloudMediaError(
                    f"{body.size} is not a size "
                    f"{choice.model.label if choice else 'a cloud model'} makes."
                )
            size = None
        values["image_cloud_size"] = size
    return values


@router.put("/api/cloud-media/settings", response_model=CloudMediaSettings)
def update_cloud_media_settings(body: CloudMediaUpdate) -> CloudMediaSettings:
    """Run *feature* on this PC (empty value) or on a cloud model GAIA offers."""
    from gaia.llm.cloud_media import CloudMediaError
    from gaia.llm.local_only import CloudDisabledError

    try:
        values = _values(body, _load_config())
    except CloudDisabledError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except (CloudMediaError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        return _settings(GaiaConfig.save_keys(values))
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
