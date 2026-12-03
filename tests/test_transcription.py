import json
import math
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from texto_to_audio.asr import split_on_gaps
from texto_to_audio.config import Settings
from texto_to_audio.pipeline import JobCancelled
from texto_to_audio.transcription import (
    LISTEN_CODEC,
    TranscriptionError,
    TranscriptionOptions,
    TranscriptionPipeline,
    add_segment,
    render,
)

from conftest import FakeRecognizer, make_media, needs_ffmpeg


def pipeline_for(settings, recognizer=None, *, isolate=False):
    return TranscriptionPipeline(
        settings, recognizer=recognizer or FakeRecognizer(), isolate=isolate
    )


def expect_error(code, pipeline, source, output_dir, options=None):
    with pytest.raises(TranscriptionError) as info:
        pipeline.run(source, options or TranscriptionOptions(), output_dir)
    assert info.value.code == code, str(info.value)
    assert not output_dir.exists()
    assert not list(output_dir.parent.glob(".*.stt-*")), "temporários não foram removidos"


# -- pure functions ------------------------------------------------------------ #


def test_options():
    options = TranscriptionOptions.from_dict({"language": "pt-BR", "formats": "srt, TXT,srt"})
    assert options.language == "pt" and options.formats == ("srt", "txt")
    assert TranscriptionOptions.from_dict({}, default_language="auto").language == "auto"
    for bad in ({"language": "xx"}, {"formats": ["pdf"]}, {"formats": 3}, {"model": "x"}):
        with pytest.raises(TranscriptionError):
            TranscriptionOptions.from_dict(bad)


def test_segments_are_clamped_ordered_and_finite():
    segments = []
    add_segment(segments, -0.5, 1.0, "  um\n texto ", 3.0)
    add_segment(segments, 0.5, 9.0, "passa do fim", 3.0)
    add_segment(segments, 0.1, 0.1, "fora de ordem e vazio de duração", 3.0)
    add_segment(segments, 3.2, 3.4, "depois do fim", 3.0)
    add_segment(segments, 1.0, 2.0, "   ", 3.0)
    assert len(segments) == 4 and segments[0].text == "um texto"
    assert [s.start for s in segments] == sorted(s.start for s in segments)
    assert all(0 <= s.start < s.end <= 3.0 for s in segments)
    for value in (math.nan, math.inf):
        with pytest.raises(TranscriptionError):
            add_segment(segments, 0.0, value, "x", 3.0)


def test_exporters_share_one_segment_list():
    segments = []
    add_segment(segments, 0.8, 3.6, "A < B & C --> D", 8.0)
    add_segment(segments, 7.0, 7.5, "Depois da pausa.", 8.0)
    document = {"segments": [s.to_dict() for s in segments]}
    srt = render("srt", segments, document)
    vtt = render("vtt", segments, document)
    assert "00:00:00,800 --> 00:00:03,600" in srt and "00:00:00.800 --> 00:00:03.600" in vtt
    assert "A < B & C → D" in srt and "A &lt; B &amp; C → D" in vtt
    assert render("txt", segments, document) == "A < B & C --> D\n\nDepois da pausa.\n"
    assert json.loads(render("json", segments, document)) == document
    assert render("txt", [], {}) == "" and render("vtt", [], {}).startswith("WEBVTT")


def test_long_pause_between_words_splits_a_segment():
    word = lambda s, e, w: SimpleNamespace(start=s, end=e, word=w)  # noqa: E731
    segment = SimpleNamespace(
        start=0.0,
        end=15.0,
        text="ignorado",
        words=[word(0.1, 0.4, " Bom"), word(0.5, 0.9, " dia."), word(14.0, 14.5, " Fim.")],
    )
    assert list(split_on_gaps(segment)) == [(0.1, 0.9, " Bom dia."), (14.0, 14.5, " Fim.")]
    plain = SimpleNamespace(start=1.0, end=2.0, text="sem palavras", words=None)
    assert list(split_on_gaps(plain)) == [(1.0, 2.0, "sem palavras")]


def test_invalid_settings_are_reported(monkeypatch):
    monkeypatch.setenv("TTA_STT_MAX_SECONDS", "-1")
    monkeypatch.setenv("TTA_STT_QUEUE_SIZE", "muitos")
    settings = Settings.from_env()
    assert settings.stt_max_seconds == 3600 and settings.stt_queue_size == 4
    assert len(settings.config_warnings) == 2
    assert settings.stt_enabled is False


# -- pipeline with real FFmpeg ------------------------------------------------- #


@needs_ffmpeg
@pytest.mark.parametrize(
    "name, extra",
    [
        ("a.wav", ()),
        ("a.mp3", ()),
        ("a.m4a", ()),
        ("a.flac", ()),
        ("a.ogg", ("-c:a", "libvorbis")),
        ("a.opus", ("-c:a", "libopus")),
        ("a.webm", ("-c:a", "libopus")),
        ("a.mp4", ("-c:a", "aac")),
    ],
)
def test_input_containers(settings, tmp_path, name, extra):
    source = make_media(tmp_path / name, 1.5, *extra)
    result = pipeline_for(settings).run(source, TranscriptionOptions(), tmp_path / "out")
    assert result.report["duration"] == pytest.approx(1.5, abs=0.15)
    assert set(result.files) == {"txt", "srt", "vtt", "json"}


@needs_ffmpeg
def test_outputs_canonical_and_listening_copy(settings, tmp_path):
    source = make_media(tmp_path / "reunião de março (1).wav", 2.0)
    canonical, listen = tmp_path / "canonico.json", tmp_path / "escuta.m4a"
    steps = []
    result = pipeline_for(settings).run(
        source,
        TranscriptionOptions(formats=("txt",)),
        tmp_path / "saída com espaço",
        lambda fraction, message: steps.append(fraction),
        canonical_path=canonical,
        listen_path=listen,
    )
    assert result.files == {"txt": "reuniao-de-marco-1.txt"}
    assert sorted(p.name for p in result.output_dir.iterdir()) == [result.files["txt"]]
    document = json.loads(canonical.read_text(encoding="utf-8"))
    assert document["schema_version"] == 1 and document["language"] == "pt"
    assert document["segments"] == [{"start": 0.2, "end": 0.9, "text": "Bom dia."}]
    assert pipeline_for(settings).ff.duration(listen) == pytest.approx(2.0, abs=0.1)
    assert steps == sorted(steps) and steps[-1] == 1.0
    assert result.report["speech_detected"] and result.report["model_revision"]
    assert not list(tmp_path.glob(".*.stt-*"))


def test_listening_copy_avoids_the_looping_aac_coder():
    # The hang needs real speech to reproduce (see test_stt_model.py).
    assert LISTEN_CODEC[LISTEN_CODEC.index("-aac_coder") + 1] == "fast"


@needs_ffmpeg
def test_silence_is_a_success(settings, tmp_path):
    source = make_media(tmp_path / "a.wav")
    result = pipeline_for(settings, FakeRecognizer(segments=())).run(
        source, TranscriptionOptions(language="auto"), tmp_path / "out"
    )
    assert result.report["speech_detected"] is False
    assert result.path("txt").read_text(encoding="utf-8") == ""
    assert json.loads(result.path("json").read_text(encoding="utf-8"))["language"] is None


@needs_ffmpeg
def test_default_audio_track_is_used(settings, tmp_path):
    source = tmp_path / "duas.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        + ["-f", "lavfi", "-i", "sine=d=1", "-f", "lavfi", "-i", "sine=d=3"]
        + ["-map", "0", "-map", "1", "-c:a", "aac"]
        + ["-disposition:a:0", "0", "-disposition:a:1", "default", str(source)],
        check=True,
    )
    result = pipeline_for(settings).run(source, TranscriptionOptions(), tmp_path / "out")
    assert result.report["audio_stream_index"] == 1
    assert result.report["duration"] == pytest.approx(3.0, abs=0.15)
    assert "2 faixas" in result.report["warnings"][0]


@needs_ffmpeg
def test_rejected_media(settings, tmp_path):
    video = tmp_path / "mudo.mp4"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi"]
        + ["-i", "color=s=64x64:d=1", str(video)],
        check=True,
    )
    pipeline = pipeline_for(settings)
    expect_error("no_audio", pipeline, video, tmp_path / "o1")

    good = make_media(tmp_path / "bom.m4a")
    truncated = tmp_path / "cortado.m4a"
    truncated.write_bytes(good.read_bytes()[:200])
    expect_error("unreadable_media", pipeline, truncated, tmp_path / "o2")

    playlist = tmp_path / "disfarce.mp3"
    playlist.write_text(f"#EXTM3U\n#EXTINF:1,\n{good}\n", encoding="utf-8")
    expect_error("unreadable_media", pipeline, playlist, tmp_path / "o3")

    text = tmp_path / "nota.txt"
    text.write_text("oi", encoding="utf-8")
    expect_error("unsupported_type", pipeline, text, tmp_path / "o4")


@needs_ffmpeg
def test_duration_limit(settings, tmp_path):
    settings.stt_max_seconds = 2
    declared = make_media(tmp_path / "longo.wav", 6.0)
    expect_error("too_long", pipeline_for(settings), declared, tmp_path / "o1")
    # A raw stream whose duration is unknown up front is still bounded while decoding.
    unknown = make_media(tmp_path / "ao-vivo.webm", 6.0, "-c:a", "libopus", "-live", "1")
    expect_error("too_long", pipeline_for(settings), unknown, tmp_path / "o2")


@needs_ffmpeg
def test_existing_output_is_not_overwritten(settings, tmp_path):
    source = make_media(tmp_path / "a.wav")
    target = tmp_path / "out"
    target.mkdir()
    pipeline_for(settings).run(source, TranscriptionOptions(), target)  # empty is fine
    with pytest.raises(TranscriptionError) as info:
        pipeline_for(settings).run(source, TranscriptionOptions(), target)
    assert info.value.code == "output_exists"


def test_missing_model_names_the_command(settings, tmp_path):
    pipeline = TranscriptionPipeline(settings)
    available, code, reason = pipeline.availability()
    assert not available
    assert code in ("model_missing", "package_missing", "ffmpeg_missing")
    if code == "model_missing":
        assert "tta download-model small" in reason
    assert pipeline.capabilities()["code"] == "disabled"


# -- child process ------------------------------------------------------------- #


@needs_ffmpeg
def test_child_process_returns_segments(settings, tmp_path):
    source = make_media(tmp_path / "a.wav")
    result = pipeline_for(settings, isolate=True).run(
        source, TranscriptionOptions(), tmp_path / "out"
    )
    assert result.path("txt").read_text(encoding="utf-8") == "Bom dia.\n"


@needs_ffmpeg
@pytest.mark.parametrize("behaviour", ["crash", "fail"])
def test_child_process_failures(settings, tmp_path, behaviour):
    source = make_media(tmp_path / "a.wav")
    pipeline = pipeline_for(settings, FakeRecognizer(behaviour=behaviour), isolate=True)
    with pytest.raises(TranscriptionError) as info:
        pipeline.run(source, TranscriptionOptions(), tmp_path / "out")
    assert info.value.code == "recognition_failed"
    assert "secreto" not in str(info.value)
    assert not (tmp_path / "out").exists()


@needs_ffmpeg
def test_cancel_terminates_a_stuck_recognizer(settings, tmp_path):
    source = make_media(tmp_path / "a.wav")
    pipeline = pipeline_for(settings, FakeRecognizer(behaviour="hang"), isolate=True)
    cancel = threading.Event()
    threading.Timer(1.5, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        pipeline.run(source, TranscriptionOptions(), tmp_path / "out", cancel=cancel)
    assert time.monotonic() - started < 30
    assert not (tmp_path / "out").exists() and not list(tmp_path.glob(".*.stt-*"))


@needs_ffmpeg
def test_timeout(settings, tmp_path):
    settings.stt_timeout_seconds = 2
    source = make_media(tmp_path / "a.wav")
    pipeline = pipeline_for(settings, FakeRecognizer(behaviour="hang"), isolate=True)
    expect_error("timeout", pipeline, source, tmp_path / "out")
