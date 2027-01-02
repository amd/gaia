# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Playback must finish or fail explicitly before capture can resume."""

import queue
import threading
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from gaia.audio.kokoro_tts import TTS_SAMPLE_RATE, KokoroTTS


def _tts_and_text():
    tts = KokoroTTS.__new__(KokoroTTS)
    tts.preprocess_text = lambda text: text

    def generate(_text, stream_callback, *, interrupt_event=None):
        stream_callback(np.ones(24, dtype=np.float32))

    tts.generate_speech = generate
    text_queue = queue.Queue()
    text_queue.put("hello.")
    text_queue.put("__END__")
    return tts, text_queue


def test_streaming_waits_for_playback_and_closes_stream():
    tts, text_queue = _tts_and_text()
    stream = MagicMock()
    wrote = threading.Event()
    release = threading.Event()
    status = []
    errors = []

    def write(_audio):
        wrote.set()
        assert release.wait(2)

    stream.write.side_effect = write

    def run():
        try:
            tts.generate_speech_streaming(text_queue, status_callback=status.append)
        except Exception as error:
            errors.append(error)

    with patch("gaia.audio.kokoro_tts.sd") as sd:
        sd.OutputStream.return_value = stream
        runner = threading.Thread(target=run)
        runner.start()
        try:
            assert wrote.wait(2)
            assert runner.is_alive()
            assert status == [True]
            stream.close.assert_not_called()
        finally:
            release.set()
            runner.join(2)
    assert not runner.is_alive()
    assert not errors
    assert status == [True, False]
    stream.close.assert_called_once()


def test_streaming_keeps_a_number_whole_across_chunks():
    tts, _ = _tts_and_text()
    spoken = []
    tts.generate_speech = lambda text, **_kwargs: spoken.append(text)
    text_queue = queue.Queue()
    for chunk in ("It takes 5.", "5 GB. Run it", "__END__"):
        text_queue.put(chunk)

    with patch("gaia.audio.kokoro_tts.sd"):
        tts.generate_speech_streaming(text_queue)

    assert spoken == ["It takes 5.5 GB.", "Run it"]


def test_stalled_device_times_out_instead_of_hanging():
    tts, text_queue = _tts_and_text()
    tts.PLAYBACK_TIMEOUT_SLACK = 0.05
    release = threading.Event()
    closed = threading.Event()
    stream = MagicMock()
    stream.write.side_effect = lambda _audio: release.wait(2)
    stream.close.side_effect = closed.set
    try:
        with patch("gaia.audio.kokoro_tts.sd") as sd:
            sd.OutputStream.return_value = stream
            with pytest.raises(TimeoutError, match="microphone remains paused"):
                tts.generate_speech_streaming(text_queue)
    finally:
        release.set()
        assert closed.wait(2)


@pytest.mark.parametrize("text", ["One sentence.", "Final words"])
def test_interrupt_during_preprocessing_prevents_the_request(text):
    interrupt = threading.Event()
    chunks = queue.Queue()
    chunks.put(text)
    chunks.put("__END__")
    tts = KokoroTTS(client=MagicMock())
    tts.client.synthesize.return_value = (
        np.ones(24, dtype=np.float32),
        TTS_SAMPLE_RATE,
    )

    def preprocess(words):
        interrupt.set()
        return words

    tts.preprocess_text = preprocess
    with patch("gaia.audio.kokoro_tts.sd") as sd:
        tts.generate_speech_streaming(chunks, interrupt_event=interrupt)
    tts.client.synthesize.assert_not_called()
    sd.OutputStream.return_value.write.assert_not_called()


def test_timed_out_speaker_does_not_resume_the_rest_of_a_chunk():
    tts = KokoroTTS(client=MagicMock())
    tts.PLAYBACK_TIMEOUT_SLACK = 0.1
    samples = np.ones(TTS_SAMPLE_RATE // 10 + 7, dtype=np.float32)
    tts.client.synthesize.return_value = (samples, TTS_SAMPLE_RATE)
    chunks = queue.Queue()
    chunks.put("Hello.")
    chunks.put("__END__")
    release = threading.Event()
    closed = threading.Event()
    with patch("gaia.audio.kokoro_tts.sd") as sd:
        stream = sd.OutputStream.return_value
        stream.write.side_effect = lambda _audio: release.wait(5)
        stream.close.side_effect = closed.set
        try:
            with pytest.raises(TimeoutError, match="microphone remains paused"):
                tts.generate_speech_streaming(chunks)
        finally:
            release.set()
            assert closed.wait(5)
        stream.write.assert_called_once()
        np.testing.assert_array_equal(stream.write.call_args.args[0], samples[:-7])


@pytest.mark.parametrize("stop_after", [1, 2, None])
def test_long_audio_stops_between_blocks_without_losing_the_tail(stop_after):
    interrupt = threading.Event()
    text = queue.Queue()
    text.put("Hello.")
    text.put("__END__")
    tts = KokoroTTS(client=MagicMock())
    block = TTS_SAMPLE_RATE // 10
    samples = np.linspace(-1, 1, 3 * block + 7, dtype=np.float32)
    tts.client.synthesize.return_value = (samples, TTS_SAMPLE_RATE)
    written = []
    status = []

    def write(audio):
        written.append(audio.copy())
        if len(written) == stop_after:
            interrupt.set()

    with patch("gaia.audio.kokoro_tts.sd") as sd:
        stream = sd.OutputStream.return_value
        stream.write.side_effect = write
        tts.generate_speech_streaming(
            text, status_callback=status.append, interrupt_event=interrupt
        )

    # Without an interrupt even the last partial block must reach the speaker.
    expected = samples if stop_after is None else samples[: stop_after * block]
    np.testing.assert_array_equal(np.concatenate(written), expected)
    assert status == [True, False]
    stream.stop.assert_called_once()
    stream.close.assert_called_once()


@pytest.mark.parametrize("ending", [".", ""])
def test_interrupt_during_synthesis_prevents_later_requests(ending):
    interrupt = threading.Event()
    text = queue.Queue()
    text.put("One two. Three four. Five six" + ending)
    text.put("__END__")
    tts = KokoroTTS(client=MagicMock())
    tts.chunk_size = 2

    def synthesize(sentence, voice):
        interrupt.set()
        return np.ones(24, dtype=np.float32), TTS_SAMPLE_RATE

    tts.client.synthesize.side_effect = synthesize
    with patch("gaia.audio.kokoro_tts.sd") as sd:
        stream = sd.OutputStream.return_value
        tts.generate_speech_streaming(text, interrupt_event=interrupt)

    tts.client.synthesize.assert_called_once_with("One two.", voice=tts.voice_name)
    stream.write.assert_not_called()
    stream.close.assert_called_once()


def test_interrupt_while_waiting_discards_the_unfinished_sentence():
    interrupt = threading.Event()
    text = MagicMock()

    def get(timeout):
        if text.get.call_count == 1:
            return "Not finished"
        interrupt.set()
        return "__END__"

    text.get.side_effect = get
    tts = KokoroTTS(client=MagicMock())
    tts.generate_speech = MagicMock()
    with patch("gaia.audio.kokoro_tts.sd") as sd:
        stream = sd.OutputStream.return_value
        tts.generate_speech_streaming(text, interrupt_event=interrupt)

    tts.generate_speech.assert_not_called()
    stream.write.assert_not_called()
    stream.close.assert_called_once()


def test_interrupt_before_consumption_abandons_and_closes_the_stream():
    tts, text_queue = _tts_and_text()
    tts.generate_speech = MagicMock()
    interrupt = threading.Event()
    interrupt.set()
    stream = MagicMock()
    status = []

    with patch("gaia.audio.kokoro_tts.sd") as sd:
        sd.OutputStream.return_value = stream
        tts.generate_speech_streaming(
            text_queue, status_callback=status.append, interrupt_event=interrupt
        )

    tts.generate_speech.assert_not_called()
    stream.write.assert_not_called()
    stream.stop.assert_called_once()
    stream.close.assert_called_once()
    assert status == [False]


def test_interrupt_mid_stream_stops_synthesis_and_closes_the_stream():
    tts = KokoroTTS.__new__(KokoroTTS)
    tts.preprocess_text = lambda text: text
    interrupt = threading.Event()
    synthesized = []

    def generate(text, stream_callback, *, interrupt_event=None):
        assert interrupt_event is interrupt
        synthesized.append(text)
        # Set before enqueueing, so playback deterministically sees the
        # interrupt instead of racing to write this chunk first.
        interrupt.set()
        stream_callback(np.ones(24, dtype=np.float32))

    tts.generate_speech = generate
    text_queue = queue.Queue()
    text_queue.put("Hello.")
    text_queue.put(" More text follows.")
    stream = MagicMock()
    status = []

    with patch("gaia.audio.kokoro_tts.sd") as sd:
        sd.OutputStream.return_value = stream
        tts.generate_speech_streaming(
            text_queue, status_callback=status.append, interrupt_event=interrupt
        )

    assert synthesized == ["Hello."]
    stream.write.assert_not_called()
    stream.stop.assert_called_once()
    stream.close.assert_called_once()
    assert status == [False]


def test_interrupt_cuts_the_playing_chunk_and_skips_the_rest():
    client = MagicMock()
    interrupt = threading.Event()

    second_request = threading.Event()

    def synthesize(_text, voice):
        if client.synthesize.call_count > 1:
            second_request.set()
            assert interrupt.wait(5)
        return np.ones(TTS_SAMPLE_RATE * 5, dtype=np.float32), TTS_SAMPLE_RATE

    client.synthesize.side_effect = synthesize
    tts = KokoroTTS(client=client)
    tts.chunk_size = 2
    text_queue = queue.Queue()
    text_queue.put("One two. Three four. Five six. Seven eight.")
    text_queue.put("__END__")

    # Interrupt while the second request is in flight. If playback wins the
    # race, the earlier check would correctly skip that request altogether.
    def write(_audio):
        assert second_request.wait(5)
        interrupt.set()

    stream = MagicMock()
    stream.write.side_effect = write

    with patch("gaia.audio.kokoro_tts.sd") as sd:
        sd.OutputStream.return_value = stream
        tts.generate_speech_streaming(text_queue, interrupt_event=interrupt)

    assert sum(len(c.args[0]) for c in stream.write.call_args_list) <= (
        TTS_SAMPLE_RATE // 10
    )
    assert client.synthesize.call_count == 2


def test_speaker_open_failure_drains_the_producer_and_reports_not_speaking(capsys):
    tts, text_queue = _tts_and_text()
    tts.generate_speech = MagicMock()
    status = []

    with patch("gaia.audio.kokoro_tts.sd") as sd:
        sd.OutputStream.side_effect = OSError("no speaker")
        result = tts.generate_speech_streaming(
            text_queue, status_callback=status.append
        )

    assert result is None
    assert text_queue.empty(), "producer stays blocked on a queue nobody reads"
    assert status == [False]
    assert "Speaker unavailable" in capsys.readouterr().out
    tts.generate_speech.assert_not_called()


@pytest.mark.parametrize("stage", ["write", "stop", "close", "synthesis"])
def test_streaming_reports_output_and_synthesis_errors(stage):
    tts, text_queue = _tts_and_text()
    stream = MagicMock()
    if stage == "synthesis":
        tts.generate_speech = MagicMock(side_effect=OSError("synthesis failed"))
    else:
        getattr(stream, stage).side_effect = OSError(f"{stage} failed")
    with patch("gaia.audio.kokoro_tts.sd") as sd:
        sd.OutputStream.return_value = stream
        with pytest.raises((RuntimeError, OSError), match=f"{stage} failed"):
            tts.generate_speech_streaming(text_queue)
    stream.close.assert_called_once()
