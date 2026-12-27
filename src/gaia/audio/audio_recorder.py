# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

# Standard library imports first
import queue
import threading
import time

# Third-party imports next
import numpy as np

from gaia.audio.sounddevice_hint import sounddevice_missing_message
from gaia.logger import get_logger

try:
    import sounddevice as sd

    _SD_IMPORT_ERROR = None
except (ImportError, OSError) as _e:  # OSError: installed, but no PortAudio
    sd = None
    _SD_IMPORT_ERROR = _e


class AudioRecorder:
    log = get_logger(__name__)

    def __init__(
        self,
        device_index=None,
    ):
        self.log = self.__class__.log  # Use the class-level logger for instances

        if sd is None:
            raise ImportError(
                sounddevice_missing_message("audio recording", _SD_IMPORT_ERROR)
            )

        # Add thread attributes
        self.record_thread = None
        self.process_thread = None

        # Audio parameters - optimized for better quality
        self.CHUNK = 1024 * 2  # Reduced for lower latency while maintaining quality
        self.DTYPE = "float32"
        self.CHANNELS = 1
        self.RATE = 16000
        self.device_index = (
            self._get_default_input_device() if device_index is None else device_index
        )
        self._is_recording = False
        self.audio_queue = queue.Queue()
        self.stream = None  # Add stream as class attribute

        #: Why the microphone stopped, set by the capture thread. ``None`` until
        #: something goes wrong. Capture runs on its own thread, so raising
        #: there reaches nobody — the caller reads this to say what happened
        #: instead of printing "Listening…" at a dead device (#3554).
        self.mic_error = None
        self._stop_requested = False

        # Voice detection parameters
        self.SILENCE_THRESHOLD = 0.003
        self.MIN_AUDIO_LENGTH = self.RATE * 0.25
        self.is_speaking = False

        # New attributes for pause functionality
        self.is_paused = False
        self.pause_lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        """True only while the capture thread is actually alive.

        A device error breaks out of ``_record_audio`` without unsetting the
        flag, so callers polling a plain attribute wait on "Listening..."
        forever after the microphone dies.
        """
        if not self._is_recording:
            return False
        return self.record_thread is None or self.record_thread.is_alive()

    @is_recording.setter
    def is_recording(self, value: bool) -> None:
        self._is_recording = bool(value)

    @property
    def capture_failed(self) -> bool:
        """True when capture stopped on a device error, not on request.

        Keyed on ``mic_error`` rather than thread liveness: ``_record_audio``
        clears ``is_recording`` on its way out, so by the time anyone asks,
        a failed capture and a requested stop look identical from the flag.
        """
        return self.mic_error is not None and not self._stop_requested

    def _get_default_input_device(self):
        """Get the default input device index."""
        try:
            default_device = sd.query_devices(kind="input")
            return default_device["index"]
        except Exception as e:
            self.log.error(f"Error getting default input device: {e}")
            # Fall back to device 0 if no default found
            return 0

    def _is_speech(self, audio_chunk):
        """Detect if audio chunk contains speech based on amplitude."""
        return np.abs(audio_chunk).mean() > self.SILENCE_THRESHOLD

    def device_error_message(self, verb: str, error: Exception) -> str:
        """One actionable line naming the device and what to try next."""
        try:
            name = sd.query_devices(self.device_index)["name"]
            device = f"[{self.device_index}] {name}"
        except Exception:  # noqa: BLE001 - the device is what is broken
            device = (
                f"index {self.device_index}"
                if self.device_index is not None
                else "the default input device"
            )
        return (
            f"Microphone unavailable: could not {verb} {device} ({error}). "
            "Pick another with `gaia talk --audio-device-index <N>`; list them "
            "with `gaia test --test-type asr-list-audio-devices`."
        )

    def _record_audio(self):
        """Internal method to record audio.

        Any failure clears ``is_recording`` and records the reason on
        ``mic_error``. This runs on its own thread, so the old ``raise`` reached
        nobody and left the flag set — which is what kept ``gaia talk`` printing
        "Listening…" at a microphone that never opened (#3554).
        """
        try:
            device_info = sd.query_devices(self.device_index)
            self.log.debug(f"Using audio device: {device_info['name']}")

            self.stream = sd.InputStream(
                samplerate=self.RATE,
                channels=self.CHANNELS,
                dtype=self.DTYPE,
                device=self.device_index,
                blocksize=self.CHUNK,
            )
            self.stream.start()

            self.log.debug("Recording started...")

            # For detecting continuous speech
            speech_buffer = np.array([], dtype=np.float32)
            silence_counter = 0
            SILENCE_LIMIT = (
                10  # Number of silent chunks before considering speech ended
            )

            chunk_count = 0
            self.log.debug(f"Silence threshold: {self.SILENCE_THRESHOLD}")

            while self.is_recording:
                try:
                    with self.pause_lock:
                        paused = self.is_paused
                    if paused:
                        # Keep draining the device and throw the frames away.
                        # Not reading lets the input ring buffer hand us the
                        # assistant's own speech the moment we resume.
                        self.stream.read(self.CHUNK)
                        speech_buffer = np.array([], dtype=np.float32)
                        self.is_speaking = False
                        silence_counter = 0
                        continue

                    frames, _ = self.stream.read(self.CHUNK)
                    data = frames[:, 0].copy()  # Extract mono channel
                    data = np.clip(data, -1, 1)

                    chunk_count += 1
                    energy = np.abs(data).mean()

                    # Log every 10th chunk to avoid spam
                    if chunk_count % 10 == 0:
                        self.log.debug(
                            f"Chunk {chunk_count}: energy={energy:.6f}, is_speech={self._is_speech(data)}, buffer_size={len(speech_buffer)}"
                        )

                    if self._is_speech(data):
                        silence_counter = 0
                        speech_buffer = np.concatenate((speech_buffer, data))
                        if (
                            not self.is_speaking
                            and len(speech_buffer) > self.MIN_AUDIO_LENGTH
                        ):
                            self.is_speaking = True
                    else:
                        silence_counter += 1
                        if self.is_speaking:
                            speech_buffer = np.concatenate((speech_buffer, data))

                        # If we've had enough silence and were speaking
                        if silence_counter >= SILENCE_LIMIT and self.is_speaking:
                            if len(speech_buffer) > self.MIN_AUDIO_LENGTH:
                                self.log.debug(
                                    f"Adding speech to queue: {len(speech_buffer)} samples ({len(speech_buffer)/self.RATE:.2f}s)"
                                )
                                self.audio_queue.put(speech_buffer)
                            else:
                                self.log.debug(
                                    f"Speech too short: {len(speech_buffer)} samples < {self.MIN_AUDIO_LENGTH}"
                                )
                            speech_buffer = np.array([], dtype=np.float32)
                            self.is_speaking = False
                            silence_counter = 0

                except Exception as e:
                    self.mic_error = self.device_error_message("read from", e)
                    self.log.error(self.mic_error)
                    break

        except Exception as e:
            # Opening or querying the device failed, so recording never began.
            self.mic_error = self.device_error_message("open", e)
            self.log.error(self.mic_error)
        finally:
            # Always clear the flag: the supervisor loop polls it to notice the
            # capture thread is gone, and it is the only way out of "Listening…".
            self.is_recording = False
            try:
                if self.stream is not None:
                    self.stream.stop()
                    self.stream.close()
                    self.stream = None
            except Exception as e:
                self.log.error(f"Error closing audio stream: {e}")

    def _process_audio(self):
        """Process recorded audio chunks from the queue."""
        while self.is_recording:
            try:
                # Process any audio in the queue
                if not self.audio_queue.empty():
                    _ = self.audio_queue.get_nowait()
                else:
                    time.sleep(0.1)  # Prevent busy-waiting
            except queue.Empty:
                continue
            except Exception as e:
                self.log.error(f"Error processing audio: {e}")
                break

    def list_audio_devices(self):
        """List all available audio input devices."""
        devices = sd.query_devices()
        info = []
        self.log.info("Available Audio Devices:")
        for dev_info in devices:
            if dev_info.get("max_input_channels", 0) > 0:
                self.log.info(f"Index {dev_info['index']}: {dev_info.get('name')}")
                info.append(dev_info)
        return info

    def get_device_name(self):
        """Get the name of the current audio device"""
        try:
            device_info = sd.query_devices(self.device_index)
            return device_info.get("name", f"Device {self.device_index}")
        except Exception as e:
            self.log.error(f"Error getting device name: {str(e)}")
            return f"Device {self.device_index} (Error: {str(e)})"

    def start_recording(self, duration=None):
        """Start recording and transcription."""
        self.log.debug("Initializing recording...")

        # Make sure we're not already recording
        if self.is_recording:
            self.log.warning("Recording is already in progress")
            return

        # Drop the previous session's dead thread before arming the flag --
        # ``is_recording`` reads thread liveness.
        self.record_thread = None
        # Set recording flag before starting threads
        self.mic_error = None
        self._stop_requested = False
        self.is_recording = True

        # Start record thread
        self.log.debug("Starting record thread...")
        self.record_thread = threading.Thread(target=self._record_audio)
        self.record_thread.start()

        # Wait a short moment to ensure recording has started
        time.sleep(0.1)

        # Start process thread
        self.log.debug("Starting process thread...")
        self.process_thread = threading.Thread(target=self._process_audio)
        self.process_thread.start()

        # Wait another moment to ensure processing has started
        time.sleep(0.1)

        if duration:
            time.sleep(duration)
            self.stop_recording()

    def stop_recording(self):
        """Stop recording and transcription."""
        self.log.debug("Stopping recording...")
        # Every thread calls this on its way out; cleaning up is not a request to stop.
        if self.mic_error is None:
            self._stop_requested = True
        self.is_recording = False
        if self.record_thread:
            self.log.debug("Waiting for record thread to finish...")
            self.record_thread.join()
        if self.process_thread:
            self.log.debug("Waiting for process thread to finish...")
            self.process_thread.join()
        self.log.debug("Recording stopped")

    def pause_recording(self):
        """Pause the recording without stopping threads."""
        with self.pause_lock:
            self.is_paused = True
            self.log.debug("Recording paused")

    def resume_recording(self):
        """Resume the recording."""
        with self.pause_lock:
            self.is_paused = False
            self.log.debug("Recording resumed")


if __name__ == "__main__":
    ar = AudioRecorder()

    print("Listing available audio devices...")
    ar.list_audio_devices()

    print("Starting 30-second recording session...")
    ar.start_recording(duration=30)
    print("Recording session completed!")
