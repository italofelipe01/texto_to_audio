"""Audio to text: media inspection → 16 kHz PCM → recognition → TXT/SRT/VTT/JSON.

Every output is built from one list of segments, written to a staging directory
next to the destination and published only after everything succeeded. Logs carry
timings and error codes, never file contents or recognized text.
"""

from __future__ import annotations

import errno
import json
import logging
import math
import os
import shutil
import subprocess
import threading
import time
import uuid
import wave
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import __version__
from . import ffmpeg as fx
from .asr import FasterWhisperRecognizer, RecognitionCancelled, RecognitionError, recognize
from .config import Settings
from .pipeline import JobCancelled, JobResult, PipelineError, ProgressCallback, slugify
from .stt_models import ModelStore
from .subtitles import Cue, to_srt, to_vtt, wrap_cue

logger = logging.getLogger(__name__)

STT_SAMPLE_RATE = 16_000
SCHEMA_VERSION = 1
OUTPUT_FORMATS = ("txt", "srt", "vtt", "json")
INPUT_EXTENSIONS = (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".webm", ".mp4")
# Demuxers and protocols allowed for user media, so that a disguised playlist
# cannot pull in other resources.
_INPUT_GUARD = ["-protocol_whitelist", "file", "-format_whitelist", "wav,mp3,mov,flac,ogg,matroska"]
PARAGRAPH_GAP = 2.0
# Browser playback copy. The default AAC coder of FFmpeg 9.1 was seen looping forever on
# 16 kHz mono speech with long silences; the 'fast' coder has no iterative rate search.
LISTEN_CODEC = ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "64k", "-movflags", "+faststart"]

LANGUAGE_CODES = frozenset(  # noqa: SIM905
    "af am ar as az ba be bg bn bo br bs ca cs cy da de el en es et eu fa fi fo fr gl gu ha haw "  # noqa: SIM905
    "he hi hr ht hu hy id is it ja jw ka kk km kn ko la lb ln lo lt lv mg mi mk ml mn mr ms mt "
    "my ne nl nn no oc pa pl ps pt ro ru sa sd si sk sl sn so sq sr su sv sw ta te tg th tk tl "
    "tr tt uk ur uz vi yi yo zh yue".split()  # noqa: SIM905
)


class TranscriptionError(PipelineError):
    """User-facing error with a stable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def normalize_language(value: str) -> str:
    """``pt-BR`` → ``pt``; ``auto`` is kept."""
    code = str(value).strip().lower().replace("_", "-").split("-")[0]
    if code != "auto" and code not in LANGUAGE_CODES:
        raise TranscriptionError("invalid_options", f"Idioma não suportado: {value!r}.")
    return code


@dataclass(frozen=True)
class TranscriptionOptions:
    language: str = "pt"
    formats: tuple[str, ...] = OUTPUT_FORMATS

    @classmethod
    def from_dict(cls, data: dict, *, default_language: str = "pt") -> TranscriptionOptions:
        unknown = set(data) - {"language", "formats"}
        if unknown:
            raise TranscriptionError(
                "invalid_options", f"Opções desconhecidas: {', '.join(sorted(unknown))}."
            )
        language = normalize_language(data.get("language") or default_language)
        formats = data.get("formats") or OUTPUT_FORMATS
        if isinstance(formats, str):
            formats = formats.split(",")
        if not isinstance(formats, (list, tuple)):
            raise TranscriptionError("invalid_options", "'formats' deve ser uma lista.")
        chosen: list[str] = []
        for item in formats:
            name = str(item).strip().lower()
            if name not in OUTPUT_FORMATS:
                raise TranscriptionError(
                    "invalid_options",
                    f"Formato de saída inválido: {item!r}. Use: {', '.join(OUTPUT_FORMATS)}.",
                )
            if name not in chosen:
                chosen.append(name)
        return cls(language, tuple(chosen))

    def to_dict(self) -> dict:
        return {"language": self.language, "formats": list(self.formats)}


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str

    def to_dict(self) -> dict:
        return {"start": round(self.start, 3), "end": round(self.end, 3), "text": self.text}


@dataclass(frozen=True)
class MediaInfo:
    stream_index: int
    audio_streams: int


# --------------------------------------------------------------------------- #
# Segments and exporters
# --------------------------------------------------------------------------- #


def add_segment(
    segments: list[TranscriptSegment], start: float, end: float, text: str, duration: float
) -> None:
    """Validate a recognized segment, keeping times finite, ordered and inside the audio."""
    if not (math.isfinite(start) and math.isfinite(end)):
        raise TranscriptionError("invalid_timestamps", "O reconhecedor devolveu tempos inválidos.")
    text = " ".join(text.split())
    if not text:
        return
    previous = segments[-1].start if segments else 0.0
    # Recognizers may overshoot the end by a little: clamp instead of losing the text.
    start = min(max(start, previous, 0.0), max(0.0, duration - 0.01))
    end = min(max(end, start + 0.01), duration)
    segments.append(TranscriptSegment(start, end, text))


def to_text(segments: list[TranscriptSegment]) -> str:
    """Continuous reading; long pauses start a new paragraph."""
    parts: list[str] = []
    for i, segment in enumerate(segments):
        if i:
            parts.append("\n\n" if segment.start - segments[i - 1].end >= PARAGRAPH_GAP else " ")
        parts.append(segment.text)
    return "".join(parts) + "\n" if parts else ""


def _cues(segments: list[TranscriptSegment], *, escape_vtt: bool = False) -> list[Cue]:
    cues = []
    for segment in segments:
        text = wrap_cue(segment.text.replace("-->", "→"))
        if escape_vtt:
            text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        cues.append(Cue(segment.start, segment.end, text))
    return cues


def render(name: str, segments: list[TranscriptSegment], document: dict) -> str:
    if name == "txt":
        return to_text(segments)
    if name == "srt":
        return to_srt(_cues(segments))
    if name == "vtt":
        return to_vtt(_cues(segments, escape_vtt=True))
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #


class TranscriptionPipeline:
    def __init__(
        self,
        settings: Settings | None = None,
        ff: fx.FFmpeg | None = None,
        *,
        recognizer=None,
        isolate: bool = True,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.ff = ff or fx.FFmpeg(self.settings.ffmpeg_bin, self.settings.ffprobe_bin)
        self.models = ModelStore(self.settings)
        self._recognizer = recognizer  # injected by tests
        self.isolate = isolate

    # -- availability --------------------------------------------------------- #

    def availability(self) -> tuple[bool, str | None, str]:
        """``(available, code, message)``; does not load the weights."""
        if not self.ff.available():
            return (
                False,
                "ffmpeg_missing",
                "FFmpeg/ffprobe não encontrados. Instale o FFmpeg ou use o Docker.",
            )
        if self._recognizer is not None:
            return True, None, "ok"
        installed, reason = FasterWhisperRecognizer.check()
        if not installed:
            return False, "package_missing", reason
        state, reason = self.models.status(self.settings.stt_model)
        if state != "ok":
            return False, f"model_{state}", reason
        return True, None, "ok"

    def default_language(self) -> str:
        try:
            return normalize_language(self.settings.stt_language)
        except TranscriptionError:
            return "pt"

    def capabilities(self) -> dict:
        """What the web interface needs to know, including why it cannot transcribe."""
        available, code, reason = self.availability()
        if not self.settings.stt_enabled:
            available, code = False, "disabled"
            reason = "Transcrição desativada. Defina TTA_STT_ENABLED=true e reinicie o servidor."
        spec = self.models.catalog.get(self.settings.stt_model)
        return {
            "enabled": self.settings.stt_enabled,
            "available": available,
            "code": code,
            "reason": None if available else reason,
            "hint": None if available else _fix_hint(code, self.settings.stt_model),
            "languages": [
                {"code": "pt", "label": "Português"},
                {"code": "auto", "label": "Detectar automaticamente"},
            ],
            "default_language": self.default_language(),
            "extensions": list(INPUT_EXTENSIONS),
            "formats": list(OUTPUT_FORMATS),
            "limits": {
                "max_upload_mb": self.settings.max_upload_mb,
                "max_seconds": self.settings.stt_max_seconds,
                "queue_size": self.settings.stt_queue_size,
            },
            "model": {"id": self.settings.stt_model, "revision": spec.revision if spec else None},
        }

    def recognizer(self):
        if self._recognizer is not None:
            return self._recognizer
        return FasterWhisperRecognizer(self.models.path(self.settings.stt_model))

    # -- run -------------------------------------------------------------------- #

    def run(
        self,
        source: Path,
        options: TranscriptionOptions,
        output_dir: Path,
        progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
        *,
        basename: str | None = None,
        canonical_path: Path | None = None,
        listen_path: Path | None = None,
    ) -> JobResult:
        """Transcribe ``source`` into the (new or empty) directory ``output_dir``.

        ``canonical_path`` receives the JSON used by the web player even when JSON
        was not requested; ``listen_path`` receives a browser friendly copy of the
        recognized track, sharing its timeline.
        """
        started = time.monotonic()
        deadline = started + self.settings.stt_timeout_seconds
        timings: dict[str, float] = {}
        mark = [started]

        def step(fraction: float, message: str) -> None:
            if cancel is not None and cancel.is_set():
                raise JobCancelled("Processamento cancelado.")
            if progress:
                progress(min(1.0, max(0.0, fraction)), message)

        def lap(name: str) -> None:
            now = time.monotonic()
            timings[name] = round(now - mark[0], 2)
            mark[0] = now

        available, code, reason = self.availability()
        if not available:
            raise TranscriptionError(code, reason)
        source = Path(source).resolve()
        if not source.is_file():
            raise TranscriptionError("input_not_found", "Arquivo de entrada não encontrado.")
        if source.suffix.lower() not in INPUT_EXTENSIONS:
            raise TranscriptionError(
                "unsupported_type",
                f"Formato '{source.suffix}' não suportado. Use: {', '.join(INPUT_EXTENSIONS)}.",
            )
        output_dir = Path(output_dir).resolve()
        _ensure_free(output_dir)
        title = source.stem
        basename = slugify(basename or title, default="transcricao")

        work: Path | None = None
        try:
            output_dir.parent.mkdir(parents=True, exist_ok=True)
            # Not mkdtemp: its private permissions would stick to the published outputs.
            temporary = output_dir.parent / f".{output_dir.name}.stt-{uuid.uuid4().hex[:8]}"
            temporary.mkdir()
            work = temporary
            step(0.02, "Preparando o áudio")
            info = self._inspect(source)
            pcm = work / "audio.wav"
            duration = self._decode(source, info, pcm, cancel, deadline)
            listen = work / "escuta.m4a"
            if listen_path:
                self._ffmpeg(
                    ["-i", f"file:{pcm}", *LISTEN_CODEC, f"file:{listen}"], work, cancel, deadline
                )
            lap("decodificacao")

            step(0.08, "Carregando o modelo")
            language = None if options.language == "auto" else options.language
            detected = language
            segments: list[TranscriptSegment] = []
            recognizer = self.recognizer()
            events = recognize(
                recognizer, pcm, language, cancel=cancel, deadline=deadline, isolate=self.isolate
            )
            with closing(events):  # stops the child process however the loop ends
                for event in events:
                    if event[0] == "language":
                        detected = event[1] or detected
                        step(0.10, "Reconhecendo a fala")
                    elif event[0] == "segment":
                        add_segment(segments, event[1], event[2], event[3], duration)
                        step(0.10 + 0.82 * min(1.0, event[2] / duration), "Reconhecendo a fala")
            lap("inferencia")

            step(0.93, "Exportando")
            speech = bool(segments)
            if not speech and options.language == "auto":
                detected = None  # a language guessed from silence means nothing
            document = {
                "schema_version": SCHEMA_VERSION,
                "language": detected,
                "duration": round(duration, 3),
                "speech_detected": speech,
                "segments": [s.to_dict() for s in segments],
            }
            staging = work / "saida"
            staging.mkdir()
            files: dict[str, str] = {}
            for name in options.formats:
                files[name] = f"{basename}.{name}"
                content = render(name, segments, document)
                (staging / files[name]).write_text(content, encoding="utf-8", newline="\n")
            canonical = work / "transcricao.json"
            canonical.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            lap("exportacao")

            spec = self.models.catalog.get(self.settings.stt_model)
            warnings = []
            if info.audio_streams > 1:
                warnings.append(
                    f"O arquivo tem {info.audio_streams} faixas de áudio; foi usada a faixa de "
                    f"índice {info.stream_index}."
                )
            report = {
                "kind": "stt",
                "title": title,
                "basename": basename,
                "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "version": __version__,
                "engine": recognizer.name,
                "engine_version": recognizer.version(),
                "compute_type": recognizer.compute_type,
                "model": self.settings.stt_model,
                "model_revision": spec.revision if spec else None,
                "language_requested": options.language,
                "language": detected,
                "duration": round(duration, 3),
                "speech_detected": speech,
                "segments": len(segments),
                "audio_stream_index": info.stream_index,
                "audio_streams": info.audio_streams,
                "warnings": warnings,
                "ffmpeg": self.ff.version,
                "elapsed": round(time.monotonic() - started, 2),
                "steps": timings,
                "options": options.to_dict(),
            }

            step(0.97, "Publicando os arquivos")
            if listen_path:
                os.replace(listen, listen_path)
            if canonical_path:
                os.replace(canonical, canonical_path)
            _ensure_free(output_dir)
            if output_dir.exists():
                output_dir.rmdir()
            staging.rename(output_dir)
            if progress:
                progress(1.0, "Concluído")
            logger.info(
                "Transcrição concluída: duração=%.1fs inferência=%.1fs total=%.1fs",
                duration,
                timings["inferencia"],
                report["elapsed"],
            )
            return JobResult(output_dir, files, report)
        except RecognitionCancelled as exc:
            raise JobCancelled("Processamento cancelado.") from exc
        except RecognitionError as exc:
            raise TranscriptionError(exc.code, str(exc)) from exc
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise TranscriptionError("disk_full", "Disco cheio.") from exc
            raise TranscriptionError(
                "io_error", f"Falha de leitura ou escrita: {exc.strerror or exc}"
            ) from exc
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)

    # -- media ------------------------------------------------------------------ #

    def _inspect(self, source: Path) -> MediaInfo:
        command = [self.ff.ffprobe_bin, "-v", "error", *_INPUT_GUARD, "-print_format", "json"]
        command += ["-show_format", "-show_streams", f"file:{source}"]
        try:
            proc = subprocess.run(
                command, capture_output=True, encoding="utf-8", errors="replace", timeout=60
            )
            data = json.loads(proc.stdout or "{}") if proc.returncode == 0 else None
        except (subprocess.TimeoutExpired, ValueError):
            data = None
        if not data:
            raise TranscriptionError(
                "unreadable_media", "Não foi possível ler o arquivo: mídia inválida ou incompleta."
            )
        audio = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
        if not audio:
            raise TranscriptionError("no_audio", "O arquivo não tem faixa de áudio.")
        chosen = next((s for s in audio if s.get("disposition", {}).get("default")), audio[0])
        declared = _number(chosen.get("duration")) or _number(
            data.get("format", {}).get("duration")
        )
        if declared and declared > self.settings.stt_max_seconds + 1:
            raise self._too_long()
        return MediaInfo(int(chosen["index"]), len(audio))

    def _decode(
        self,
        source: Path,
        info: MediaInfo,
        dst: Path,
        cancel: threading.Event | None,
        deadline: float,
    ) -> float:
        limit = self.settings.stt_max_seconds
        self._ffmpeg(
            [*_INPUT_GUARD, "-i", f"file:{source}", "-map", f"0:{info.stream_index}"]
            # first_pts=0 keeps leading offsets and gaps as silence: timeline preserved.
            + ["-af", f"aresample={STT_SAMPLE_RATE}:async=1:first_pts=0", "-ac", "1"]
            + ["-ar", str(STT_SAMPLE_RATE), "-c:a", "pcm_s16le"]
            # Bounds the PCM even when the declared duration is missing or wrong.
            + ["-t", str(limit + 2), f"file:{dst}"],
            dst.parent,
            cancel,
            deadline,
        )
        try:
            with wave.open(str(dst), "rb") as wav:
                duration = wav.getnframes() / wav.getframerate()
        except (wave.Error, EOFError) as exc:
            raise TranscriptionError("decode_failed", "Falha ao decodificar o áudio.") from exc
        if duration > limit + 1:
            raise self._too_long()
        if duration <= 0:
            raise TranscriptionError(
                "unreadable_media", "O arquivo não contém áudio decodificável."
            )
        return duration

    def _too_long(self) -> TranscriptionError:
        return TranscriptionError(
            "too_long",
            f"Áudio longo demais. Limite: {self.settings.stt_max_seconds} segundos "
            "(TTA_STT_MAX_SECONDS).",
        )

    def _ffmpeg(
        self,
        args: list[str],
        work: Path,
        cancel: threading.Event | None,
        deadline: float,
    ) -> None:
        """Run FFmpeg, killing it on cancellation, timeout or interruption."""
        command = [self.ff.ffmpeg_bin, "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
        log = work / "ffmpeg.log"
        with log.open("wb") as stderr:
            try:
                process = subprocess.Popen(command + args, stdout=subprocess.DEVNULL, stderr=stderr)
            except FileNotFoundError as exc:
                raise TranscriptionError("ffmpeg_missing", "FFmpeg não encontrado.") from exc
            try:
                while process.poll() is None:
                    if cancel is not None and cancel.is_set():
                        raise JobCancelled("Processamento cancelado.")
                    if time.monotonic() > deadline:
                        raise TranscriptionError(
                            "timeout", "O processamento excedeu o tempo máximo."
                        )
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        if process.returncode != 0:
            if b"No space left" in log.read_bytes()[-4000:]:
                raise TranscriptionError("disk_full", "Disco cheio.")
            raise TranscriptionError("decode_failed", "Falha ao decodificar o áudio.")


def _fix_hint(code: str | None, model: str) -> str | None:
    """The command that solves an unavailability, for the environment of the server."""
    docker = Path("/.dockerenv").exists()
    if code == "disabled":
        if docker:
            return "No .env: WITH_STT=true e TTA_STT_ENABLED=true. Depois: docker compose up -d --build"
        if os.name == "nt":
            return "$env:TTA_STT_ENABLED = 'true'; tta serve"
        return "TTA_STT_ENABLED=true tta serve"
    if code == "package_missing":
        if docker:
            return "No .env: WITH_STT=true. Depois: docker compose up -d --build"
        return 'python -m pip install -e ".[all,stt]"'
    if code in ("model_missing", "model_incomplete"):
        prefix = "docker compose run --rm web " if docker else ""
        return f"{prefix}tta download-model {model}"
    if code == "ffmpeg_missing":
        if os.name == "nt":
            return "winget install --id Gyan.FFmpeg --exact (abra outro terminal depois)"
        return "sudo apt install ffmpeg (ou brew install ffmpeg)"
    return None


def _ensure_free(output_dir: Path) -> None:
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        raise TranscriptionError(
            "output_exists",
            f"O destino já existe e não está vazio: {output_dir}. Escolha outra pasta (-o).",
        )


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None
