"""Speech recognizer adapter and the child process that runs it.

The recognizer is a small picklable object. By default it runs in a ``spawn``
child process, so a slow native call can always be cancelled or timed out by
terminating the process, and the model memory is returned after every job.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import multiprocessing
import os
import signal
import threading
import time
import wave
from collections.abc import Iterator
from pathlib import Path

INSTALL_HINT = 'Instale o extra: python -m pip install -e ".[all,stt]"'
CANCEL_GRACE = 5.0
# A silence this long between two words always starts a new segment.
SPLIT_GAP = 2.0


class RecognitionError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RecognitionCancelled(RecognitionError):
    def __init__(self) -> None:
        super().__init__("cancelled", "Processamento cancelado.")


def split_on_gaps(segment, max_gap: float = SPLIT_GAP) -> Iterator[tuple[float, float, str]]:
    """``(start, end, text)`` from the word times, never spanning a long silence.

    Segment level times are unreliable after voice activity detection removes
    silence: an end may be mapped past the pause. Word times are mapped back one
    by one.
    """
    words = segment.words
    if not words:
        yield segment.start, segment.end, segment.text
        return
    first = 0
    for i in range(1, len(words) + 1):
        if i == len(words) or words[i].start - words[i - 1].end >= max_gap:
            piece = words[first:i]
            yield piece[0].start, piece[-1].end, "".join(w.word for w in piece)
            first = i


class FasterWhisperRecognizer:
    """faster-whisper (CTranslate2) on CPU, reading weights from a local directory."""

    name = "faster-whisper"
    compute_type = "int8"

    def __init__(self, model_dir: Path) -> None:
        self.model_dir = str(model_dir)
        self._model = None

    @staticmethod
    def check() -> tuple[bool, str]:
        if importlib.util.find_spec("faster_whisper") is None:
            return False, f"Pacote faster-whisper não instalado. {INSTALL_HINT}"
        return True, "ok"

    @staticmethod
    def version() -> str | None:
        try:
            return importlib.metadata.version("faster-whisper")
        except importlib.metadata.PackageNotFoundError:
            return None

    def load(self) -> None:
        # Never reach the network while recognizing: the weights are provisioned beforehand.
        os.environ["HF_HUB_OFFLINE"] = "1"
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RecognitionError(
                "package_missing", f"Não foi possível carregar o faster-whisper: {exc}"
            ) from exc
        self._model = WhisperModel(
            self.model_dir, device="cpu", compute_type=self.compute_type, local_files_only=True
        )

    def transcribe(
        self, wav_path: Path, language: str | None
    ) -> tuple[str | None, Iterator[tuple[float, float, str]]]:
        """``language=None`` means automatic detection. Segments are produced lazily."""
        import numpy as np

        with wave.open(str(wav_path), "rb") as wav:
            audio = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        audio = audio.astype(np.float32) / 32768.0
        if not audio.any():  # digital silence: nothing to detect or recognize
            return language, iter(())
        segments, info = self._model.transcribe(
            audio,
            language=language,
            task="transcribe",
            vad_filter=True,
            word_timestamps=True,
            condition_on_previous_text=False,
        )
        return info.language, (piece for segment in segments for piece in split_on_gaps(segment))


def _events(recognizer, wav_path: Path, language: str | None) -> Iterator[tuple]:
    yield ("loading",)
    recognizer.load()
    detected, segments = recognizer.transcribe(wav_path, language)
    yield ("language", detected)
    for start, end, text in segments:
        yield ("segment", float(start), float(end), str(text))


def _error_event(exc: BaseException) -> tuple:
    if isinstance(exc, RecognitionError):
        return ("error", exc.code, str(exc))
    if isinstance(exc, MemoryError):
        return ("error", "out_of_memory", "Memória insuficiente para o reconhecimento.")
    return ("error", "recognition_failed", f"Falha no reconhecimento ({type(exc).__name__}).")


def _child(recognizer, wav_path: str, language: str | None, conn, stop) -> None:
    # Ctrl+C reaches the whole console group; the parent decides how to stop us.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        for event in _events(recognizer, Path(wav_path), language):
            if stop.is_set():
                return
            conn.send(event)
        conn.send(("done",))
    except BaseException as exc:
        conn.send(_error_event(exc))
    finally:
        conn.close()


def _check_limits(cancel: threading.Event | None, deadline: float | None) -> None:
    if cancel is not None and cancel.is_set():
        raise RecognitionCancelled
    if deadline is not None and time.monotonic() > deadline:
        raise RecognitionError("timeout", "O processamento excedeu o tempo máximo.")


def recognize(
    recognizer,
    wav_path: Path,
    language: str | None,
    *,
    cancel: threading.Event | None = None,
    deadline: float | None = None,
    isolate: bool = True,
    grace: float = CANCEL_GRACE,
) -> Iterator[tuple]:
    """Yield ``("loading",)``, ``("language", code)`` and ``("segment", start, end, text)``."""
    if not isolate:
        try:
            for event in _events(recognizer, wav_path, language):
                _check_limits(cancel, deadline)
                yield event
        except RecognitionError:
            raise
        except Exception as exc:
            _, code, message = _error_event(exc)
            raise RecognitionError(code, message) from exc
        return

    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    stop = context.Event()
    process = context.Process(
        target=_child,
        args=(recognizer, str(wav_path), language, sender, stop),
        name="tta-stt",
        daemon=True,
    )
    process.start()
    sender.close()  # so that a dead child shows up as end of stream
    finished = False
    try:
        while True:
            _check_limits(cancel, deadline)
            if not receiver.poll(0.1):
                continue
            try:
                event = receiver.recv()
            except (EOFError, OSError):
                process.join(grace)
                raise RecognitionError(
                    "recognition_failed",
                    "O processo de reconhecimento terminou sem concluir "
                    f"(código {process.exitcode}).",
                ) from None
            if event[0] == "done":
                finished = True
                return
            if event[0] == "error":
                finished = True
                raise RecognitionError(event[1], event[2])
            yield event
    finally:
        # Ask first; after the grace period (none left on timeout) terminate the process.
        stop.set()
        timed_out = not finished and deadline is not None and time.monotonic() > deadline
        process.join(0.5 if timed_out else grace)
        if process.is_alive():
            process.terminate()
            process.join(grace)
        if process.is_alive():  # pragma: no cover - last resort
            process.kill()
            process.join()
        receiver.close()
