"""Hands-free mode: watch a folder and convert every document dropped into it.

Layout::

    entrada/                 <- drop .txt/.md/.docx/.pdf/.epub/... here
    entrada/livro.json       <- (optional) options for livro.* e.g. {"preset": "audiobook"}
    entrada/processados/     <- sources moved here after success
    entrada/falhas/          <- sources + <name>.erro.txt on failure
    saida/livro/             <- generated audio, subtitles, video, report
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from pathlib import Path

from .locks import FileLock
from .pipeline import JobCancelled, Pipeline, PipelineError, slugify
from .presets import JobOptions
from .text import SUPPORTED_EXTENSIONS
from .transcription import (
    INPUT_EXTENSIONS,
    TranscriptionError,
    TranscriptionOptions,
    TranscriptionPipeline,
)

logger = logging.getLogger(__name__)

DONE_DIR = "processados"
FAILED_DIR = "falhas"
CLAIMED_DIR = "em-andamento"
ASSET_KEYS = ("music", "intro", "outro", "cover", "background")


def _sidecar_options(source: Path) -> tuple[dict, Path | None]:
    sidecar = source.with_suffix(".json")
    if not sidecar.exists():
        return {}, None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError(f"Arquivo de opções inválido ({sidecar.name}): {exc}") from exc
    if not isinstance(data, dict):
        raise PipelineError(f"{sidecar.name} deve conter um objeto JSON")
    for key in ASSET_KEYS:
        if data.get(key):
            asset = Path(data[key])
            data[key] = str(asset if asset.is_absolute() else source.parent / asset)
    return data, sidecar


def _move(path: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / f"{path.stem}-{int(time.time())}{path.suffix}"
    shutil.move(str(path), target)
    return target


def process_file(source: Path, output_root: Path, base: dict, pipeline: Pipeline) -> bool:
    inbox = source.parent
    sidecar = None
    try:
        extra, sidecar = _sidecar_options(source)
        options = JobOptions.from_dict({**base, **extra})
        output_dir = output_root / source.stem
        logger.info("Processando %s → %s", source.name, output_dir)
        result = pipeline.run(options=options, output_dir=output_dir, source=source)
        logger.info("Concluído: %s (%.1fs de áudio)", source.name, result.report["duration"])
        _move(source, inbox / DONE_DIR)
        if sidecar:
            _move(sidecar, inbox / DONE_DIR)
        return True
    except Exception as exc:  # keep watching whatever happens with one file
        logger.error("Falha em %s: %s", source.name, exc)
        failed = _move(source, inbox / FAILED_DIR)
        failed.with_name(failed.name + ".erro.txt").write_text(str(exc), encoding="utf-8")
        if sidecar and sidecar.exists():
            _move(sidecar, inbox / FAILED_DIR)
        return False


def watch(
    inbox: Path,
    output_root: Path,
    base_options: dict,
    pipeline: Pipeline,
    *,
    interval: float = 5.0,
    once: bool = False,
    stop: threading.Event | None = None,
) -> int:
    """Poll ``inbox`` and process new documents. Returns how many were processed."""
    inbox = Path(inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    output_root = Path(output_root)
    stop = stop or threading.Event()
    sizes: dict[Path, int] = {}
    processed = 0
    if not once:
        logger.info("Monitorando %s (Ctrl+C para sair). Saída em %s", inbox, output_root)
    while not stop.is_set():
        candidates = sorted(
            p for p in inbox.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        )
        for path in candidates:
            if stop.is_set():
                break
            size = path.stat().st_size
            stable = once or (sizes.get(path) == size and time.time() - path.stat().st_mtime > 1.5)
            sizes[path] = size
            if not stable:
                continue
            sizes.pop(path, None)
            process_file(path, output_root, base_options, pipeline)
            processed += 1
        if once:
            break
        stop.wait(interval)
    return processed


# --------------------------------------------------------------------------- #
# Transcription mode
# --------------------------------------------------------------------------- #
#
#   entrada-stt/                <- drop recordings here (+ optional <name>.json)
#   entrada-stt/em-andamento/   <- claimed while being processed
#   entrada-stt/processados/    <- originals after success
#   entrada-stt/falhas/         <- originals + <name>.erro.txt
#   saida-stt/<name>/           <- txt, srt, vtt, json


def _free_name(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix = Path(name).stem, Path(name).suffix
    count = 2
    while target.exists():
        target = folder / f"{stem}-{count}{suffix}"
        count += 1
    return target


def _recover_claims(inbox: Path) -> None:
    """Give back the files claimed by a run that stopped halfway."""
    claimed = inbox / CLAIMED_DIR
    if not claimed.is_dir():
        return
    for path in sorted(claimed.iterdir()):
        if path.is_file():
            logger.warning("Recuperando arquivo interrompido: %s", path.name)
            path.rename(_free_name(inbox, path.name))


def process_recording(
    source: Path,
    output_root: Path,
    base: dict,
    transcriber: TranscriptionPipeline,
    cancel: threading.Event | None = None,
) -> bool:
    """Claim, transcribe and archive one recording."""
    inbox = source.parent
    claimed_dir = inbox / CLAIMED_DIR
    claimed_dir.mkdir(exist_ok=True)
    sidecar = source.with_suffix(".json")
    claimed = _free_name(claimed_dir, source.name)
    source.rename(claimed)  # atomic claim
    claimed_sidecar = None
    if sidecar.is_file():
        claimed_sidecar = claimed.with_suffix(".json")
        sidecar.replace(claimed_sidecar)

    def archive(folder: Path) -> Path:
        target = _move(claimed, folder)
        if claimed_sidecar and claimed_sidecar.exists():
            _move(claimed_sidecar, folder)
        return target

    try:
        extra = {}
        if claimed_sidecar:
            extra = json.loads(claimed_sidecar.read_text(encoding="utf-8-sig"))
            if not isinstance(extra, dict):
                raise PipelineError(f"{sidecar.name} deve conter um objeto JSON")
        options = TranscriptionOptions.from_dict(
            {**base, **extra}, default_language=transcriber.default_language()
        )
        # Every run gets its own folder, including re-submissions of the same name.
        output_dir = _free_name(output_root, slugify(claimed.stem, default="transcricao"))
        logger.info("Transcrevendo %s → %s", claimed.name, output_dir)
        result = transcriber.run(claimed, options, output_dir, cancel=cancel)
    except JobCancelled:
        raise  # stays claimed; recovered on the next start
    except Exception as exc:  # keep watching whatever happens with one file
        code = getattr(exc, "code", type(exc).__name__)
        logger.error("Falha em %s: %s", claimed.name, code)
        failed = archive(inbox / FAILED_DIR)
        failed.with_name(failed.name + ".erro.txt").write_text(f"{code}: {exc}\n", encoding="utf-8")
        return False
    if not result.report["speech_detected"]:
        logger.info("%s: nenhuma fala detectada", claimed.name)
    archive(inbox / DONE_DIR)
    return True


def watch_transcriptions(
    inbox: Path,
    output_root: Path,
    base_options: dict,
    transcriber: TranscriptionPipeline,
    *,
    interval: float = 5.0,
    once: bool = False,
    stop: threading.Event | None = None,
) -> int:
    """Poll ``inbox`` for recordings. One instance per folder. Returns how many ran."""
    inbox, output_root = Path(inbox), Path(output_root)
    inbox.mkdir(parents=True, exist_ok=True)
    output_root.mkdir(parents=True, exist_ok=True)
    stop = stop or threading.Event()
    seen: dict[Path, tuple[int, float]] = {}
    processed = 0
    waiting_reason = None
    with FileLock(inbox / ".watch-stt.lock", blocking=False):
        _recover_claims(inbox)
        if not once:
            logger.info("Monitorando %s (Ctrl+C para sair). Saída em %s", inbox, output_root)
        while not stop.is_set():
            candidates = sorted(
                p for p in inbox.iterdir() if p.is_file() and p.suffix.lower() in INPUT_EXTENSIONS
            )
            for path in candidates:
                if stop.is_set():
                    break
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                signature = (stat.st_size, stat.st_mtime)
                stable = once or (seen.get(path) == signature and time.time() - stat.st_mtime > 1.5)
                seen[path] = signature
                if not stable:
                    continue
                # Without engine or model, leave the files where they are.
                available, code, reason = transcriber.availability()
                if not available:
                    if once:
                        raise TranscriptionError(code, reason)
                    if reason != waiting_reason:
                        logger.error("Transcrição indisponível: %s", reason)
                        waiting_reason = reason
                    break
                waiting_reason = None
                seen.pop(path, None)
                try:
                    process_recording(path, output_root, base_options, transcriber, stop)
                except JobCancelled:
                    break
                except OSError as exc:  # still being written or locked: try again later
                    logger.warning("Não foi possível processar %s: %s", path.name, exc.strerror)
                    continue
                processed += 1
            if once:
                break
            stop.wait(interval)
    return processed
