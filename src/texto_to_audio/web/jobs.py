"""Background job queue used by the web interface (persisted to disk).

Synthesis (``tts``) and transcription (``stt``) jobs share one lifecycle:
``queued → running → done/error/cancelled``. ``TTA_MAX_JOBS`` caps both;
transcriptions have their own lower cap and a bounded queue. A job only takes a
worker thread when it is eligible to run, so waiting transcriptions never hold
back a synthesis.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..config import Settings
from ..pipeline import JobCancelled, JobResult, Pipeline, PipelineError
from ..presets import JobOptions
from ..transcription import TranscriptionOptions, TranscriptionPipeline

logger = logging.getLogger(__name__)

TERMINAL = {"done", "error", "cancelled"}
JOB_ID_RE = re.compile(r"^[a-f0-9]{12}$")
# Markers inside a job folder, used to finish interrupted removals after a restart.
DELETED_MARK = ".excluido"
RECEIVING_MARK = ".recebendo"


class QueueFull(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    title: str | None = None
    status: str = "queued"
    progress: float = 0.0
    stage: str = "Na fila"
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    source_name: str | None = None
    text_preview: str | None = None
    options: dict = field(default_factory=dict)
    error: str | None = None
    files: dict[str, str] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    report: dict | None = None
    version: int = 0
    kind: str = "tts"  # records written before transcription existed have no kind
    error_code: str | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        if self.kind == "stt" and self.status == "done":
            data["transcript_url"] = f"/api/jobs/{self.id}/transcript"
            data["audio_url"] = f"/api/jobs/{self.id}/audio"
        return data

    def summary(self) -> dict:
        data = {k: v for k, v in self.to_dict().items() if k not in ("options", "report")}
        if self.report:
            data["duration"] = self.report.get("duration")
            if self.kind == "stt":
                data["speech_detected"] = self.report.get("speech_detected")
            else:
                data["voice"] = self.report.get("voice")
        return data


Runner = Callable[[threading.Event, Callable[[float, str], None]], JobResult]


class JobManager:
    def __init__(
        self,
        settings: Settings,
        pipeline: Pipeline,
        transcriber: TranscriptionPipeline | None = None,
    ) -> None:
        self.settings = settings
        self.pipeline = pipeline
        self.transcriber = transcriber or TranscriptionPipeline(settings, pipeline.ff)
        self.root = Path(settings.jobs_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.RLock()
        self._last_save: dict[str, float] = {}
        self._pending: list[tuple[Job, Runner]] = []
        self._active: dict[str, str] = {}  # job id -> kind
        self._reserved: set[str] = set()  # uploads still being received
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=settings.max_jobs, thread_name_prefix="tta-job"
        )
        self.load()
        self.cleanup()

    # -- paths ---------------------------------------------------------------- #

    def job_dir(self, job_id: str) -> Path:
        if not JOB_ID_RE.match(job_id):
            raise KeyError(job_id)
        return self.root / job_id

    def inputs_dir(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "entrada"

    def output_dir(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "saida"

    def transcript_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "transcricao.json"

    def listen_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "escuta.m4a"

    # -- persistence ------------------------------------------------------------ #

    def save(self, job: Job, *, force: bool = True) -> None:
        with self._lock:  # serialized with delete, so a removed folder is not recreated
            if job.id not in self.jobs:
                return
            now = time.monotonic()
            if not force and now - self._last_save.get(job.id, 0) < 1.0:
                return
            self._last_save[job.id] = now
            path = self.job_dir(job.id) / "job.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp{threading.get_ident()}")
            tmp.write_text(json.dumps(asdict(job), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)

    def load(self) -> None:
        for folder in self.root.iterdir():
            if not (folder.is_dir() and JOB_ID_RE.match(folder.name)):
                continue
            abandoned = (folder / RECEIVING_MARK).exists() and not (folder / "job.json").exists()
            if abandoned or (folder / DELETED_MARK).exists():
                shutil.rmtree(folder, ignore_errors=True)
        for path in self.root.glob("*/job.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                job = Job(**{k: v for k, v in data.items() if k in Job.__dataclass_fields__})
            except (OSError, json.JSONDecodeError, TypeError):
                continue
            self.jobs[job.id] = job
            interrupted = job.status not in TERMINAL
            if job.kind == "stt":
                self._collect_orphans(job.id, finished=job.status == "done")
            if interrupted:
                job.status = "error"
                job.error = "Interrompido: o servidor foi reiniciado durante o processamento."
                job.error_code = "interrupted"
                job.stage = "Interrompido"
                job.finished_at = _now()
                self.save(job)

    def _collect_orphans(self, job_id: str, *, finished: bool) -> None:
        """Drop the upload and temporary files an interrupted transcription left behind."""
        folder = self.job_dir(job_id)
        for leftover in folder.glob(".*.stt-*"):
            shutil.rmtree(leftover, ignore_errors=True)
        shutil.rmtree(self.inputs_dir(job_id), ignore_errors=True)
        if not finished:
            self._discard_results(job_id)

    def _discard_results(self, job_id: str) -> None:
        shutil.rmtree(self.output_dir(job_id), ignore_errors=True)
        for path in (self.listen_path(job_id), self.transcript_path(job_id)):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def cleanup(self) -> int:
        """Remove finished jobs older than ``TTA_JOB_TTL_DAYS`` (0 disables)."""
        if self.settings.job_ttl_days <= 0:
            return 0
        limit = datetime.now(UTC) - timedelta(days=self.settings.job_ttl_days)
        removed = 0
        for job in self.list():
            stamp = job.finished_at or job.created_at
            try:
                when = datetime.fromisoformat(stamp)
            except (TypeError, ValueError):
                continue
            if job.status in TERMINAL and when < limit:
                self.delete(job.id)
                removed += 1
        return removed

    # -- synthesis ---------------------------------------------------------------- #

    def create(self, *, title: str | None, source_name: str | None, text: str | None) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], title=title, source_name=source_name)
        if text:
            job.text_preview = text.strip()[:280]
        self.inputs_dir(job.id).mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.jobs[job.id] = job
        return job

    def submit(
        self, job: Job, options: JobOptions, *, text: str | None, source: Path | None
    ) -> Job:
        job.options = options.to_dict()
        job.title = job.title or options.title

        def run(cancel: threading.Event, progress) -> JobResult:
            return self.pipeline.run(
                options=options,
                output_dir=self.output_dir(job.id),
                text=text,
                source=source,
                progress=progress,
                cancel=cancel,
            )

        return self._enqueue(job, run)

    # -- transcription -------------------------------------------------------------- #

    @property
    def stt_capacity(self) -> int:
        running = min(self.settings.stt_max_jobs, self.settings.max_jobs)
        return running + self.settings.stt_queue_size

    def reserve_transcription(self) -> str:
        """Claim a queue place before receiving a possibly large upload."""
        with self._lock:
            busy = sum(1 for kind in self._active.values() if kind == "stt")
            busy += sum(1 for job, _ in self._pending if job.kind == "stt")
            if busy + len(self._reserved) >= self.stt_capacity:
                raise QueueFull
            job_id = uuid.uuid4().hex[:12]
            self._reserved.add(job_id)
        try:
            self.inputs_dir(job_id).mkdir(parents=True)
            (self.job_dir(job_id) / RECEIVING_MARK).touch()
        except OSError:
            self.release_transcription(job_id)
            raise
        return job_id

    def release_transcription(self, job_id: str) -> None:
        """Give the place back and drop the files of an upload that was not accepted."""
        with self._lock:
            if job_id not in self._reserved:
                return
            self._reserved.discard(job_id)
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)

    def submit_transcription(
        self, job_id: str, source: Path, options: TranscriptionOptions, *, source_name: str
    ) -> Job:
        stem = Path(source_name.replace("\\", "/")).stem[:200] or "transcricao"
        job = Job(id=job_id, kind="stt", title=stem, source_name=source_name[:255])
        job.options = options.to_dict()

        def run(cancel: threading.Event, progress) -> JobResult:
            try:
                result = self.transcriber.run(
                    source,
                    options,
                    self.output_dir(job_id),
                    progress,
                    cancel,
                    basename=stem,
                    canonical_path=self.transcript_path(job_id),
                    listen_path=self.listen_path(job_id),
                )
                result.report["title"] = stem
                return result
            except BaseException:
                self._discard_results(job_id)
                raise
            finally:
                # The upload is discarded as soon as processing ends, whatever the outcome.
                shutil.rmtree(self.inputs_dir(job_id), ignore_errors=True)

        with self._lock:
            self._reserved.discard(job_id)
            self.jobs[job_id] = job
        self._enqueue(job, run)
        with contextlib.suppress(OSError):
            (self.job_dir(job_id) / RECEIVING_MARK).unlink(missing_ok=True)
        return job

    # -- scheduling ----------------------------------------------------------------- #

    def _enqueue(self, job: Job, runner: Runner) -> Job:
        self._cancel[job.id] = threading.Event()
        self._update(job)
        with self._lock:
            self._pending.append((job, runner))
        self._dispatch()
        self.cleanup()
        return job

    def _dispatch(self) -> None:
        with self._lock:
            while not self._closed and len(self._active) < self.settings.max_jobs:
                transcribing = sum(1 for kind in self._active.values() if kind == "stt")
                index = next(
                    (
                        i
                        for i, (job, _) in enumerate(self._pending)
                        if job.kind != "stt" or transcribing < self.settings.stt_max_jobs
                    ),
                    None,
                )
                if index is None:
                    return
                job, runner = self._pending.pop(index)
                self._active[job.id] = job.kind
                self._executor.submit(self._execute, job, runner)

    def _execute(self, job: Job, runner: Runner) -> None:
        try:
            self._run(job, runner)
        finally:
            if job.kind == "stt":  # also covers a job cancelled before its runner started
                shutil.rmtree(self.inputs_dir(job.id), ignore_errors=True)
            with self._lock:
                self._active.pop(job.id, None)
                deleted = job.id not in self.jobs
            if deleted:  # nothing writes to the folder anymore
                shutil.rmtree(self.job_dir(job.id), ignore_errors=True)
            self._cancel.pop(job.id, None)
            self._dispatch()

    def _update(self, job: Job, *, force: bool = True, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(job, key, value)
            job.version += 1
            self.save(job, force=force)

    def _fail(self, job: Job, code: str | None, message: str) -> None:
        self._update(
            job,
            status="error",
            stage="Falhou",
            error=message,
            error_code=code,
            finished_at=_now(),
        )

    def _run(self, job: Job, runner: Runner) -> None:
        with self._lock:  # atomic with cancel(), which may be acting on this queued job
            cancel = self._cancel.get(job.id) or threading.Event()
            if cancel.is_set():
                self._update(job, status="cancelled", stage="Cancelado", finished_at=_now())
                return
            self._update(job, status="running", stage="Iniciando", started_at=_now())

        def progress(fraction: float, message: str) -> None:
            changed = message != job.stage
            self._update(
                job,
                force=fraction >= 1 or (job.kind == "stt" and changed),
                progress=round(fraction, 4),
                stage=message,
            )

        try:
            result = runner(cancel, progress)
        except JobCancelled:
            self._update(job, status="cancelled", stage="Cancelado", finished_at=_now())
            return
        except PipelineError as exc:
            code = getattr(exc, "code", None)
            if job.kind == "stt":
                logger.warning("Job %s falhou: %s", job.id, code)
            self._fail(job, code, str(exc))
            return
        except Exception as exc:  # pragma: no cover - unexpected bugs
            if job.kind == "stt":  # tracebacks could carry file content
                logger.error("Erro inesperado no job %s: %s", job.id, type(exc).__name__)
                self._fail(job, "internal_error", "Erro inesperado na transcrição.")
            else:
                logger.exception("Erro inesperado no job %s", job.id)
                self._fail(job, "internal_error", f"Erro inesperado: {exc}")
            return
        sizes = {}
        for kind, name in result.files.items():
            with contextlib.suppress(OSError):
                sizes[kind] = (result.output_dir / name).stat().st_size
        self._update(
            job,
            status="done",
            progress=1.0,
            stage="Concluído",
            files=result.files,
            sizes=sizes,
            report=result.report,
            title=result.report.get("title") or job.title,
            finished_at=_now(),
        )
        if job.kind == "stt":
            self._log_usage(job)

    def _log_usage(self, job: Job) -> None:
        wait = 0.0
        with contextlib.suppress(TypeError, ValueError):
            created = datetime.fromisoformat(job.created_at)
            wait = (datetime.fromisoformat(job.started_at) - created).total_seconds()
        used = 0
        with contextlib.suppress(OSError):
            used = sum(p.stat().st_size for p in self.job_dir(job.id).rglob("*") if p.is_file())
        report = job.report or {}
        logger.info(
            "Job %s stt: duração=%.1fs fila=%.0fs inferência=%.1fs espaço=%d bytes",
            job.id,
            report.get("duration", 0),
            wait,
            report.get("steps", {}).get("inferencia", 0),
            used,
        )

    # -- queries / actions ----------------------------------------------------------- #

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def list(self, kind: str | None = None) -> list[Job]:
        with self._lock:
            jobs = [j for j in self.jobs.values() if kind is None or j.kind == kind]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)

    def cancel(self, job_id: str) -> Job | None:
        """Request cancellation; a running job turns terminal once its writes stop."""
        with self._lock:
            job = self.jobs.get(job_id)
            if not job or job.status in TERMINAL:
                return job
            self._cancel.setdefault(job_id, threading.Event()).set()
            waiting = job_id not in self._active
            if waiting:
                self._pending = [item for item in self._pending if item[0].id != job_id]
            if job.status == "queued":
                self._update(job, status="cancelled", stage="Cancelado", finished_at=_now())
        if waiting and job.kind == "stt":
            shutil.rmtree(self.inputs_dir(job_id), ignore_errors=True)
        return job

    def delete(self, job_id: str) -> bool:
        with self._lock:
            if job_id not in self.jobs:
                return False
            self.cancel(job_id)
            self.jobs.pop(job_id)
            self._last_save.pop(job_id, None)
            folder = self.job_dir(job_id)
            with contextlib.suppress(OSError):
                (folder / DELETED_MARK).touch()
            running = job_id in self._active
        if not running:  # otherwise the worker removes it when it releases the files
            self._cancel.pop(job_id, None)
            shutil.rmtree(folder, ignore_errors=True)
        return True

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._pending.clear()
        for event in list(self._cancel.values()):
            event.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
