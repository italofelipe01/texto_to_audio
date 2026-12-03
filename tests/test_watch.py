import json

import pytest

from texto_to_audio.locks import FileLock, LockBusy
from texto_to_audio.pipeline import Pipeline
from texto_to_audio.transcription import TranscriptionError, TranscriptionPipeline
from texto_to_audio.watch import watch, watch_transcriptions

from conftest import FakeRecognizer, make_media, needs_ffmpeg

pytestmark = needs_ffmpeg


def test_watch_once_processes_and_moves_files(settings, fake_engine, tmp_path):
    inbox = tmp_path / "entrada"
    out = tmp_path / "saida"
    inbox.mkdir()
    (inbox / "capitulo.md").write_text("# Capítulo\n\nTexto do capítulo.", encoding="utf-8")
    (inbox / "capitulo.json").write_text(json.dumps({"formats": ["opus"], "title": "Meu título"}))
    (inbox / "quebrado.pdf").write_bytes(b"isto nao e pdf")
    (inbox / "ignorar.xyz").write_text("x")

    count = watch(
        inbox, out, {"engine": "fake", "preset": "rascunho"}, Pipeline(settings), once=True
    )

    assert count == 2
    assert (out / "capitulo" / "meu-titulo.opus").exists()
    assert (inbox / "processados" / "capitulo.md").exists()
    assert (inbox / "processados" / "capitulo.json").exists()
    assert (inbox / "falhas" / "quebrado.pdf").exists()
    assert "PDF" in (inbox / "falhas" / "quebrado.pdf.erro.txt").read_text(encoding="utf-8")
    assert (inbox / "ignorar.xyz").exists()


@needs_ffmpeg
def test_transcription_watcher(settings, tmp_path):
    inbox, out = tmp_path / "entrada-stt", tmp_path / "saida-stt"
    (inbox / "em-andamento").mkdir(parents=True)
    make_media(inbox / "em-andamento" / "retomada.wav")  # left behind by a crash
    make_media(inbox / "reunião.wav")
    (inbox / "reunião.json").write_text('{"formats": ["txt"]}', encoding="utf-8")
    (inbox / "quebrada.mp3").write_bytes(b"isto nao e audio")
    (out / "reuniao").mkdir(parents=True)
    (out / "reuniao" / "anterior.txt").write_text("não apagar", encoding="utf-8")
    transcriber = TranscriptionPipeline(settings, recognizer=FakeRecognizer(), isolate=False)

    assert watch_transcriptions(inbox, out, {}, transcriber, once=True) == 3

    assert [p.name for p in (out / "reuniao-2").iterdir()] == ["reuniao.txt"]
    assert (out / "reuniao" / "anterior.txt").exists()
    assert (out / "retomada" / "retomada.srt").exists()
    done = sorted(p.name for p in (inbox / "processados").iterdir())
    assert done == ["retomada.wav", "reunião.json", "reunião.wav"]
    reason = (inbox / "falhas" / "quebrada.mp3.erro.txt").read_text(encoding="utf-8")
    assert reason.startswith("unreadable_media:")
    assert not list((inbox / "em-andamento").iterdir())


def test_transcription_watcher_keeps_files_when_unavailable(settings, tmp_path):
    inbox = tmp_path / "entrada-stt"
    inbox.mkdir()
    (inbox / "a.wav").write_bytes(b"x")
    transcriber = TranscriptionPipeline(settings)  # no model installed
    with pytest.raises(TranscriptionError):
        watch_transcriptions(inbox, tmp_path / "out", {}, transcriber, once=True)
    assert (inbox / "a.wav").exists()


def test_one_transcription_watcher_per_folder(settings, tmp_path):
    inbox = tmp_path / "entrada-stt"
    with FileLock(inbox / ".watch-stt.lock", blocking=False), pytest.raises(LockBusy):
        watch_transcriptions(
            inbox, tmp_path / "out", {}, TranscriptionPipeline(settings), once=True
        )
