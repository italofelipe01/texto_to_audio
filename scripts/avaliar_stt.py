"""Mede a transcrição em gravações com referência humana (etapa de viabilidade).

Uso:
    python scripts/avaliar_stt.py pasta_de_amostras [--lang pt] [--json resultado.json]

A pasta contém, para cada gravação ``nome.<ext>``:
    nome.txt   transcrição humana (obrigatória)
    nome.srt   tempos anotados à mão (opcional, para medir o desvio dos inícios)

Mede taxa de erro de palavras (WER), razão processamento/duração, memória máxima
deste processo e desvio dos inícios. Use apenas gravações autorizadas.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import tempfile
import time
from pathlib import Path

from texto_to_audio.config import Settings
from texto_to_audio.transcription import (
    INPUT_EXTENSIONS,
    TranscriptionOptions,
    TranscriptionPipeline,
)


def words(text: str) -> list[str]:
    """Minúsculas e sem pontuação; os acentos contam como parte da palavra."""
    return re.findall(r"\w+(?:-\w+)*", text.lower())


def edit_distance(reference: list[str], hypothesis: list[str]) -> int:
    previous = list(range(len(hypothesis) + 1))
    for i, expected in enumerate(reference, 1):
        current = [i]
        for j, got in enumerate(hypothesis, 1):
            current.append(
                min(previous[j] + 1, current[-1] + 1, previous[j - 1] + (expected != got))
            )
        previous = current
    return previous[-1]


def srt_starts(path: Path) -> list[float]:
    pattern = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->")
    return [
        int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000
        for h, m, s, ms in pattern.findall(path.read_text(encoding="utf-8-sig"))
    ]


def peak_memory_mb() -> float:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t)
                for name in (
                    "peak",
                    "working",
                    "qpp",
                    "qp",
                    "qpnp",
                    "qnp",
                    "pagefile",
                    "peakpagefile",
                )
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(Counters),
            wintypes.DWORD,
        ]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel32.K32GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        return counters.peak / 1024 / 1024
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 1024 / 1024 if sys.platform == "darwin" else peak / 1024


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--lang", default="pt")
    parser.add_argument("--json", type=Path, help="grava o resultado completo neste arquivo")
    args = parser.parse_args()

    samples = [
        p
        for p in sorted(args.folder.iterdir())
        if p.suffix.lower() in INPUT_EXTENSIONS and p.with_suffix(".txt").is_file()
    ]
    if not samples:
        print("Nenhuma gravação com referência .txt encontrada.", file=sys.stderr)
        return 2

    # In process, so that the peak memory includes the model.
    pipeline = TranscriptionPipeline(Settings.from_env(), isolate=False)
    options = TranscriptionOptions.from_dict({"language": args.lang, "formats": ["json"]})
    rows, errors, total_words = [], 0, 0
    for sample in samples:
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            result = pipeline.run(sample, options, Path(tmp) / "out")
            elapsed = time.monotonic() - started
            segments = json.loads(result.path("json").read_text(encoding="utf-8"))["segments"]
        reference = words(sample.with_suffix(".txt").read_text(encoding="utf-8-sig"))
        distance = edit_distance(reference, words(" ".join(s["text"] for s in segments)))
        errors += distance
        total_words += len(reference)
        duration = result.report["duration"]
        row = {
            "file": sample.name,
            "duration": duration,
            "wer": round(distance / max(1, len(reference)), 4),
            "time_ratio": round(elapsed / duration, 3),
        }
        annotated = sample.with_suffix(".srt")
        if annotated.is_file() and segments:
            gaps = sorted(
                min(abs(s["start"] - expected) for s in segments)
                for expected in srt_starts(annotated)
            )
            if gaps:
                row["start_error_median"] = round(gaps[len(gaps) // 2], 3)
                row["start_error_max"] = round(gaps[-1], 3)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))

    report = pipeline.models.spec(pipeline.settings.stt_model)
    summary = {
        "wer": round(errors / max(1, total_words), 4),
        "peak_memory_mb": round(peak_memory_mb()),
        "model": pipeline.settings.stt_model,
        "revision": report.revision,
        "hardware": f"{platform.processor()} · {os.cpu_count()} CPUs · {platform.platform()}",
        "files": rows,
    }
    print(f"\nWER agregado: {summary['wer']:.1%} em {total_words} palavras")
    print(f"Memória máxima: {summary['peak_memory_mb']} MB")
    print(f"Modelo: {summary['model']} @ {summary['revision']}")
    print(f"Hardware: {summary['hardware']}")
    if args.json:
        args.json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
