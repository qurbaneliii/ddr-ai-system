from __future__ import annotations

import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import fitz
from sqlalchemy import func, select

import ddr_ai.services.processor as processor
from ddr_ai.config import PROJECT_ROOT, Settings
from ddr_ai.db.models import (
    Page,
    Plot,
    PlotPoint,
    Report,
    RetrievalChunk,
    SourceDocument,
    StoredAsset,
)
from ddr_ai.db.session import create_schema, session_scope
from ddr_ai.services.asset_storage import load_persisted_asset, render_stored_overlay
from ddr_ai.services.uploads import process_uploads


@dataclass
class Upload:
    name: str
    content: bytes

    @property
    def size(self) -> int:
        return len(self.content)

    def getbuffer(self) -> memoryview:
        return memoryview(self.content)


def pdf(text: str, *, encrypted: bool = False) -> bytes:
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), f"Daily Drilling Report\nOperations\n{text}")
        if encrypted:
            return document.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="fixture")
        return document.tobytes()


def setup(tmp_path: Path) -> tuple[str, Settings]:
    url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    create_schema(url)
    return url, Settings(database_url=url, _env_file=None)


def upload(files: list[Upload], url: str, settings: Settings) -> list[dict]:
    return process_uploads(
        files, database_url=url, settings=settings, archive_limit_mib=50,
        source_limit_mib=2, on_progress=lambda fraction: None,
    )


def test_same_filename_keeps_each_document_and_its_bytes(tmp_path: Path) -> None:
    url, settings = setup(tmp_path)
    first, second = pdf("First scope marker"), pdf("Second scope marker")
    result = upload([Upload("same.pdf", first), Upload("same.pdf", second),
                     Upload("renamed.pdf", first)], url, settings)
    assert [row["status"] for row in result] == ["complete", "complete", "skipped_unchanged"]
    with session_scope(url) as session:
        sources = session.scalars(select(SourceDocument).order_by(SourceDocument.id)).all()
        assert [source.file_name for source in sources] == ["same.pdf", "same.pdf"]
        assert [load_persisted_asset(session, source.id) for source in sources] == [first, second]


def test_rollback_of_parsed_rows_when_asset_write_fails_and_retry(tmp_path: Path, monkeypatch) -> None:
    url, settings = setup(tmp_path)
    path = tmp_path / "fixture.pdf"
    path.write_bytes(pdf("Rollback and retry marker"))

    def failing_store(*args, **kwargs):
        raise OSError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(processor, "persist_asset_record", failing_store)
        assert processor.process_file(path, database_url=url, settings=settings)["status"] == "failed"
    with session_scope(url) as session:
        for model in (Page, Report, RetrievalChunk, StoredAsset):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    assert processor.process_file(path, database_url=url, settings=settings)["status"] == "complete"
    with session_scope(url) as session:
        source = session.scalar(select(SourceDocument))
        assert source is not None
        assert source.error_message is None
        assert load_persisted_asset(session, source.id) == path.read_bytes()


def test_concurrent_duplicate_same_hash_has_one_source_record(tmp_path: Path) -> None:
    url, settings = setup(tmp_path)
    path = tmp_path / "duplicate.pdf"
    path.write_bytes(pdf("Concurrent upload marker"))
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(
            lambda _: processor.process_file(path, database_url=url, settings=settings), range(2)
        ))
    assert sorted(row["status"] for row in results) == ["complete", "skipped_unchanged"]
    with session_scope(url) as session:
        assert session.scalar(select(func.count()).select_from(Report)) == 1


def test_invalid_files_and_partial_archive_are_reported(tmp_path: Path) -> None:
    url, settings = setup(tmp_path)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("valid.pdf", pdf("Valid upload marker"))
        stream.writestr("wrong.pdf", b"Invalid PDF bytes")
    result = upload([
        Upload("invalid.zip", b"Invalid ZIP"), Upload("empty.pdf", b""),
        Upload("locked.pdf", pdf("Locked fixture", encrypted=True)),
        Upload("batch.zip", archive.getvalue()),
    ], url, settings)
    assert [row["status"] for row in result] == [
        "rejected_unsafe_archive", "rejected_size_limit", "rejected_invalid_file",
        "partial", "complete", "rejected_invalid_file",
    ]


def test_plot_uploaded_outside_data_root_has_downloadable_source_and_overlay(tmp_path: Path) -> None:
    url, settings = setup(tmp_path)
    sample = PROJECT_ROOT / "data/demo_images/source/profiles/Well_04_pressure_profile.png"
    source = sample.read_bytes()
    result = upload([Upload("modified_pressure_profile.png", source)], url, settings)
    assert result[0]["status"] == "complete"
    with session_scope(url) as session:
        plot = session.scalar(select(Plot))
        assert plot is not None and plot.unit_status == "unknown"
        points = list(session.scalars(select(PlotPoint)))
        assert len(points) == 10
        assert all(point.x_value is None and point.y_value is None for point in points)
        assert load_persisted_asset(session, plot.source_document_id) == source
        assert render_stored_overlay(source, plot, points).startswith(b"\x89PNG")
