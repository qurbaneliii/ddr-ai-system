"""Time isolated local application operations with the committed sample snapshot."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def run_once() -> dict[str, Any]:
    started = time.perf_counter()
    import cv2
    import fitz
    from sqlalchemy import func, select
    from streamlit.testing.v1 import AppTest

    from ddr_ai.chat.service import answer_question
    from ddr_ai.config import Settings
    from ddr_ai.db.bootstrap import prepare_runtime_database
    from ddr_ai.db.models import Report
    from ddr_ai.db.session import create_schema, dispose_engine, session_scope
    from ddr_ai.nlp.providers import LexicalFallbackProvider
    from ddr_ai.plots.pressure_profile import digitize_pressure_profile
    from ddr_ai.services.processor import process_file

    import_seconds = time.perf_counter() - started
    cv2.setNumThreads(1)
    measurements: dict[str, Any] = {}
    seed_url = f"sqlite:///{(ROOT / 'data/processed/ddr_ai.db').as_posix()}"
    os.environ["LLM_PROVIDER"] = "lexical"
    os.environ["DDR_DATABASE_URL"] = seed_url

    with tempfile.TemporaryDirectory(prefix="ddr-benchmark-") as temp:
        scratch = Path(temp)
        stage = time.perf_counter()
        url = prepare_runtime_database(seed_url, cloud_runtime=True, runtime_dir=scratch)
        with session_scope(url) as session:
            assert session.scalar(select(func.count(Report.id))) == 1000
        measurements["database_open"] = time.perf_counter() - stage
        filters = select(Report.id).where(
            Report.wellbore == "15/9-F-14"
        ).order_by(Report.period_end.desc()).limit(75)
        stage = time.perf_counter()
        with session_scope(url) as session:
            assert len(list(session.scalars(filters))) == 75
        measurements["report_query"] = time.perf_counter() - stage
        for label in ("chat_cold_index", "chat_warm_index"):
            stage = time.perf_counter()
            with session_scope(url) as session:
                answer = answer_question(
                    session, "Which reports mention lost circulation during drilling operations?",
                    provider=LexicalFallbackProvider("Benchmark"),
                )
                assert answer.evidence
            measurements[label] = time.perf_counter() - stage
        path = scratch / "synthetic.pdf"
        with fitz.open() as document:
            page = document.new_page()
            page.insert_text((50, 80), "DAILY DRILLING REPORT\nOperations\nDocument processing benchmark.")
            document.save(path)
        write_url = f"sqlite:///{(scratch / 'uploads.db').as_posix()}"
        create_schema(write_url)
        settings = Settings(database_url=write_url, _env_file=None)
        stage = time.perf_counter()
        result = process_file(path, database_url=write_url, settings=settings)
        assert result["status"] == "complete", result
        measurements["native_pdf_processing"] = time.perf_counter() - stage
        stage = time.perf_counter()
        result = digitize_pressure_profile(ROOT / "data/demo_images/source/profiles/Well_04_pressure_profile.png")
        assert result["marker_count"] == 10
        measurements["plot_processing"] = time.perf_counter() - stage
        app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=60)
        stage = time.perf_counter()
        app.run()
        assert not app.exception
        measurements["overview_first_run"] = time.perf_counter() - stage
        for name in ("Report browser", "Activities", "Trends & anomalies", "Pressure plots",
                     "Identity mappings", "Upload & processing", "Chat", "Overview"):
            stage = time.perf_counter()
            app.sidebar.radio[0].set_value(name).run()
            assert not app.exception, (name, app.exception)
            measurements[f"page_{name}"] = time.perf_counter() - stage
        measurements["application_import"] = import_seconds
        measurements["process_peak_mib"] = _peak_memory_mib()
        dispose_engine(url)
        dispose_engine(write_url)
    return measurements


def _peak_memory_mib() -> float:
    if sys.platform != "win32":
        import resource

        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return value / (1024**2 if sys.platform == "darwin" else 1024)
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("page_faults", wintypes.DWORD),
            ("peak_rss", ctypes.c_size_t), ("rss", ctypes.c_size_t),
            *[(name, ctypes.c_size_t) for name in (
                "peak_paged_pool", "paged_pool", "peak_unpaged_pool", "unpaged_pool",
                "pagefile", "peak_pagefile",
            )],
        ]

    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    ctypes.windll.psapi.GetProcessMemoryInfo(
        wintypes.HANDLE(-1), ctypes.byref(counters), counters.size,
    )
    return float(counters.peak_rss) / 1024**2


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(run_once()))
        return
    if args.runs < 1:
        parser.error("--runs must be positive")
    rows = [
        json.loads(subprocess.check_output(
            [sys.executable, __file__, "--worker"], cwd=ROOT, text=True, encoding="utf-8",
        ).splitlines()[-1])
        for _ in range(args.runs)
    ]
    print(json.dumps({
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "report_count": 1000,
        "snapshot_bytes": (ROOT / "data/processed/ddr_ai.db").stat().st_size,
        "raw_runs": rows,
        "medians": {name: median(row[name] for row in rows) for name in rows[0]},
    }, indent=2))


if __name__ == "__main__":
    main()
