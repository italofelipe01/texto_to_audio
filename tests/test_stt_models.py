import hashlib
import io

import pytest

from texto_to_audio.stt_models import ModelError, ModelFile, ModelSpec, ModelStore

CONTENT = {"config.json": b"{}", "model.bin": b"pesos" * 100}
SPEC = ModelSpec(
    key="mini",
    label="Mini",
    repo="exemplo/mini",
    revision="0123456789abcdef0123",
    license="MIT",
    files=tuple(
        ModelFile(name, len(data), hashlib.sha256(data).hexdigest())
        for name, data in CONTENT.items()
    ),
)


def store_for(settings, content=None, calls=None):
    content = content or CONTENT

    def fetch(url):
        if calls is not None:
            calls.append(url)
        return io.BytesIO(content[url.rsplit("/", 1)[1]])

    return ModelStore(settings, catalog={"mini": SPEC}, fetch=fetch)


def test_download_verifies_and_promotes(settings):
    calls = []
    store = store_for(settings, calls=calls)
    assert store.status("mini")[0] == "missing"
    path = store.download("mini")
    assert store.status("mini", full=True) == ("ok", "ok")
    assert (path / "manifest.json").is_file()
    assert all(f"/resolve/{SPEC.revision}/" in url for url in calls)
    store.download("mini")  # already complete: nothing is fetched again
    assert len(calls) == len(CONTENT)


def test_corrupted_download_is_not_installed(settings):
    store = store_for(settings, {**CONTENT, "model.bin": b"x" * 500})
    with pytest.raises(ModelError, match="integridade"):
        store.download("mini")
    assert store.status("mini")[0] == "missing"
    assert not list(store.root.glob(".tmp-*"))


def test_damaged_model_is_detected_and_repaired(settings):
    store = store_for(settings)
    path = store.download("mini")
    (path / "model.bin").write_bytes(b"curto")
    state, reason = store.status("mini")
    assert state == "incomplete" and "tta download-model mini" in reason
    # Same size, different bytes: only the full check notices.
    (path / "model.bin").write_bytes(b"x" * 500)
    assert store.status("mini")[0] == "ok"
    assert store.status("mini", full=True)[0] == "incomplete"
    store.download("mini")
    assert store.status("mini", full=True)[0] == "ok"


def test_unknown_model(settings):
    store = store_for(settings)
    assert store.status("grande")[0] == "unknown"
    with pytest.raises(ModelError):
        store.download("grande")
