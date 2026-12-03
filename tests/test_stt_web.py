import asyncio
import io
import json
import time
import zipfile

import pytest

from conftest import FakeRecognizer, make_media, needs_ffmpeg

pytest.importorskip("fastapi")
pytest.importorskip("multipart")
from fastapi.testclient import TestClient  # noqa: E402

from texto_to_audio.pipeline import Pipeline  # noqa: E402
from texto_to_audio.transcription import TranscriptionPipeline  # noqa: E402
from texto_to_audio.web.app import create_app  # noqa: E402
from texto_to_audio.web.jobs import Job, JobManager  # noqa: E402


def make_app(settings, recognizer=None, *, isolate=False):
    transcriber = TranscriptionPipeline(
        settings, recognizer=recognizer or FakeRecognizer(), isolate=isolate
    )
    return create_app(settings, transcriber=transcriber)


@pytest.fixture
def stt_settings(settings):
    settings.stt_enabled = True
    return settings


@pytest.fixture
def client(stt_settings, fake_engine):
    with TestClient(make_app(stt_settings)) as test_client:
        yield test_client


@pytest.fixture
def wav(tmp_path):
    return make_media(tmp_path / "a.wav").read_bytes()


def send(client, content, name="reunião.wav", options=None):
    data = {"options": json.dumps(options)} if options is not None else {}
    return client.post("/api/transcriptions", data=data, files={"file": (name, content)})


def wait_for(client, job_id, *statuses, timeout=60):
    statuses = statuses or ("done", "error", "cancelled")
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job não chegou a {statuses}")


def wait_until(condition, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("condição não atingida")


def job_folders(settings):
    return [p for p in settings.jobs_dir.iterdir() if p.is_dir()]


@needs_ffmpeg
def test_transcription_lifecycle(client, stt_settings, wav):
    response = send(client, wav, options={"language": "pt-BR", "formats": ["txt"]})
    assert response.status_code == 202, response.text
    created = response.json()
    assert created["kind"] == "stt"
    job = wait_for(client, created["id"])
    assert job["status"] == "done", job["error"]
    assert job["options"] == {"language": "pt", "formats": ["txt"]}
    assert job["title"] == "reunião" and job["files"] == {"txt": "reuniao.txt"}

    document = client.get(job["transcript_url"]).json()
    assert document["segments"][0]["text"] == "Bom dia."
    ranged = client.get(job["audio_url"], headers={"Range": "bytes=0-99"})
    assert ranged.status_code == 206 and ranged.headers["content-type"] == "audio/mp4"

    # The listening copy and the canonical JSON are not deliverables.
    archive = client.get(f"/api/jobs/{job['id']}/zip")
    assert zipfile.ZipFile(io.BytesIO(archive.content)).namelist() == ["reuniao.txt"]
    assert client.get(f"/api/jobs/{job['id']}/files/transcricao.json").status_code == 404

    folder = stt_settings.jobs_dir / job["id"]
    assert not (folder / "entrada").exists(), "o upload deve ser descartado"
    assert not (folder / ".recebendo").exists()

    summary = client.get("/api/jobs", params={"kind": "stt"}).json()["jobs"][0]
    assert summary["kind"] == "stt" and summary["speech_detected"] is True
    assert "report" not in summary and "Bom dia" not in json.dumps(summary)
    assert client.get("/api/jobs", params={"kind": "tts"}).json()["jobs"] == []
    assert client.get("/api/jobs", params={"kind": "x"}).status_code == 422
    events = client.get(f"/api/jobs/{job['id']}/events").text
    assert '"kind": "stt"' in events and "Bom dia" not in events

    assert client.delete(f"/api/jobs/{job['id']}").status_code == 200
    assert client.get(job["audio_url"]).status_code == 404
    assert not folder.exists()


def test_unavailable_service(settings, fake_engine, stt_settings):
    stt_settings.stt_enabled = False
    with TestClient(make_app(stt_settings)) as client:
        caps = client.get("/api/capabilities").json()["stt"]
        assert caps["enabled"] is False and caps["code"] == "disabled" and caps["hint"]
        assert send(client, b"x").status_code == 503
        assert job_folders(stt_settings) == []

    stt_settings.stt_enabled = True
    with TestClient(create_app(stt_settings)) as client:  # real adapter, no model
        caps = client.get("/api/capabilities").json()["stt"]
        assert not caps["available"] and caps["reason"]
        assert send(client, b"x").status_code == 503
        assert client.get("/api/health").status_code == 200


@needs_ffmpeg
def test_rejected_requests_leave_nothing_behind(client, stt_settings, wav):
    stt_settings.max_upload_mb = 1
    assert send(client, b"x", "a.exe").status_code == 415
    assert send(client, wav, options={"language": "zz"}).status_code == 422
    assert send(client, wav, options=["txt"]).status_code == 422
    assert send(client, b"").status_code == 422
    assert client.post("/api/transcriptions", data={"options": "{}"}).status_code == 422
    assert client.post("/api/transcriptions", json={}).status_code == 422
    two = [("file", ("a.wav", wav)), ("file", ("b.wav", wav))]
    assert client.post("/api/transcriptions", files=two).status_code == 422
    # Over the limit: by declared size, and by bytes actually received.
    assert send(client, b"0" * (2 * 1024 * 1024)).status_code == 413
    assert send(client, b"0" * (1024 * 1024 + 1)).status_code == 413
    chunks = (b"0" * 65536 for _ in range(40))  # no Content-Length
    headers = {"content-type": "multipart/form-data; boundary=x"}
    head = b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\n'
    body = (part for source in ([head], chunks) for part in source)
    assert client.post("/api/transcriptions", content=body, headers=headers).status_code == 413
    assert job_folders(stt_settings) == []
    assert client.app.state.manager._reserved == set()


def test_interrupted_upload_is_cleaned(stt_settings, fake_engine):
    app = make_app(stt_settings)
    head = b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\nabc'
    messages = [{"type": "http.request", "body": head, "more_body": True}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def reply(_message):
        pass

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/transcriptions",
        "raw_path": b"/api/transcriptions",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"content-type", b"multipart/form-data; boundary=x")],
        "client": ("test", 1),
        "server": ("test", 80),
    }
    with pytest.raises(Exception):  # noqa: B017 - starlette raises ClientDisconnect
        asyncio.run(app(scope, receive, reply))
    assert job_folders(stt_settings) == []
    assert app.state.manager._reserved == set()
    app.state.manager.shutdown()


@needs_ffmpeg
def test_worker_errors_have_a_code(client, tmp_path):
    video = tmp_path / "mudo.mp4"
    import subprocess

    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi"]
        + ["-i", "color=s=64x64:d=1", str(video)],
        check=True,
    )
    response = send(client, video.read_bytes(), "mudo.mp4")
    assert response.status_code == 202
    job = wait_for(client, response.json()["id"])
    assert job["status"] == "error" and job["error_code"] == "no_audio" and job["error"]
    assert '"error_code": "no_audio"' in client.get(f"/api/jobs/{job['id']}/events").text
    assert client.get(f"/api/jobs/{job['id']}/transcript").status_code == 404


@needs_ffmpeg
def test_queue_limits_and_cancellation(stt_settings, fake_engine, wav):
    stt_settings.stt_queue_size = 1
    app = make_app(stt_settings, FakeRecognizer(behaviour="hang"), isolate=True)
    with TestClient(app) as client:
        running = send(client, wav).json()["id"]
        wait_for(client, running, "running")
        waiting = send(client, wav).json()["id"]
        full = send(client, wav)
        assert full.status_code == 429 and full.headers["retry-after"]
        assert len(job_folders(stt_settings)) == 2
        assert client.get(f"/api/jobs/{running}/transcript").status_code == 409
        assert client.get(f"/api/jobs/{running}/zip").status_code == 409

        # A waiting transcription does not hold back a synthesis.
        tts = client.post(
            "/api/jobs",
            data={"text": "Olá.", "options": '{"engine": "fake", "waveform": false}'},
        ).json()["id"]
        assert wait_for(client, tts)["status"] == "done"
        assert client.get(f"/api/jobs/{waiting}").json()["status"] == "queued"

        assert client.post(f"/api/jobs/{waiting}/cancel").json()["status"] == "cancelled"
        assert not (stt_settings.jobs_dir / waiting / "entrada").exists()
        client.post(f"/api/jobs/{running}/cancel")
        assert wait_for(client, running)["status"] == "cancelled"
        folder = stt_settings.jobs_dir / running
        wait_until(lambda: not (folder / "entrada").exists())
        assert not (folder / "saida").exists() and not list(folder.glob(".*.stt-*"))


@needs_ffmpeg
def test_delete_while_running(stt_settings, fake_engine, wav):
    app = make_app(stt_settings, FakeRecognizer(behaviour="hang"), isolate=True)
    with TestClient(app) as client:
        job_id = send(client, wav).json()["id"]
        wait_for(client, job_id, "running")
        assert client.delete(f"/api/jobs/{job_id}").status_code == 200
        assert client.get(f"/api/jobs/{job_id}").status_code == 404
        wait_until(lambda: not (stt_settings.jobs_dir / job_id).exists())
        wait_until(lambda: not app.state.manager._active)


def test_restart_and_legacy_records(stt_settings):
    root = stt_settings.jobs_dir

    def write(job_id, record, *files):
        folder = root / job_id
        folder.mkdir(parents=True)
        for name in files:
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(b"x")
        if record is not None:
            (folder / "job.json").write_text(json.dumps(record), encoding="utf-8")
        return folder

    old = {"id": "a" * 12, "status": "done", "files": {"mp3": "a.mp3"}}
    old["created_at"] = old["finished_at"] = "2999-01-01T00:00:00+00:00"
    write("a" * 12, old, "saida/a.mp3")
    broken = write(
        "b" * 12,
        {"id": "b" * 12, "kind": "stt", "status": "running"},
        "entrada/gravacao.wav",
        ".saida.stt-xyz/audio.wav",
        "escuta.m4a",
    )
    deleted = write("c" * 12, {"id": "c" * 12, "status": "done"}, ".excluido")
    upload = write("d" * 12, None, ".recebendo", "entrada/gravacao.wav")

    with TestClient(create_app(stt_settings)) as client:
        job = client.get(f"/api/jobs/{'a' * 12}").json()
        assert job["kind"] == "tts" and "transcript_url" not in job
        assert client.get(f"/api/jobs/{'a' * 12}/files/a.mp3").content == b"x"
        assert client.get(f"/api/jobs/{'a' * 12}/transcript").status_code == 404
        interrupted = client.get(f"/api/jobs/{'b' * 12}").json()
        assert interrupted["status"] == "error" and interrupted["error_code"] == "interrupted"
    assert sorted(p.name for p in broken.iterdir()) == ["job.json"]
    assert not deleted.exists() and not upload.exists()


def test_retention_applies_to_transcriptions(stt_settings):
    manager = JobManager(stt_settings, Pipeline(stt_settings))
    job = Job(id="e" * 12, kind="stt", status="done", finished_at="2000-01-01T00:00:00+00:00")
    manager.jobs[job.id] = job
    manager.save(job)
    manager.listen_path(job.id).write_bytes(b"x")
    assert manager.cleanup() == 1
    assert not manager.job_dir(job.id).exists()
    manager.shutdown()
