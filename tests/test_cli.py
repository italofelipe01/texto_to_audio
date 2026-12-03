import json
import subprocess
import sys
from pathlib import Path

import pytest

from texto_to_audio import cli
from texto_to_audio.transcription import TranscriptionPipeline

from conftest import FakeRecognizer, make_media, needs_ffmpeg

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("TTA_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def test_help_and_version(capsys):
    assert cli.main([]) == 0
    assert "synth" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--version"])


def test_presets_command(capsys, env):
    assert cli.main(["presets"]) == 0
    out = capsys.readouterr().out
    assert "audiobook" in out and "podcast" in out


def test_doctor_json(capsys, env):
    code = cli.main(["doctor", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert {e["name"] for e in report["engines"]} >= {"edge", "gtts", "piper", "espeak"}
    assert code in (0, 1)


def test_doctor_with_windows_code_page(monkeypatch, env):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252:strict")
    proc = subprocess.run(
        [sys.executable, "-m", "texto_to_audio", "doctor"],
        capture_output=True,
        encoding="cp1252",
    )
    assert not proc.stderr
    assert "Motores de voz" in proc.stdout
    assert "[OK]" in proc.stdout or "[X]" in proc.stdout


def test_voices_json(capsys, env, fake_engine):
    assert cli.main(["voices", "--engine", "fake", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == "fake-voice"


@needs_ffmpeg
def test_synth_text_and_files(capsys, env, fake_engine):
    out = env / "saida"
    code = cli.main(
        [
            "synth",
            "-t",
            "Olá mundo.",
            "--engine",
            "fake",
            "-o",
            str(out),
            "--name",
            "teste",
            "--formats",
            "mp3,opus",
            "--no-waveform",
        ]
    )
    assert code == 0
    assert (out / "teste.mp3").exists() and (out / "teste.opus").exists()
    assert not (out / "teste.onda.png").exists()
    assert "Arquivos em" in capsys.readouterr().out

    doc1, doc2 = env / "um.md", env / "dois.txt"
    doc1.write_text("# Um\n\nPrimeiro.", encoding="utf-8")
    doc2.write_text("Segundo.", encoding="utf-8")
    assert (
        cli.main(
            [
                "synth",
                str(doc1),
                str(doc2),
                "--engine",
                "fake",
                "--preset",
                "rascunho",
                "-o",
                str(out / "lote"),
            ]
        )
        == 0
    )
    assert (out / "lote" / "um" / "um.mp3").exists()
    assert (out / "lote" / "dois" / "dois.mp3").exists()


def test_synth_missing_file_and_asset(env, fake_engine):
    assert cli.main(["synth", str(env / "nao-existe.txt"), "--engine", "fake"]) == 2
    with pytest.raises(SystemExit):
        cli.main(["synth", "-t", "x", "--music", str(env / "nada.mp3")])


@needs_ffmpeg
def test_legacy_launcher_still_works(env):
    # The legacy script can't see the test-only fake engine, so only check argument handling.
    proc = subprocess.run(
        [sys.executable, str(ROOT / "src" / "tts_converter.py"), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--no-play" in proc.stdout


def test_transcribe_argument_and_availability_errors(capsys, env):
    source = env / "a.wav"
    assert cli.main(["transcribe", str(source)]) == 2
    source.write_bytes(b"x")
    assert cli.main(["transcribe", str(env / "nota.txt")]) == 2
    assert cli.main(["transcribe", str(source), "--lang", "zz"]) == 2
    assert cli.main(["transcribe", str(source), "--formats", "pdf"]) == 2
    assert cli.main(["transcribe", str(source)]) == 1  # no model installed
    assert "[ERRO]" in capsys.readouterr().err


@needs_ffmpeg
def test_transcribe_with_fake_recognizer(capsys, env, monkeypatch):
    def fake(settings):
        return TranscriptionPipeline(settings, recognizer=FakeRecognizer(), isolate=False)

    monkeypatch.setattr(cli, "TranscriptionPipeline", fake)
    source = make_media(env / "reunião de hoje.wav")
    out = env / "saída"
    assert cli.main(["transcribe", str(source), "--formats", "txt,srt", "-o", str(out)]) == 0
    assert sorted(p.suffix for p in out.iterdir()) == [".srt", ".txt"]
    assert cli.main(["transcribe", str(source), "-o", str(out)]) == 1  # collision
    assert "já existe" in capsys.readouterr().err


def test_watch_stt_requires_opt_in_and_rejects_tts_options(capsys, env, monkeypatch):
    inbox = str(env / "entrada")
    assert cli.main(["watch", "--mode", "stt", inbox, "--once"]) == 1
    monkeypatch.setenv("TTA_STT_ENABLED", "true")
    assert cli.main(["watch", "--mode", "stt", inbox, "--once", "--rate", "10"]) == 2
    assert cli.main(["watch", "--mode", "stt", inbox, "--once", "--formats", "mp3"]) == 2
    assert cli.main(["watch", "--mode", "stt", inbox, "--once"]) == 0


def test_doctor_reports_transcription(capsys, env):
    cli.main(["doctor", "--json"])
    report = json.loads(capsys.readouterr().out)["stt"]
    assert report["enabled"] is False and report["model"]["state"] == "missing"
