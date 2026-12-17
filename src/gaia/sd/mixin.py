"""
SDToolsMixin - Lemonade image generation tools for GAIA agents.

Supports the four legacy Stable Diffusion models and downloaded TheNoise
image models through the same Lemonade Server endpoint.

Example:
    from gaia.agents.base import Agent
    from gaia.sd import SDToolsMixin

    class MyImageAgent(Agent, SDToolsMixin):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.init_sd()  # Initialize and auto-register tools

        def _get_system_prompt(self) -> str:
            return '''You are an image generation assistant.
            Use generate_image to create images from text descriptions.'''

    # Usage
    agent = MyImageAgent()
    agent.run("Create an image of a sunset over mountains")
"""

import base64
import binascii
import hashlib
import io
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.agents.base.file_snapshots import SnapshotError, before_change
from gaia.agents.tools import path_access
from gaia.llm.lemonade_client import (
    LemonadeClient,
    LemonadeClientError,
    check_image_variation_request,
)
from gaia.llm.lemonade_launcher import describe_client_hint, describe_start_hint
from gaia.logger import get_logger
from gaia.sd.settings import image_defaults

logger = get_logger(__name__)


def decode_image_response(
    response: Any,
) -> Tuple[bytes, Optional[str]]:
    """Pull the PNG bytes out of an ``/images/generations`` reply.

    Returns ``(bytes, None)``, or ``(b"", reason)`` naming what came back
    instead of an image.
    """
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return b"", f"the server reply had no image data ({str(response)[:200]})"
    image_b64 = data[0].get("b64_json")
    if not image_b64:
        return b"", f"the server reply had an empty image ({str(data[0])[:200]})"
    try:
        return base64.b64decode(image_b64), None
    except (binascii.Error, ValueError) as e:
        return b"", f"the image data is not valid base64 ({e})"


def image_problem(image_bytes: bytes) -> Optional[str]:
    """Return why ``image_bytes`` is not a real picture, or None if it is.

    A single-colour frame is rejected too: SDXL decoding in fp16 can
    overflow to an all-black image while the server still reports 200.
    """
    from PIL import Image

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.load()
            extrema = img.convert("RGB").getextrema()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        return f"the data is not a readable image ({e})"
    if all(low == high for low, high in extrema):
        return "the image is a single flat colour, so generation failed on the server"
    return None


class SDToolsMixin:
    """
    Mixin providing Lemonade image generation tools.

    Tools provided:
    - generate_image: Generate an image from a text prompt
    - list_sd_models: List downloaded image models
    - get_generation_history: Get recent generations from this session
    - create_image_variation: Vary an existing PNG (opt-in,
      ``init_sd(enable_variation_tools=True)``)
    - edit_image / upscale_image: Edit a PNG or JPEG, or upscale a PNG
      (opt-in, ``init_sd(enable_edit_tools=True)``)

    Attributes:
        sd_client: LemonadeClient instance for API calls
        sd_output_dir: Directory to save generated images
        sd_default_model: Default SD model (SD-Turbo, SDXL-Turbo, SD-1.5, or SDXL-Base-1.0)
        sd_generations: List of generations from this session

    Note:
        Constants SD_MODELS and SD_SIZES are duplicated from LemonadeClient for convenience.
        Primary source of truth is LemonadeClient, but having them here allows direct access
        via SDToolsMixin.SD_MODELS for better API ergonomics.

        ``get_sd_system_prompt`` is opt-in. ChatAgent drops it so the ~5K-char
        "expert image generation assistant" persona does not front-load every
        turn; that guidance lives in the ``image-gen`` skill instead. A
        standalone agent composing this mixin gets no SD prompt unless its own
        ``_get_system_prompt`` returns one.
    """

    # Supported configurations (duplicated from LemonadeClient for API convenience)
    SD_MODELS = LemonadeClient.SD_MODELS
    SD_SIZES = LemonadeClient.SD_SIZES

    # Instance state (initialized by init_sd)
    sd_client: LemonadeClient
    sd_output_dir: Path
    sd_default_model: str
    sd_default_size: Optional[str]
    sd_default_steps: Optional[int]
    sd_default_cfg: Optional[float]
    sd_generations: List[Dict[str, Any]]

    def init_sd(
        self,
        output_dir: Optional[str] = None,
        default_model: str = "SDXL-Turbo",
        default_size: Optional[str] = None,
        default_steps: Optional[int] = None,
        default_cfg: Optional[float] = None,
        enable_3d_tools: bool = False,
        enable_variation_tools: bool = False,
        enable_edit_tools: bool = False,
        follow_user_settings: bool = False,
    ) -> None:
        """
        Initialize SD tools and register them with the agent.

        This method both initializes SD state AND registers the tools automatically.
        No need to call register_sd_tools() separately.

        Args:
            output_dir: Directory to save generated images
                (default: ``<GAIA config dir>/cache/sd/images``)
            default_model: Default SD model (SDXL-Turbo, the default; SD-Turbo for
                faster/lower quality; SDXL-Base-1.0 for photorealistic)
            default_size: Default image size (None = auto: 512px for SD-1.5/Turbo, 1024px for SDXL)
            default_steps: Default inference steps (None = auto: 4 for Turbo, 20 for Base)
            default_cfg: Default CFG scale (None = auto: 1.0 for Turbo, 7.5 for Base)
            enable_3d_tools: Register the opt-in image-to-3D tool.
            enable_variation_tools: Register the opt-in
                ``create_image_variation`` tool.
            enable_edit_tools: Register the opt-in ``edit_image`` and
                ``upscale_image`` tools.
            follow_user_settings: Take the model, size and steps from the
                user's ``image_model`` / ``image_size`` / ``image_steps`` in
                ``~/.gaia/config.json``, read at every generation, ahead of
                the defaults above. A request that names a model uses only
                that model's own defaults.

        Example:
            # Fast generation with defaults (SDXL-Turbo)
            self.init_sd()

            # Photorealistic with auto-settings
            self.init_sd(default_model="SDXL-Base-1.0")

            # Faster, lower quality
            self.init_sd(default_model="SD-Turbo")

            # Custom settings
            self.init_sd(default_model="SDXL-Base-1.0", default_steps=30)
        """
        # Create LemonadeClient for API calls - resolves base URL from LEMONADE_BASE_URL env var
        self.sd_client = LemonadeClient(verbose=False)

        if output_dir:
            self.sd_output_dir = Path(output_dir)
        else:
            # Read at call time; a cwd-relative default scattered images per launch dir.
            from gaia.config import generated_images_dir

            self.sd_output_dir = generated_images_dir()
        self.sd_output_dir.mkdir(parents=True, exist_ok=True)

        self.sd_default_model = default_model
        self.sd_default_size = default_size
        self.sd_default_steps = default_steps
        self.sd_default_cfg = default_cfg
        self.sd_generations = []  # Instance-level list for session history
        self.sd_enable_3d_tools = enable_3d_tools
        self.sd_enable_variation_tools = enable_variation_tools
        self.sd_enable_edit_tools = enable_edit_tools
        self.sd_follow_user_settings = follow_user_settings

        logger.debug(
            f"SD tools initialized: endpoint={self.sd_client.base_url}/images/generations, output={self.sd_output_dir}"
        )

        # Register SD tools automatically during init
        from gaia.agents.base.tools import tool

        @tool(
            atomic=True,
            # Opt out of the global per-tool timeout: first use may download a
            # multi-GB SD model (the SD client allows up to 600s for that),
            # well past the default agent tool cap.
            timeout=900,
        )
        def generate_image(
            prompt: str,
            model: Optional[str] = None,
            size: Optional[str] = None,
            steps: Optional[int] = None,
            cfg_scale: Optional[float] = None,
            seed: Optional[int] = None,
            output_path: Optional[str] = None,
        ) -> Dict[str, Any]:
            """Generate an image with a downloaded Lemonade image model.

            Only for pictures. Never for a slide, deck, presentation, document
            or chart: those are files (.pptx / .html), and SD cannot render
            readable text.

            Args:
                prompt: Text description of the image.
                model: Exact image model ID from list_sd_models(), including
                    TheNoise models. Omit to use the user's chosen image model.
                size: Optional WIDTHxHEIGHT; otherwise model defaults apply.
                steps: Optional steps; otherwise model defaults apply.
                cfg_scale: Optional guidance; otherwise model defaults apply.
                seed: Optional seed for reproducibility.
                output_path: Optional folder or .png file path inside the
                    allowed folders where a copy should be saved. Omit to
                    keep the image only in GAIA's image folder.

            Returns:
                {"status": "success", "image_path": str, ...} or
                {"status": "error", "error": str}. Includes "saved_to" when
                output_path is provided.
            """
            refusal = self._slide_image_refusal()
            if refusal is not None:
                return refusal
            return self._generate_image(
                prompt,
                model,
                size,
                steps,
                cfg_scale,
                seed,
                output_path=output_path,
            )

        if self.sd_enable_edit_tools:

            @tool(atomic=True, timeout=900)
            def edit_image(
                image_path: str,
                prompt: str,
                model: Optional[str] = None,
                size: Optional[str] = None,
                n: int = 1,
            ) -> Dict[str, Any]:
                """Edit a local PNG or JPEG with a text prompt using Lemonade."""
                return self._edit_image(image_path, prompt, model, size, n)

            @tool(atomic=True, timeout=900)
            def upscale_image(
                image_path: str, model: Optional[str] = None
            ) -> Dict[str, Any]:
                """Upscale a local PNG with Lemonade's image-upscale endpoint."""
                return self._upscale_image(image_path, model)

        @tool(atomic=True)
        def list_sd_models() -> Dict[str, Any]:
            """List downloaded image models (SD.cpp and TheNoise) from Lemonade."""
            try:
                models = self.sd_client.list_sd_models()
            except LemonadeClientError as e:
                return {"status": "error", "error": str(e)}
            listed = []
            for model in models:
                name = model.get("id")
                if not name:
                    continue
                entry = {
                    "name": name,
                    "recipe": model.get("recipe"),
                    "image_defaults": image_defaults(model) or {},
                }
                if name in self.SD_MODELS:
                    defaults = LemonadeClient.SD_MODEL_DEFAULTS[name]
                    entry.update(
                        recommended_size=defaults["size"],
                        recommended_steps=defaults["steps"],
                        speed=self._estimate_generation_time(name, defaults["size"]),
                    )
                listed.append(entry)
            saved = self._saved_image_settings()
            default = saved["model"] if saved else self.sd_default_model
            cloud = self._cloud_image_choice(None)
            if isinstance(cloud, dict):
                return cloud
            if cloud is not None:
                default = cloud.model.id
                listed.insert(
                    0,
                    {
                        "name": default,
                        "provider": cloud.provider_name,
                        "sizes": list(cloud.model.sizes),
                    },
                )
            return {"status": "success", "models": listed, "default_model": default}

        @tool(
            atomic=True,
        )
        def get_generation_history(limit: int = 10) -> Dict[str, Any]:
            """Get recent generations from this session."""
            recent = self.sd_generations[-limit:] if self.sd_generations else []
            return {
                "total_generations": len(self.sd_generations),
                "showing": len(recent),
                "generations": recent,
            }

        if self.sd_enable_3d_tools:

            @tool(atomic=True, timeout=1800)
            def generate_3d_model(
                image_path: str,
                model: str = "TRELLIS-3D",
                resolution: int = 512,
                seed: int = 42,
                bg_removal: str = "threshold",
            ) -> Dict[str, Any]:
                """Generate a GLB 3D model from a local image.

                The image must be inside the host's allowed folders and the TRELLIS
                model must already be downloaded in Lemonade. The output is saved
                beside generated images and is never silently downloaded.
                """
                refusal = path_access.read_access_error(self, image_path)
                if refusal:
                    return refusal
                source = Path(image_path).expanduser()
                try:
                    resolved = source.resolve(strict=True)
                except OSError as exc:
                    return {"status": "error", "error": f"Cannot read image: {exc}"}
                if not resolved.is_file():
                    return {
                        "status": "error",
                        "error": f"Image is not a file: {resolved}",
                    }

                try:
                    encoded = base64.b64encode(resolved.read_bytes()).decode("ascii")
                    mesh = self.sd_client.generate_3d_model(
                        encoded,
                        model=model,
                        resolution=resolution,
                        seed=seed,
                        bg_removal=bg_removal,
                    )
                    safe_model = (
                        re.sub(r"\s+", "_", re.sub(r"[^\w\s-]", "", model).strip())
                        or "trellis"
                    )
                    digest = hashlib.sha256(mesh).hexdigest()[:8]
                    output = self.sd_output_dir / (
                        f"model3d_{safe_model}_{datetime.now():%Y%m%d_%H%M%S}_{digest}.glb"
                    )
                    output = output.resolve()
                    if self.sd_output_dir.resolve() not in output.parents:
                        return {"status": "error", "error": "Unsafe 3D output path."}
                    staging: Optional[Path] = None
                    try:
                        with tempfile.NamedTemporaryFile(
                            dir=self.sd_output_dir, suffix=".part", delete=False
                        ) as temp:
                            staging = Path(temp.name)
                            temp.write(mesh)
                        before_change(output, "generate_3d_model")
                        staging.replace(output)
                    finally:
                        if staging is not None:
                            staging.unlink(missing_ok=True)
                except (LemonadeClientError, OSError, SnapshotError) as exc:
                    return {"status": "error", "error": f"3D generation failed: {exc}"}

                result = {
                    "status": "success",
                    "model_path": str(output),
                    "model": model,
                    "format": "glb",
                    "bytes": len(mesh),
                }
                model_id = getattr(self, "model_id", None)
                if isinstance(model_id, str) and model_id:
                    try:
                        self.sd_client._ensure_model_loaded(model_id)
                    except LemonadeClientError as exc:
                        result["warning"] = (
                            f"Mesh saved, but reloading chat model '{model_id}' failed: {exc}"
                        )
                return result

        if self.sd_enable_variation_tools:

            @tool(atomic=True, timeout=1800)
            def create_image_variation(
                image_path: str,
                model: Optional[str] = None,
                size: Optional[str] = None,
                n: int = 1,
            ) -> Dict[str, Any]:
                """Create variations of an existing PNG image, without a prompt.

                Use when the user asks for variations, alternatives, or other
                versions of an image they already have.

                Args:
                    image_path: Path to a local PNG inside the allowed folders.
                    model: Image model; omit for Flux-2-Klein-4B.
                    size: Output size as WIDTHxHEIGHT, e.g. 512x512.
                    n: Number of variations, 1-10.

                Returns:
                    {"status": "success", "image_paths": [str, ...], ...} or
                    {"status": "error", "error": str}.
                """
                return self._create_image_variation(image_path, model, size, n)

        # Tools are automatically registered by the @tool decorator above.

    def _image_source_or_error(
        self, image_path: str
    ) -> tuple[Optional[Path], Optional[Dict[str, Any]]]:
        """Check read scope and resolve one local source image."""
        path = Path(image_path).expanduser()
        denied = path_access.read_access_error(self, path)
        if denied:
            return None, denied
        invalid = path_access.image_file_error(path, image_path)
        if invalid:
            return None, invalid
        try:
            return path.resolve(strict=True), None
        except OSError as exc:
            return None, {"status": "error", "error": f"Cannot read image: {exc}"}

    def _image_model_missing(self, model: str, action: str) -> Optional[Dict[str, Any]]:
        """Refuse a model that is not downloaded, so a call never starts a download."""
        if action == "edit" and model in self.SD_MODELS:
            return None
        try:
            downloaded = {m.get("id") for m in self.sd_client.list_sd_models()}
        except LemonadeClientError as exc:
            return {"status": "error", "error": str(exc)}
        if model in downloaded:
            return None
        return {
            "status": "error",
            "error": f"The {action} model '{model}' is not downloaded in Lemonade. "
            f"Download it ({describe_client_hint('pull', model).instruction}) "
            "or call list_sd_models() to pick a downloaded model.",
        }

    def _save_image_reply(
        self, response: Any, *, prefix: str, source: Path, model: str
    ) -> tuple[Optional[List[str]], Optional[str]]:
        """Validate every returned image before saving any of them."""
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, list) or not data:
            return None, "Lemonade returned no image data."
        images: List[bytes] = []
        for index, item in enumerate(data, start=1):
            image_bytes, problem = decode_image_response({"data": [item]})
            if problem is None:
                problem = image_problem(image_bytes)
            if problem is not None:
                return None, f"Lemonade returned an unusable image {index}: {problem}"
            images.append(image_bytes)
        try:
            paths = [
                str(
                    self._save_image(
                        f"{prefix}_{index}_{source.stem}", image_bytes, model
                    )
                )
                for index, image_bytes in enumerate(images, start=1)
            ]
        except (OSError, SnapshotError) as exc:
            return None, f"Could not save image output: {exc}"
        return paths, None

    def _edit_image(
        self,
        image_path: str,
        prompt: str,
        model: Optional[str] = None,
        size: Optional[str] = None,
        n: int = 1,
    ) -> Dict[str, Any]:
        """Edit an approved source image and save the returned PNGs."""
        source, error = self._image_source_or_error(image_path)
        if error:
            return error
        selected_model = model or LemonadeClient.IMAGE_EDIT_DEFAULT_MODEL
        missing = self._image_model_missing(selected_model, "edit")
        if missing:
            return missing
        legacy_sd = selected_model in self.SD_MODELS
        try:
            self.sd_client.load_model(
                selected_model, auto_download=legacy_sd, prompt=False, timeout=600
            )
            response = self.sd_client.edit_image(
                source,
                prompt,
                model=selected_model,
                size=size,
                n=n,
                timeout=900,
            )
        except LemonadeClientError as exc:
            return {"status": "error", "error": str(exc)}
        paths, error = self._save_image_reply(
            response, prefix="edited", source=source, model=selected_model
        )
        if error:
            return {"status": "error", "error": error}
        result = {
            "status": "success",
            "image_path": paths[0],
            "image_paths": paths,
            "source_image": str(source),
            "prompt": prompt,
            "model": selected_model,
            "count": len(paths),
            "display_message": "Saved " + ", ".join(paths),
        }
        self.sd_generations.append({**result, "created_at": datetime.now().isoformat()})
        return result

    def _upscale_image(
        self, image_path: str, model: Optional[str] = None
    ) -> Dict[str, Any]:
        """Upscale an approved PNG source image and save the returned PNGs."""
        source, error = self._image_source_or_error(image_path)
        if error:
            return error
        selected_model = model or LemonadeClient.IMAGE_UPSCALE_DEFAULT_MODEL
        missing = self._image_model_missing(selected_model, "upscale")
        if missing:
            return missing
        try:
            response = self.sd_client.upscale_image(
                source, model=selected_model, timeout=900
            )
        except LemonadeClientError as exc:
            return {"status": "error", "error": str(exc)}
        paths, error = self._save_image_reply(
            response, prefix="upscaled", source=source, model=selected_model
        )
        if error:
            return {"status": "error", "error": error}
        result = {
            "status": "success",
            "image_path": paths[0],
            "image_paths": paths,
            "source_image": str(source),
            "model": selected_model,
            "count": len(paths),
            "display_message": "Saved " + ", ".join(paths),
        }
        self.sd_generations.append({**result, "created_at": datetime.now().isoformat()})
        return result

    def _create_image_variation(
        self,
        image_path: str,
        model: Optional[str] = None,
        size: Optional[str] = None,
        n: int = 1,
    ) -> Dict[str, Any]:
        """Vary *image_path* through Lemonade and save each result as a PNG."""
        refusal = path_access.read_access_error(self, image_path)
        if refusal:
            return refusal
        try:
            source = Path(image_path).expanduser().resolve(strict=True)
        except OSError as exc:
            return {"status": "error", "error": f"Cannot read image: {exc}"}
        if not source.is_file():
            return {"status": "error", "error": f"Image is not a file: {source}"}

        model = model or LemonadeClient.IMAGE_VARIATION_DEFAULT_MODEL
        # Validate before loading, and download only legacy SD on demand, as
        # _generate_image does: a bad call must not start a multi-GB download.
        legacy_sd = model in self.SD_MODELS
        try:
            check_image_variation_request(source, n, size)
            if not legacy_sd and not any(
                m.get("id") == model for m in self.sd_client.list_sd_models()
            ):
                return {
                    "status": "error",
                    "error": f"Invalid model '{model}' or model not downloaded. "
                    "Call list_sd_models() to choose one.",
                }
        except LemonadeClientError as exc:
            return {"status": "error", "error": str(exc)}
        try:
            self.sd_client.load_model(
                model, auto_download=legacy_sd, prompt=False, timeout=600
            )
            response = self.sd_client.create_image_variation(
                source, model=model, size=size, n=n
            )
        except LemonadeClientError as exc:
            logger.error("Image variation failed for %s: %s", model, exc)
            return {
                "status": "error",
                "error": self._describe_client_error(exc, model=model),
            }

        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, list) or not data:
            return {
                "status": "error",
                "error": f"{model} returned no variations ({str(response)[:200]})",
            }
        images: List[bytes] = []
        for index, item in enumerate(data, start=1):
            image_bytes, problem = decode_image_response({"data": [item]})
            if problem is None:
                problem = image_problem(image_bytes)
            if problem is not None:
                return {
                    "status": "error",
                    "error": f"{model} variation {index} is not usable: {problem}",
                }
            images.append(image_bytes)

        stem = re.sub(r"[^\w-]", "", source.stem)[:40] or "image"
        safe_model = re.sub(r"[^\w-]", "", model) or "model"
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        paths: List[str] = []
        try:
            for index, image_bytes in enumerate(images, start=1):
                digest = hashlib.sha256(image_bytes).hexdigest()[:8]
                target = (
                    self.sd_output_dir
                    / f"variation_{stem}_{safe_model}_{timestamp}_{digest}_{index}.png"
                ).resolve()
                if self.sd_output_dir.resolve() not in target.parents:
                    return {"status": "error", "error": "Unsafe variation output path."}
                before_change(target, "create_image_variation")
                target.write_bytes(image_bytes)
                paths.append(str(target))
        except (OSError, SnapshotError) as exc:
            return {
                "status": "error",
                "error": f"Could not save variations: {exc}",
                "image_paths": paths,
            }

        result = {
            "status": "success",
            "image_paths": paths,
            "source_image": str(source),
            "model": model,
            "count": len(paths),
            "display_message": "Saved " + ", ".join(paths),
        }
        self.sd_generations.append({**result, "created_at": datetime.now().isoformat()})
        return result

    #: A request about a slide, deck or chart: its image is the built file, drawn.
    _SLIDE_REQUEST = re.compile(
        r"\b(?:slides?|decks?|presentations?|powerpoint|pptx|keynote|charts?)\b", re.I
    )

    def _slide_image_refusal(self) -> Optional[Dict[str, Any]]:
        """Turn the first image call for a slide toward the slide-decks skill.

        Stable Diffusion cannot draw a slide's text or numbers. A second call in
        the same turn goes through: the model has judged it a real picture.
        """
        # The user's own words: _current_query also holds recalled memory text.
        request = str(
            getattr(self, "_original_user_input", None)
            or getattr(self, "_current_query", "")
            or ""
        )
        if not self._SLIDE_REQUEST.search(request):
            return None
        if getattr(self, "_slide_image_redirected", None) == request:
            return None
        self.__dict__["_slide_image_redirected"] = request
        if self._slide_skill_installed():
            instead = (
                "Load the slide-decks skill, build the slide, then save it with "
                "slide-decks/export_slide_image (PNG, or JPEG if asked)."
            )
        else:
            instead = "Build it as a file (a .pptx or .html) instead."
        return {
            "status": "error",
            "error": (
                "This request is about a slide, deck or chart, and image generation "
                f"cannot draw its words or numbers. {instead} If the user really "
                "wants an artwork, call generate_image again."
            ),
        }

    def _slide_skill_installed(self) -> bool:
        """True when this agent can load the slide-decks skill."""
        manager = getattr(self, "skill_manager", None)
        if manager is None:
            return False
        return any(s.name == "slide-decks" for s in manager.list_skills())

    def _image_output_destination(
        self, output_path: Optional[str]
    ) -> Tuple[Optional[Path], bool, Optional[Dict[str, Any]]]:
        """Resolve and validate *output_path* against the host write policy.

        Returns ``(destination, is_folder, refusal)``. Validation runs before
        image generation so a disallowed path fails immediately.
        """
        if output_path is None or output_path == "":
            return None, False, None
        if (
            not isinstance(output_path, str)
            or not output_path.strip()
            or "\x00" in output_path
        ):
            return (
                None,
                False,
                {
                    "status": "error",
                    "error": "output_path must be a folder or a file ending in .png.",
                },
            )

        from gaia.agents.tools.dictation_tools import strip_folder_separators
        from gaia.agents.tools.workspace_paths import _workspace_target

        names_folder = output_path.rstrip().endswith(("/", "\\"))
        target_arg = (
            strip_folder_separators(output_path) if names_folder else output_path
        )
        destination = _workspace_target(self, target_arg)
        is_folder = names_folder or destination.is_dir() or not destination.suffix
        if not is_folder and destination.suffix.lower() != ".png":
            return (
                None,
                False,
                {
                    "status": "error",
                    "error": (
                        "output_path must be a folder or a file ending in .png; "
                        f"got '{destination.name}'."
                    ),
                },
            )
        check_path = destination / "image.png" if is_folder else destination
        denied = path_access.write_access_error(self, check_path)
        if denied is not None:
            return None, False, denied
        return destination, is_folder, None

    def _generate_image(
        self,
        prompt: str,
        model: Optional[str] = None,
        size: Optional[str] = None,
        steps: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        seed: Optional[int] = None,
        output_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Internal method to generate an image via Lemonade Server SD endpoint.

        Args:
            prompt: Text description of the image
            model: SD model (defaults to sd_default_model)
            size: Image size (defaults to sd_default_size)
            steps: Inference steps (defaults to sd_default_steps)
            cfg_scale: CFG scale (defaults to sd_default_cfg, 0.0 for Turbo models)
            seed: Random seed for reproducibility

        Returns:
            Dict with image_path, prompt, model, size, seed, and generation_time_s
        """
        import time

        cloud = self._cloud_image_choice(model)
        if isinstance(cloud, dict):
            return cloud
        if cloud is not None:
            return self._generate_cloud_image(cloud, prompt, size)

        # Apply instance defaults first
        saved = self._saved_image_settings()
        # Naming the saved model, as list_sd_models suggests, keeps its saved size and steps.
        if saved and (not model or model == saved["model"]):
            model = saved["model"]
            size = size or saved["size"]
            steps = steps if steps is not None else saved["steps"]
        model = model or self.sd_default_model
        size = size or self.sd_default_size
        steps = steps if steps is not None else self.sd_default_steps
        cfg_scale = cfg_scale if cfg_scale is not None else self.sd_default_cfg

        # Require downloaded models for newer backends, while preserving
        # the legacy SD on-demand download behavior.
        user_target, target_is_folder, target_refusal = self._image_output_destination(
            output_path
        )
        if target_refusal is not None:
            return target_refusal

        legacy_sd = model in self.SD_MODELS
        if not legacy_sd:
            try:
                models = self.sd_client.list_sd_models()
                if not any(m.get("id") == model for m in models):
                    if saved and model == saved["model"]:
                        return {
                            "status": "error",
                            "error": f"{model}, the image model chosen in GAIA's "
                            "image settings, is not downloaded on this Lemonade. "
                            "Choose another model in those settings, or download "
                            f"{model} in Settings › Model provider.",
                        }
                    return {
                        "status": "error",
                        "error": f"Invalid model '{model}' or model not downloaded. "
                        "Call list_sd_models() to choose one.",
                    }
            except LemonadeClientError as e:
                return {"status": "error", "error": str(e)}
        if legacy_sd:
            model_defaults = LemonadeClient.SD_MODEL_DEFAULTS[model]
            size = size or model_defaults["size"]
            steps = steps if steps is not None else model_defaults["steps"]
            cfg_scale = (
                cfg_scale if cfg_scale is not None else model_defaults["cfg_scale"]
            )
            if size not in self.SD_SIZES:
                return {
                    "status": "error",
                    "error": f"Invalid size '{size}'. Choose from: {self.SD_SIZES}",
                }
        elif size is not None and not re.fullmatch(r"[1-9]\d{1,4}x[1-9]\d{1,4}", size):
            return {
                "status": "error",
                "error": f"Invalid size '{size}'. Expected WIDTHxHEIGHT.",
            }

        steps_label = f"{steps} steps" if steps is not None else "default steps"

        # Use console for user-facing messages if available
        console = getattr(self, "console", None)

        # Show generation info to user
        if console and hasattr(console, "print_info"):
            # Truncate very long prompts for display
            display_prompt = prompt if len(prompt) <= 80 else prompt[:77] + "..."
            console.print_info(
                f"Prompt: {display_prompt}\n"
                f"Model: {model} • Size: {size or 'model default'}\n"
                f"Settings: {steps if steps is not None else 'model default'} steps, "
                f"CFG {cfg_scale if cfg_scale is not None else 'model default'}\n"
                f"Estimated time: {self._estimate_generation_time(model, size)}"
            )

        logger.debug(
            f"Generating image: prompt='{prompt[:50]}...', model={model}, size={size}"
        )

        try:
            # Ensure model is loaded before generation
            if console and hasattr(console, "start_progress"):
                console.start_progress(f"Loading {model} model...")

            logger.debug(f"Loading SD model: {model}")
            try:
                self.sd_client.load_model(
                    model, auto_download=legacy_sd, prompt=False, timeout=600
                )
                if console and hasattr(console, "stop_progress"):
                    console.stop_progress()
            except LemonadeClientError as e:
                if console and hasattr(console, "stop_progress"):
                    console.stop_progress()

                # If already loaded, continue silently
                if "already loaded" in str(e).lower():
                    logger.debug(f"Model already loaded: {model}")
                else:
                    logger.error("Failed to load SD model %s: %s", model, e)
                    return {
                        "status": "error",
                        "error": self._describe_client_error(e, model=model),
                    }

            # Start progress for generation with timer (show_timer not supported by all consoles)
            if console and hasattr(console, "start_progress"):
                import inspect

                _sp_params = inspect.signature(console.start_progress).parameters
                if "show_timer" in _sp_params:
                    console.start_progress(
                        f"Generating image ({steps_label})...", show_timer=True
                    )
                else:
                    console.start_progress(f"Generating image ({steps_label})...")

            start_time = time.time()

            # Heavy image backends can take minutes and load large models.
            timeout = (
                900
                if not legacy_sd or ("Base" in model and size == "1024x1024")
                else 300
            )

            response = self.sd_client.generate_image(
                prompt=prompt,
                model=model,
                size=size,
                steps=steps,
                cfg_scale=cfg_scale,
                seed=seed,
                timeout=timeout,
            )

            if console and hasattr(console, "stop_progress"):
                console.stop_progress()

            generation_time_s = round(time.time() - start_time, 1)

            image_bytes, problem = decode_image_response(response)
            if problem is None:
                problem = image_problem(image_bytes)
            if problem is not None:
                error_msg = (
                    f"{model} returned no usable image: {problem}. Retry, or "
                    "pick a different model with list_sd_models"
                )
                if console and hasattr(console, "print_error"):
                    console.print_error(error_msg)
                logger.error(error_msg)
                return {"status": "error", "error": error_msg}

            image_path = self._save_image(prompt, image_bytes, model)
            if not image_path.is_file() or image_path.stat().st_size != len(
                image_bytes
            ):
                error_msg = f"{model} image was not written to {image_path}"
                if console and hasattr(console, "print_error"):
                    console.print_error(error_msg)
                logger.error(error_msg)
                return {"status": "error", "error": error_msg}

            saved_to: Optional[Path] = None
            if user_target is not None:
                from gaia.agents.tools.dictation_tools import CopyFailed, copy_for_user

                saved_to = (
                    user_target / image_path.name if target_is_folder else user_target
                )
                if saved_to.resolve() != image_path.resolve():
                    denied = path_access.write_access_error(
                        self, saved_to, content_size=len(image_bytes)
                    )
                    if denied is not None:
                        error_msg = str(
                            denied.get("error")
                            or f"Write access denied for {saved_to}."
                        )
                        if console and hasattr(console, "print_error"):
                            console.print_error(error_msg)
                        logger.error(error_msg)
                        return {**denied, "kept_at": str(image_path)}
                    try:
                        copy_for_user(image_path, saved_to, "generate_image")
                    except (CopyFailed, SnapshotError) as exc:
                        error_msg = str(exc)
                        if console and hasattr(console, "print_error"):
                            console.print_error(error_msg)
                        logger.error(error_msg)
                        return {
                            "status": "error",
                            "error": error_msg,
                            "kept_at": str(image_path),
                        }

            # Compute hash for deduplication
            image_hash = hashlib.sha256(image_bytes).hexdigest()[:16]

            shown_path = saved_to or image_path
            # Build result
            result = {
                "status": "success",
                "image_path": str(image_path),
                "prompt": prompt,
                "model": model,
                "size": size,
                "steps": steps,
                "seed": seed,
                "image_hash": image_hash,
                "generation_time_s": generation_time_s,
                "display_message": f"Saved {shown_path}",
            }
            if saved_to is not None:
                result["saved_to"] = str(saved_to)

            # Track in session history
            self.sd_generations.append(
                {
                    **result,
                    "created_at": datetime.now().isoformat(),
                }
            )

            # Display the image in terminal first if supported
            if console and hasattr(console, "print_image"):
                console.print_image(
                    str(image_path),
                    caption=f"{model} • {size or 'default size'} • {steps_label}",
                    prompt_to_open=False,  # Don't prompt yet
                )

            # Show success message after image
            if console and hasattr(console, "print_success"):
                time_str = (
                    f"{generation_time_s:.1f}s"
                    if generation_time_s < 60
                    else f"{generation_time_s / 60:.1f}m"
                )
                console.print_success(
                    f"Image generated in {time_str}\n"
                    f"Saved: {Path(shown_path).absolute()}"
                )

            # Note: Open prompt handled by CLI after agent completes its story
            logger.debug(f"Image generated: {image_path} ({generation_time_s:.1f}s)")
            return result

        except LemonadeClientError as e:
            if console and hasattr(console, "stop_progress"):
                console.stop_progress()

            error_msg = self._describe_client_error(e, model=model)

            if console and hasattr(console, "print_error"):
                console.print_error(error_msg)

            logger.error("SD generation failed for %s: %s", model, e)
            return {"status": "error", "error": error_msg}

        except Exception as e:
            if console and hasattr(console, "stop_progress"):
                console.stop_progress()

            error_msg = f"Image generation failed: {str(e)}"

            if console and hasattr(console, "print_error"):
                console.print_error(error_msg)

            logger.error(error_msg, exc_info=True)
            return {"status": "error", "error": error_msg}

    def _cloud_image_choice(self, model: Optional[str]) -> Any:
        """The cloud model chosen in image settings, None for this PC, or an error dict.

        Followed only by agents that follow the user's image settings, and not
        when the request names a different model.
        """
        if not getattr(self, "sd_follow_user_settings", False):
            return None
        from gaia.llm import cloud_media
        from gaia.llm.local_only import CloudDisabledError

        try:
            value = cloud_media.saved_value(cloud_media.IMAGE)
            if not value:
                return None
            choice = cloud_media.resolve(cloud_media.IMAGE, value)
            if model and model != choice.model.id:
                return None
            return choice
        except (cloud_media.CloudMediaError, CloudDisabledError) as e:
            return {"status": "error", "error": str(e)}

    def _generate_cloud_image(
        self, choice: Any, prompt: str, size: Optional[str]
    ) -> Dict[str, Any]:
        """Make one image on the chosen cloud provider and save it like a local one."""
        import time

        from gaia.config import GaiaConfig
        from gaia.llm import cloud_media
        from gaia.llm.local_only import CloudDisabledError

        model = choice.model.id
        size = size or GaiaConfig.load().image_cloud_size or "1024x1024"
        console = getattr(self, "console", None)
        if console and hasattr(console, "start_progress"):
            console.start_progress(
                f"Creating the image with {model} on {choice.provider_name}..."
            )
        start_time = time.time()
        try:
            image_bytes = cloud_media.generate_image(choice, prompt, size)
        except (cloud_media.CloudMediaError, CloudDisabledError, ConnectionError) as e:
            logger.error("Cloud image generation failed for %s: %s", model, e)
            return {"status": "error", "error": str(e)}
        finally:
            if console and hasattr(console, "stop_progress"):
                console.stop_progress()
        generation_time_s = round(time.time() - start_time, 1)
        problem = image_problem(image_bytes)
        if problem is not None:
            return {
                "status": "error",
                "error": f"{model} on {choice.provider_name} returned no usable "
                f"image: {problem}. Try again.",
            }
        try:
            image_path = self._save_image(prompt, image_bytes, model)
        except (OSError, SnapshotError) as e:
            return {"status": "error", "error": f"Couldn't save the {model} image: {e}"}
        if not image_path.is_file() or image_path.stat().st_size != len(image_bytes):
            return {
                "status": "error",
                "error": f"{model} image was not written to {image_path}",
            }
        result = {
            "status": "success",
            "image_path": str(image_path),
            "prompt": prompt,
            "model": model,
            "provider": choice.provider_name,
            "size": size,
            "steps": None,
            "seed": None,
            "image_hash": hashlib.sha256(image_bytes).hexdigest()[:16],
            "generation_time_s": generation_time_s,
            "display_message": f"Saved {image_path}",
        }
        self.sd_generations.append({**result, "created_at": datetime.now().isoformat()})
        if console and hasattr(console, "print_image"):
            console.print_image(
                str(image_path),
                caption=f"{model} on {choice.provider_name} • {size}",
                prompt_to_open=False,
            )
        return result

    def _saved_image_settings(self) -> Optional[Dict[str, Any]]:
        """The user's saved image model, size and steps, when this agent follows them.

        Read fresh so a change in either app's settings applies to the next
        image. None when not following, or when no model was saved.

        Raises:
            GaiaConfigError: config.json exists but cannot be read.
        """
        if not getattr(self, "sd_follow_user_settings", False):
            return None
        from gaia.config import GaiaConfig

        config = GaiaConfig.load()
        if not config.image_model:
            return None
        return {
            "model": config.image_model,
            "size": config.image_size,
            "steps": config.image_steps,
        }

    @staticmethod
    def _describe_client_error(error: Exception, model: str) -> str:
        """Turn a Lemonade client error into something the user can act on.

        Order matters: a ``requests`` read-timeout carries "HTTPConnectionPool"
        in its text, so a substring test for "connect" reports a live server as
        unreachable and sends the user off to restart something that was fine.
        Timeouts are checked first.

        Remedies come from the launcher hints, never a literal command — the
        modern install ships ``lemonade``/``lemond``, not ``lemonade-server``.
        """
        raw = str(error)
        lowered = raw.lower()

        if "timed out" in lowered or "timeout" in lowered:
            return (
                f"Timed out waiting for {model}; the server is running but did "
                "not answer in time. First use of an SD model both downloads "
                "and loads several GB. Pre-fetch it "
                f"({describe_client_hint('pull', model).instruction}), confirm "
                f"it loads ({describe_client_hint('load', model).instruction}), "
                f"then retry. ({raw})"
            )
        if "connection refused" in lowered or "failed to establish" in lowered:
            return (
                "Cannot reach Lemonade Server "
                f"({describe_start_hint().instruction}), or set "
                f"LEMONADE_BASE_URL to a running server. ({raw})"
            )
        return f"Image generation failed for {model}: {raw}"

    def _estimate_generation_time(self, model: str, size: str) -> str:
        """
        Estimate generation time based on model and size.

        Args:
            model: SD model name
            size: Image size

        Returns:
            Human-readable time estimate
        """
        # Estimates based on actual measurements
        estimates = {
            ("SD-Turbo", "512x512"): "~15 seconds",
            ("SDXL-Turbo", "512x512"): "~20 seconds",
            ("SDXL-Turbo", "1024x1024"): "~1 minute",
            ("SD-1.5", "512x512"): "~1.5 minutes",
            ("SDXL-Base-1.0", "512x512"): "~2 minutes",
            ("SDXL-Base-1.0", "1024x1024"): "~9 minutes",
        }
        return estimates.get((model, size), "depends on model and hardware")

    def _save_image(self, prompt: str, image_bytes: bytes, model: str) -> Path:
        """
        Save image bytes to file with generated filename.

        Args:
            prompt: Original prompt (used for filename)
            image_bytes: PNG image data
            model: Model used (included in filename)

        Returns:
            Path to saved image file
        """
        # Both prompt and model can originate in a tool call: neither may
        # introduce path segments or control whitespace into an output name.
        safe_prompt = re.sub(r"\s+", "_", re.sub(r"[^\w\s-]", "", prompt[:40]).strip())
        safe_model = re.sub(r"\.{2,}|[^A-Za-z0-9_.-]", "_", model[:80])
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Content hash: two fast Turbo runs of one prompt land in the same second.
        digest = hashlib.sha256(image_bytes).hexdigest()[:8]
        filename = f"{safe_prompt}_{safe_model}_{timestamp}_{digest}.png"

        image_path = self.sd_output_dir / filename
        before_change(image_path, "generate_image")
        image_path.write_bytes(image_bytes)

        return image_path.resolve()

    @staticmethod
    def get_base_sd_guidelines() -> str:
        """
        Get static SD prompt engineering guidelines (no instance state required).

        Returns research-backed SD guidelines and workflow instructions that work
        for all SD models. Call this if you need base guidelines before init_sd().

        Returns:
            Static SD guidelines + workflow instructions
        """
        from gaia.sd.prompts import BASE_GUIDELINES, WORKFLOW_INSTRUCTIONS

        return BASE_GUIDELINES + WORKFLOW_INSTRUCTIONS

    def get_sd_system_prompt(self) -> str:
        """
        Get complete SD system prompt (base + model-specific).

        Composes base SD guidelines with model-specific prompt engineering.
        Safe to call before init_sd() - returns base guidelines as fallback.

        Returns:
            Complete SD prompt (base + model-specific if available)

        Example:
            def _get_system_prompt(self) -> str:
                return self.get_sd_system_prompt()  # Gets full SD prompt
        """
        # Start with static base guidelines
        base = self.get_base_sd_guidelines()

        # Add model-specific enhancements if mixin initialized
        if hasattr(self, "sd_default_model"):
            from gaia.sd.prompts import MODEL_SPECIFIC_PROMPTS

            model_specific = MODEL_SPECIFIC_PROMPTS.get(
                self.sd_default_model, MODEL_SPECIFIC_PROMPTS.get("SDXL-Turbo", "")
            )
            if model_specific:
                return base + model_specific

        return base  # Fallback: just base guidelines
