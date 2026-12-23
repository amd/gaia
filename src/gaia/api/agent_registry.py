# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Agent Registry - Exposes GAIA agents as OpenAI "models"

GAIA doesn't manage LLM models (Lemonade does that). Instead, we expose
GAIA agents as "models" in the OpenAI API, allowing users to select which
agent type they want to use.

Example:
    A caller selects the "gaia" model -> the flagship GaiaAgent

One agent is exposed. Capability that used to mean picking a different agent is
now a skill the flagship loads on demand.
"""

import logging
import os
import time
from typing import Any, Dict, List, Optional

from gaia.agents.base.agent import Agent
from gaia.agents.base.api_agent import ApiAgent
from gaia.agents.install_hints import source_install_command
from gaia.api.flagship import api_unavailable_reason
from gaia.api.sse_handler import SSEOutputHandler

logger = logging.getLogger(__name__)


# Agent mappings: "model" name -> (Agent class, init params). These are the
# "models" exposed in /v1/models and selectable from any OpenAI-compatible
# client (VSCode, curl, an SDK).
#
# One entry, the flagship. The per-task agents this map used to expose were
# collapsed into skills the flagship loads on demand, so "which agent" is no
# longer a routing decision a caller has to make up front.
AGENT_MODELS = {
    "gaia": {
        "class_name": "gaiapy.agent.GaiaAgent",
        "init_params": {
            "silent_mode": True,
            "streaming": False,
        },
        "description": (
            "GAIA flagship agent — conversation, documents, data, web research, "
            "memory, and skills"
        ),
    }
}


# Apply environment variable overrides to all agent init_params
# These are set by app.py when starting the API server with debug flags
def _apply_env_overrides():
    """
    Read environment variables set by `gaia api start` and override agent init_params.

    Environment variables:
        GAIA_API_DEBUG: Enable debug logging and console output
        GAIA_API_SHOW_PROMPTS: Display prompts sent to LLM
        GAIA_API_STREAMING: Enable real-time streaming of LLM responses
    """
    debug = os.environ.get("GAIA_API_DEBUG") == "1"
    show_prompts = os.environ.get("GAIA_API_SHOW_PROMPTS") == "1"
    streaming = os.environ.get("GAIA_API_STREAMING") == "1"

    # Apply overrides to all agents
    for model_id, config in AGENT_MODELS.items():
        init_params = config["init_params"]

        # When debug is enabled, disable silent_mode to show console output
        if debug:
            init_params["debug"] = True
            init_params["silent_mode"] = False
            logger.info(f"Debug mode enabled for {model_id}")

        if show_prompts:
            init_params["show_prompts"] = True
            logger.info(f"Show prompts enabled for {model_id}")

        if streaming:
            init_params["streaming"] = True
            logger.info(f"Streaming enabled for {model_id}")


# Apply environment overrides at module import time
_apply_env_overrides()


def _model_limits(model: Optional[str]) -> Dict[str, int]:
    """What a caller may send and get back in one turn on *model*.

    An agent keeps at most half its window for the conversation; its own prompt,
    tools and reply take the rest. *model* None is this machine's default.
    """
    from gaia.agents.base.agent import CLOUD_MAX_OUTPUT_TOKENS, local_max_output_tokens
    from gaia.agents.base.history import model_context_window
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        is_cloud_model_with_catalog,
        resolve_default_chat_model,
    )

    model = model or resolve_default_chat_model()
    claude = model.startswith("claude-")
    cloud = not claude and is_cloud_model_with_catalog(model)
    if claude or cloud:
        window = model_context_window(model, claude=claude, cloud=cloud)
        max_output = min(CLOUD_MAX_OUTPUT_TOKENS, window // 2)
    else:
        # GAIA never reloads on the user's server, so its loaded window decides.
        window = LemonadeClient(verbose=False).users_server_window(
            model
        ) or model_context_window(model)
        max_output = local_max_output_tokens(window)
    return {"max_input_tokens": window // 2, "max_output_tokens": max_output}


class AgentRegistry:
    """
    Registry that exposes GAIA agents as OpenAI-compatible "models".

    Note: These aren't LLM models - they're GAIA agent types.
    Lemonade handles the actual LLM models underneath.
    """

    def __init__(self):
        """Initialize registry with hardcoded agents"""
        self._loaded_classes: Dict[str, type] = {}

    def _load_agent_class(self, class_path: str) -> type:
        """
        Dynamically load agent class from module path.

        Args:
            class_path: Full module path (e.g., "gaiapy.agent.GaiaAgent")

        Returns:
            Agent class
        """
        if class_path in self._loaded_classes:
            return self._loaded_classes[class_path]

        module_path, class_name = class_path.rsplit(".", 1)
        module = __import__(module_path, fromlist=[class_name])
        cls = getattr(module, class_name)

        self._loaded_classes[class_path] = cls
        return cls

    def get_agent(self, model_id: str) -> Agent:
        """
        Instantiate and return agent for model ID with SSE output handler.

        Args:
            model_id: Model ID (e.g., "gaia")

        Returns:
            Agent instance configured for API streaming

        Raises:
            ValueError: If model_id not found

        Example:
            >>> registry = AgentRegistry()
            >>> agent = registry.get_agent("gaia")
            >>> result = agent.process_query("Write hello world")
        """
        if model_id not in AGENT_MODELS:
            available = ", ".join(AGENT_MODELS.keys())
            raise ValueError(
                f"Model '{model_id}' not found. " f"Available models: {available}"
            )

        config = AGENT_MODELS[model_id]

        try:
            agent_class = self._load_agent_class(config["class_name"])
            init_params = config["init_params"].copy()

            # Check if debug mode is enabled
            debug_mode = os.environ.get("GAIA_API_DEBUG") == "1"

            # API layer always uses SSEOutputHandler for streaming to clients
            # Pass debug_mode flag to control verbosity
            init_params["output_handler"] = SSEOutputHandler(debug_mode=debug_mode)

            if debug_mode:
                logger.debug(f"Creating agent {model_id} with debug mode enabled")

            return agent_class(**init_params)
        except ImportError as e:
            logger.error(f"Failed to load agent {model_id}: {e}")
            reason = api_unavailable_reason()
            if reason:
                raise ValueError(reason) from e
            hint = ""
            if model_id == "gaia":
                hint = (
                    " The 'gaia' model is the flagship agent, which ships as the "
                    "'gaia-agent-gaia' wheel. It is not published yet (#2240); "
                    f"install it from source: '{source_install_command('gaia-agent-gaia')}'."
                )
            raise ValueError(f"Agent {model_id} not available: {e}.{hint}") from e

    def list_models(self) -> List[Dict[str, Any]]:
        """
        Return OpenAI-compatible model list.

        Note: These are GAIA agents exposed as "models", not LLM models.

        Returns:
            List of model metadata dicts for /v1/models endpoint

        Example:
            >>> registry = AgentRegistry()
            >>> models = registry.list_models()
            >>> [m["id"] for m in models]
            ['gaia']
        """
        models = []

        for model_id, config in AGENT_MODELS.items():
            try:
                agent_class = self._load_agent_class(config["class_name"])

                # Only an ApiAgent can customise its metadata, and asking costs
                # an instance. Check the CLASS first: clients poll /v1/models on
                # startup, and building an agent to read two integers off it
                # opens that agent's DB handles and HTTP session every time.
                if issubclass(agent_class, ApiAgent):
                    model_info = agent_class(**config["init_params"]).get_model_info()
                    logger.debug(
                        f"Agent {model_id} provides custom model info: {model_info}"
                    )
                else:
                    model_info = _model_limits(config["init_params"].get("model_id"))
            except Exception as e:
                # Agent not available or initialization failed, use defaults
                logger.warning(f"Agent {model_id} not available ({e}), using defaults")
                model_info = {
                    "max_input_tokens": 8192,
                    "max_output_tokens": 4096,
                }

            models.append(
                {
                    "id": model_id,
                    "object": "model",
                    "created": int(time.time()),
                    "owned_by": "amd-gaia",
                    "description": config.get("description", ""),
                    **model_info,
                }
            )

        return models

    def model_exists(self, model_id: str) -> bool:
        """
        Check if model ID exists.

        Args:
            model_id: Model ID to check

        Returns:
            True if model exists, False otherwise

        Example:
            >>> registry = AgentRegistry()
            >>> registry.model_exists("gaia")
            True
            >>> registry.model_exists("nonexistent")
            False
        """
        return model_id in AGENT_MODELS


# Global registry instance
registry = AgentRegistry()
