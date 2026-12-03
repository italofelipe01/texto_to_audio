"""Catalog and provisioning of speech recognition models.

Models are pinned to an immutable revision and verified file by file against the
SHA-256 manifest below. Downloading is an explicit step (``tta download-model``);
inference only ever reads the local directory.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import ssl
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .locks import FileLock

logger = logging.getLogger(__name__)

MANIFEST = "manifest.json"
CHUNK = 1024 * 1024


class ModelError(RuntimeError):
    """User-facing error (message in Portuguese)."""


@dataclass(frozen=True)
class ModelFile:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    key: str
    label: str
    repo: str
    revision: str
    license: str
    files: tuple[ModelFile, ...]

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def source(self) -> str:
        return f"https://huggingface.co/{self.repo}"

    def url(self, name: str) -> str:
        return f"{self.source}/resolve/{self.revision}/{name}"


CATALOG: dict[str, ModelSpec] = {
    "small": ModelSpec(
        key="small",
        label="Whisper small multilíngue (CTranslate2)",
        repo="Systran/faster-whisper-small",
        revision="536b0662742c02347bc0e980a01041f333bce120",
        license="MIT",
        files=(
            ModelFile(
                "config.json",
                2370,
                "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828",
            ),
            ModelFile(
                "model.bin",
                483_546_902,
                "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
            ),
            ModelFile(
                "tokenizer.json",
                2_203_239,
                "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
            ),
            ModelFile(
                "vocabulary.txt",
                459_861,
                "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
            ),
        ),
    ),
}


def _urlopen(url: str, settings: Settings):
    context = ssl.create_default_context()
    if settings.ca_bundle:
        context.load_verify_locations(cafile=str(settings.ca_bundle))
    handlers: list = [urllib.request.HTTPSHandler(context=context)]
    if settings.proxy:
        handlers.append(
            urllib.request.ProxyHandler({"http": settings.proxy, "https": settings.proxy})
        )
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, headers={"User-Agent": "texto-to-audio"})
    return opener.open(request, timeout=60)


class ModelStore:
    def __init__(
        self,
        settings: Settings,
        *,
        catalog: dict[str, ModelSpec] | None = None,
        fetch: Callable | None = None,
    ) -> None:
        self.settings = settings
        self.root = Path(settings.stt_models_dir)
        self.catalog = CATALOG if catalog is None else catalog
        self._fetch = fetch or (lambda url: _urlopen(url, settings))

    def spec(self, key: str) -> ModelSpec:
        try:
            return self.catalog[key]
        except KeyError:
            raise ModelError(
                f"Modelo desconhecido: {key!r}. Disponíveis: {', '.join(sorted(self.catalog))}."
            ) from None

    def path(self, key: str) -> Path:
        spec = self.spec(key)
        return self.root / f"{spec.key}-{spec.revision[:12]}"

    def status(self, key: str, *, full: bool = False) -> tuple[str, str]:
        """``(state, message)`` with state ``ok``, ``missing``, ``incomplete`` or ``unknown``.

        The cheap check compares sizes; ``full`` also hashes every file.
        """
        try:
            spec = self.spec(key)
        except ModelError as exc:
            return "unknown", str(exc)
        folder = self.path(key)
        action = f"Execute: tta download-model {key}"
        if not folder.is_dir():
            return "missing", f"Modelo '{key}' não instalado. {action}"
        broken = f"Modelo '{key}' incompleto ou corrompido. {action}"
        try:
            manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
            if manifest.get("revision") != spec.revision:
                return "incomplete", broken
            for item in spec.files:
                path = folder / item.name
                if path.stat().st_size != item.size:
                    return "incomplete", broken
                if full and _sha256(path) != item.sha256:
                    return "incomplete", broken
        except (OSError, ValueError, AttributeError):
            return "incomplete", broken
        return "ok", "ok"

    def download(self, key: str, progress: Callable[[float, str], None] | None = None) -> Path:
        spec = self.spec(key)
        target = self.path(key)
        self.root.mkdir(parents=True, exist_ok=True)
        with FileLock(self.root / f".{key}.lock"):
            if self.status(key, full=True)[0] == "ok":
                return target
            for leftover in self.root.glob(f".tmp-{key}-*"):
                shutil.rmtree(leftover, ignore_errors=True)
            staging = self.root / f".tmp-{key}-{uuid.uuid4().hex[:8]}"
            staging.mkdir()
            try:
                done = 0
                for item in spec.files:
                    done = self._download_file(spec, item, staging, done, progress)
                manifest = {
                    "model": spec.key,
                    "repo": spec.repo,
                    "revision": spec.revision,
                    "source": spec.source,
                    "license": spec.license,
                    "files": {f.name: {"size": f.size, "sha256": f.sha256} for f in spec.files},
                }
                (staging / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                shutil.rmtree(target, ignore_errors=True)
                staging.rename(target)
            except OSError as exc:
                raise ModelError(f"Falha ao baixar o modelo '{key}': {exc}") from exc
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        return target

    def _download_file(self, spec, item: ModelFile, folder: Path, done: int, progress) -> int:
        digest = hashlib.sha256()
        received = 0
        with self._fetch(spec.url(item.name)) as response, (folder / item.name).open("wb") as out:
            while chunk := response.read(CHUNK):
                received += len(chunk)
                if received > item.size:
                    break
                digest.update(chunk)
                out.write(chunk)
                if progress:
                    progress(min(1.0, (done + received) / spec.size), f"Baixando {item.name}")
        if received != item.size or digest.hexdigest() != item.sha256:
            raise ModelError(
                f"Falha de integridade em {item.name}: o conteúdo não confere com o manifesto."
            )
        return done + received


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
