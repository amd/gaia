#!/usr/bin/env python3
# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Gaia Talk SDK - Unified voice and text chat integration
"""

import logging
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, AsyncGenerator, Callable, Dict, Optional

from gaia.audio.audio_client import AudioClient
from gaia.chat.sdk import AgentConfig, AgentSDK
from gaia.llm.lemonade_client import resolve_local_chat_model
from gaia.llm.providers.claude import DEFAULT_CLAUDE_MODEL
from gaia.logger import get_logger


class TalkMode(Enum):
    """Talk mode options."""

    TEXT_ONLY = "text_only"
    VOICE_ONLY = "voice_only"
    VOICE_AND_TEXT = "voice_and_text"


@dataclass
class TalkConfig:
    """Configuration for TalkSDK."""

    # Voice-specific settings
    whisper_model_size: str = "base"
    audio_device_index: Optional[int] = None  # Use default input device
    silence_threshold: float = 0.5
    mic_threshold: float = 0.003  # Microphone amplitude threshold for voice detection
    enable_tts: bool = True
    mode: TalkMode = TalkMode.VOICE_AND_TEXT

    # Chat settings (from AgentConfig)
    # The PC's default from setup: a small PC never downloads Gemma.
    model: str = field(default_factory=resolve_local_chat_model)
    max_tokens: int = 512
    system_prompt: Optional[str] = None
    max_history_length: int = 4  # Number of conversation pairs to keep
    assistant_name: str = "gaia"

    # General settings
    use_claude: bool = False  # Use Claude API
    claude_model: str = DEFAULT_CLAUDE_MODEL  # Claude model when use_claude=True
    base_url: Optional[str] = (
        None  # Lemonade server base URL (None = use LEMONADE_BASE_URL env var)
    )
    show_stats: bool = False
    logging_level: str = "INFO"

    # RAG settings (optional - for document Q&A)
    rag_documents: Optional[list] = None  # PDF documents to index


@dataclass
class TalkResponse:
    """Response from talk operations."""

    text: str
    stats: Optional[Dict[str, Any]] = None
    is_complete: bool = True


class TalkSDK:
    """
    Gaia Talk SDK - Unified voice and text chat integration.

    This SDK provides a simple interface for integrating Gaia's voice and text
    chat capabilities into applications.

    Example usage:
        ```python
        from gaia.talk.sdk import TalkSDK, TalkConfig

        # Create SDK instance
        config = TalkConfig(enable_tts=True, show_stats=True)
        talk = TalkSDK(config)

        # Text chat
        response = await talk.chat("Hello, how are you?")
        print(response.text)

        # Streaming chat
        async for chunk in talk.chat_stream("Tell me a story"):
            print(chunk.text, end="", flush=True)

        # Voice chat with document Q&A
        talk_rag = TalkSDK(TalkConfig(enable_tts=True))
        talk_rag.enable_rag(documents=["manual.pdf", "guide.pdf"])
        await talk_rag.start_voice_session()

        # Voice chat with callback
        def on_voice_input(text):
            print(f"User said: {text}")

        await talk.start_voice_session(on_voice_input)
        ```
    """

    def __init__(self, config: Optional[TalkConfig] = None):
        """
        Initialize the TalkSDK.

        Args:
            config: Configuration options. If None, uses defaults.

        Raises:
            RuntimeError: A requested RAG document could not be indexed.
        """
        self.config = config or TalkConfig()
        self.log = get_logger(__name__)
        self.log.setLevel(getattr(logging, self.config.logging_level))

        # Initialize AgentSDK for text generation with conversation history
        chat_config = AgentConfig(
            model=self.config.model,
            max_tokens=self.config.max_tokens,
            system_prompt=self.config.system_prompt,
            max_history_length=self.config.max_history_length,
            assistant_name=self.config.assistant_name,
            show_stats=self.config.show_stats,
            logging_level=self.config.logging_level,
            use_claude=self.config.use_claude,
            claude_model=self.config.claude_model,
            base_url=self.config.base_url,
        )
        self.chat_sdk = AgentSDK(chat_config)

        # Initialize AudioClient with configuration (for voice features)
        self.audio_client = AudioClient(
            whisper_model_size=self.config.whisper_model_size,
            audio_device_index=self.config.audio_device_index,
            silence_threshold=self.config.silence_threshold,
            mic_threshold=self.config.mic_threshold,
            enable_tts=self.config.enable_tts,
            logging_level=self.config.logging_level,
            use_claude=self.config.use_claude,
            system_prompt=self.config.system_prompt,
            model=self.config.model,
            claude_model=self.config.claude_model,
            base_url=self.config.base_url,
        )

        self.show_stats = self.config.show_stats
        self._voice_session_active = False

        # Explicitly requested documents must be available before voice chat starts.
        if self.config.rag_documents and not self.enable_rag(
            documents=self.config.rag_documents
        ):
            raise RuntimeError(
                "Could not index the requested documents for voice chat. "
                "Check the RAG error above and retry. "
                "See https://amd-gaia.ai/docs/guides/talk#document-qa-with-voice"
            )

        self.log.info("TalkSDK initialized with AgentSDK integration")

    async def chat(self, message: str) -> TalkResponse:
        """
        Send a text message and get a complete response.

        Args:
            message: The message to send

        Returns:
            TalkResponse with the complete response
        """
        try:
            # Use AgentSDK for text generation (with conversation history)
            chat_response = self.chat_sdk.send(message)

            stats = None
            if self.show_stats:
                stats = chat_response.stats or self.get_stats()

            return TalkResponse(text=chat_response.text, stats=stats, is_complete=True)

        except Exception as e:
            self.log.error(f"Error in chat: {e}")
            raise

    async def chat_stream(self, message: str) -> AsyncGenerator[TalkResponse, None]:
        """
        Send a text message and get a streaming response.

        Args:
            message: The message to send

        Yields:
            TalkResponse chunks as they arrive
        """
        try:
            # Use AgentSDK for streaming text generation (with conversation history)
            for chat_chunk in self.chat_sdk.send_stream(message):
                if not chat_chunk.is_complete:
                    yield TalkResponse(text=chat_chunk.text, is_complete=False)
                else:
                    # Final chunk with stats
                    stats = chat_chunk.stats if self.show_stats else None
                    yield TalkResponse(text="", stats=stats, is_complete=True)

        except Exception as e:
            self.log.error(f"Error in chat_stream: {e}")
            raise

    async def process_voice_input(self, text: str) -> TalkResponse:
        """
        Process voice input text through the complete voice pipeline.

        This includes TTS output if enabled.

        Args:
            text: The transcribed voice input

        Returns:
            TalkResponse with the processed response
        """
        try:
            # Use AgentSDK to generate response (with conversation history)
            chat_response = self.chat_sdk.send(text)

            # If TTS is enabled, speak the response
            if self.config.enable_tts and getattr(self.audio_client, "tts", None):
                await self.audio_client.speak_text(chat_response.text)

            stats = None
            if self.show_stats:
                stats = chat_response.stats or self.get_stats()

            return TalkResponse(text=chat_response.text, stats=stats, is_complete=True)

        except Exception as e:
            self.log.error(f"Error processing voice input: {e}")
            raise

    async def start_voice_session(
        self,
        on_voice_input: Optional[Callable[[str], None]] = None,
    ) -> None:
        """
        Start an interactive voice session.

        Args:
            on_voice_input: Optional callback called when voice input is detected
        """
        try:
            self._voice_session_active = True

            # Initialize TTS if enabled
            self.audio_client.initialize_tts()

            # Create voice processor that uses AgentSDK for responses
            async def voice_processor(text: str):
                # Keep the documented voice command out of the conversation.
                # The history belongs to TalkSDK's AgentSDK, not AudioClient's
                # provider client, so handle it at this boundary.
                if text.lower().strip().rstrip(".!?") == "restart":
                    self.clear_history()
                    print("Conversation history cleared.")
                    return

                # Call user callback if provided
                if on_voice_input:
                    on_voice_input(text)

                # Use AgentSDK to generate response (with conversation history)
                chat_response = self.chat_sdk.send(text)

                # If TTS is enabled, speak the response
                if self.config.enable_tts and getattr(self.audio_client, "tts", None):
                    await self.audio_client.speak_text(chat_response.text)

                # Print the response for user feedback
                print(f"{self.config.assistant_name.title()}: {chat_response.text}")

                # Show stats if enabled
                if self.show_stats and chat_response.stats:
                    print(f"Stats: {chat_response.stats}")

            # Start voice chat session with our processor
            await self.audio_client.start_voice_chat(voice_processor)

        except KeyboardInterrupt:
            self.log.info("Voice session interrupted by user")
        except Exception as e:
            self.log.error(f"Error in voice session: {e}")
            raise
        finally:
            self._voice_session_active = False
            self.log.info("Voice chat session ended")

    async def halt_generation(self) -> None:
        """Stop the reply being spoken. Has no effect before speech starts."""
        try:
            await self.audio_client.halt_generation()
        except Exception as e:
            self.log.error(f"Error halting generation: {e}")
            raise

    def get_stats(self) -> Dict[str, Any]:
        """
        Get performance statistics.

        Returns:
            Dictionary of performance stats
        """
        try:
            # Get stats from AgentSDK instead of directly from LLMClient
            return self.chat_sdk.get_stats()
        except Exception as e:
            self.log.warning(f"Failed to get stats: {e}")
            return {}

    def update_config(self, **kwargs) -> None:
        """
        Update configuration dynamically.

        A new ``base_url`` applies to messages at once, and to listening and
        speaking when the next voice session starts.

        Args:
            **kwargs: TalkConfig fields to update

        Raises:
            TypeError: A name is not a TalkConfig field.
        """
        replace(self.config, **kwargs)  # refuses a misspelled name before any change

        # The chat goes first: if it refuses a change, nothing changes
        chat_updates = {
            key: value
            for key, value in kwargs.items()
            if hasattr(self.chat_sdk.config, key)
        }
        if chat_updates:
            self.chat_sdk.update_config(**chat_updates)

        # Update our config
        for key, value in kwargs.items():
            setattr(self.config, key, value)

        # Update show_stats
        if "show_stats" in kwargs:
            self.show_stats = kwargs["show_stats"]

        # Update AudioClient configuration
        if "silence_threshold" in kwargs:
            self.audio_client.silence_threshold = kwargs["silence_threshold"]
        if "base_url" in kwargs:
            self.audio_client.base_url = kwargs["base_url"]
        if "system_prompt" in kwargs:
            # Also update AudioClient's system prompt for consistency
            self.audio_client.llm_client.system_prompt = kwargs["system_prompt"]

    def clear_history(self) -> None:
        """Clear the conversation history."""
        self.chat_sdk.clear_history()
        self.log.debug("Conversation history cleared")

    def get_history(self) -> list:
        """Get the current conversation history."""
        return self.chat_sdk.get_history()

    def get_formatted_history(self) -> list:
        """Get the conversation history in structured format."""
        return self.chat_sdk.get_formatted_history()

    def enable_rag(self, documents: Optional[list] = None, **rag_kwargs) -> bool:
        """
        Enable RAG (Retrieval-Augmented Generation) for document-based voice/text chat.

        Args:
            documents: List of PDF file paths to index
            **rag_kwargs: Additional RAG configuration options

        Returns:
            True if RAG was successfully enabled
        """
        try:
            enabled = bool(self.chat_sdk.enable_rag(documents=documents, **rag_kwargs))
            if enabled:
                self.log.info(
                    f"RAG enabled with {len(documents) if documents else 0} documents"
                )
            else:
                self.log.warning(
                    "RAG enabled but one or more documents failed to index"
                )
            return enabled
        except ImportError:
            self.log.warning(
                "RAG dependencies not available. "
                'Install with: uv pip install "amd-gaia[talk,rag]"'
            )
            return False
        except Exception as e:
            self.log.error(f"Failed to enable RAG: {e}")
            return False

    def disable_rag(self) -> None:
        """Disable RAG functionality."""
        self.chat_sdk.disable_rag()
        self.log.info("RAG disabled")

    def add_document(self, document_path: str) -> bool:
        """
        Add a document to the RAG index.

        Args:
            document_path: Path to PDF file to index

        Returns:
            True if document was successfully added
        """
        if not self.chat_sdk.rag_enabled:
            self.log.warning("RAG not enabled. Call enable_rag() first.")
            return False

        try:
            return self.chat_sdk.add_document(document_path)
        except Exception as e:
            self.log.error(f"Failed to add document {document_path}: {e}")
            return False

    @property
    def is_voice_session_active(self) -> bool:
        """Check if a voice session is currently active."""
        return self._voice_session_active

    @property
    def audio_devices(self) -> list:
        """Get list of available audio input devices."""
        try:
            from gaia.audio.audio_recorder import AudioRecorder

            recorder = AudioRecorder()
            return recorder.list_audio_devices()
        except Exception as e:
            self.log.error(f"Error listing audio devices: {e}")
            return []


class SimpleTalk:
    """
    Ultra-simple interface for quick integration.

    Example usage:
        ```python
        from gaia.talk.sdk import SimpleTalk

        talk = SimpleTalk()

        # Simple text chat
        response = await talk.ask("What's the weather like?")
        print(response)

        # Simple voice chat
        await talk.voice_chat()  # Starts interactive session
        ```
    """

    def __init__(
        self,
        system_prompt: Optional[str] = None,
        enable_tts: bool = True,
        assistant_name: str = "gaia",
    ):
        """
        Initialize SimpleTalk with minimal configuration.

        Args:
            system_prompt: Optional system prompt for the AI
            enable_tts: Whether to enable text-to-speech
            assistant_name: Name to use for the assistant
        """
        config = TalkConfig(
            system_prompt=system_prompt,
            enable_tts=enable_tts,
            assistant_name=assistant_name,
            show_stats=False,
            logging_level="WARNING",  # Minimal logging
        )
        self._sdk = TalkSDK(config)

    async def ask(self, question: str) -> str:
        """
        Ask a question and get a text response.

        Args:
            question: The question to ask

        Returns:
            The AI's response as a string
        """
        response = await self._sdk.chat(question)
        return response.text

    async def ask_stream(self, question: str):
        """
        Ask a question and get a streaming response.

        Args:
            question: The question to ask

        Yields:
            Response chunks as they arrive
        """
        async for chunk in self._sdk.chat_stream(question):
            if not chunk.is_complete:
                yield chunk.text

    async def voice_chat(self) -> None:
        """Start an interactive voice chat session."""
        print("Starting voice chat... Say 'stop' to quit or press Ctrl+C")

        def on_voice_input(text: str):
            print(f"You: {text}")

        await self._sdk.start_voice_session(on_voice_input)

    def clear_memory(self) -> None:
        """Clear the conversation memory."""
        self._sdk.clear_history()

    def get_conversation(self) -> list:
        """Get the conversation history in a readable format."""
        return self._sdk.get_formatted_history()


# Convenience functions for one-off usage
async def quick_chat(
    message: str, system_prompt: Optional[str] = None, assistant_name: str = "gaia"
) -> str:
    """
    Quick one-off text chat with conversation memory.

    Args:
        message: Message to send
        system_prompt: Optional system prompt
        assistant_name: Name to use for the assistant

    Returns:
        AI response
    """
    config = TalkConfig(
        system_prompt=system_prompt,
        assistant_name=assistant_name,
        enable_tts=False,
        logging_level="WARNING",
        max_history_length=2,  # Small history for quick chat
    )
    sdk = TalkSDK(config)
    response = await sdk.chat(message)
    return response.text


async def quick_voice_chat(
    system_prompt: Optional[str] = None, assistant_name: str = "gaia"
) -> None:
    """
    Quick one-off voice chat session with conversation memory.

    Args:
        system_prompt: Optional system prompt
        assistant_name: Name to use for the assistant
    """
    simple = SimpleTalk(system_prompt=system_prompt, assistant_name=assistant_name)
    await simple.voice_chat()
