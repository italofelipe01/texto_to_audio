"""End-to-end check with the real model, without network access.

Skipped unless ``TTA_TEST_REAL_MODEL=1``. It needs the ``stt`` and ``piper``
extras, the model (``tta download-model small``) and a Piper voice
(``tta download-voice pt_BR-faber-medium``) in ``TTA_DATA_DIR``.
"""

import json
import os
import socket
import subprocess

import pytest

from texto_to_audio.config import Settings
from texto_to_audio.engines import get_engine
from texto_to_audio.transcription import TranscriptionOptions, TranscriptionPipeline

from conftest import needs_ffmpeg

pytestmark = [
    needs_ffmpeg,
    pytest.mark.skipif(
        os.environ.get("TTA_TEST_REAL_MODEL") != "1", reason="defina TTA_TEST_REAL_MODEL=1"
    ),
]


def speak(settings, text, path):
    engine = get_engine("piper", settings)
    engine.synthesize(text, "pt_BR-faber-medium", path, 0)
    return path


def test_portuguese_speech_with_long_silences(tmp_path, monkeypatch):
    settings = Settings.from_env()
    settings.piper_auto_download = False
    settings.stt_timeout_seconds = 300
    first = speak(settings, "Bom dia. Vamos começar a reunião.", tmp_path / "um.wav")
    second = speak(settings, "O relatório será apresentado na sexta-feira.", tmp_path / "dois.wav")
    probe = TranscriptionPipeline(settings)
    first_length, second_length = probe.ff.duration(first), probe.ff.duration(second)

    # 7 s of silence, speech, 45 s of silence, speech.
    source = tmp_path / "reunião.wav"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        + ["-f", "lavfi", "-t", "7", "-i", "anullsrc=r=22050:cl=mono", "-i", str(first)]
        + ["-f", "lavfi", "-t", "45", "-i", "anullsrc=r=22050:cl=mono", "-i", str(second)]
        + ["-filter_complex", "[0:a][1:a][2:a][3:a]concat=n=4:v=0:a=1", str(source)],
        check=True,
    )

    # The recognizer runs in a child process, which also refuses to go online.
    for name in ("HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setattr(socket, "create_connection", _no_network)

    listen = tmp_path / "escuta.m4a"
    result = TranscriptionPipeline(settings).run(
        source, TranscriptionOptions(language="pt"), tmp_path / "out", listen_path=listen
    )
    segments = json.loads(result.path("json").read_text(encoding="utf-8"))["segments"]
    text = " ".join(s["text"] for s in segments).lower()
    assert "reunião" in text and "relatório" in text

    second_start = 7 + first_length + 45
    assert segments[0]["start"] == pytest.approx(7, abs=0.8)
    first_part = [s for s in segments if s["start"] < second_start - 5]
    assert first_part[-1]["end"] <= 7 + first_length + 0.8, "o fim não pode atravessar o silêncio"
    later = [s for s in segments if s not in first_part]
    assert later[0]["start"] == pytest.approx(second_start, abs=0.8)
    assert later[-1]["end"] <= second_start + second_length + 0.8
    total = second_start + second_length
    assert probe.ff.duration(listen) == pytest.approx(total, abs=0.2)


def _no_network(*_args, **_kwargs):
    raise AssertionError("a transcrição tentou acessar a rede")
