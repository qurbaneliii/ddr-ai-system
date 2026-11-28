from __future__ import annotations

import logging
import re
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol

from ddr_ai.config import Settings
from ddr_ai.ingestion.safe_zip import UnsafeArchiveError, safe_extract_zip
from ddr_ai.services.processor import process_file

LOGGER = logging.getLogger(__name__)
MIB = 1024**2
MAX_SUBMISSION_FILES = 20
MAX_ARCHIVE_ENTRIES = 100
MAX_ARCHIVE_EXPANDED_MIB = 100


class UploadedFile(Protocol):
    name: str
    size: int

    def getbuffer(self) -> memoryview: ...


def _safe_name(name: str) -> str:
    base = Path(PureWindowsPath(name).name)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", base.stem).strip("._")[:115] or "upload"
    suffix = re.sub(r"[^.a-z0-9]+", "", base.suffix.casefold())[:10]
    return f"_{stem}{suffix}" if PureWindowsPath(stem).is_reserved() else f"{stem}{suffix}"


def process_uploads(
    uploaded: Sequence[UploadedFile],
    *,
    database_url: str,
    settings: Settings,
    archive_limit_mib: int,
    source_limit_mib: int,
    on_progress: Callable[[float], object],
) -> list[dict[str, Any]]:
    if len(uploaded) > MAX_SUBMISSION_FILES or sum(item.size for item in uploaded) > archive_limit_mib * MIB:
        return [{"status": "rejected_batch_limit", "error": "Submit fewer or smaller files."}]
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="ddr-upload-") as temporary:
        root = Path(temporary)
        for position, item in enumerate(uploaded, start=1):
            name = _safe_name(item.name)
            is_zip = Path(name).suffix == ".zip"
            limit = archive_limit_mib if is_zip else source_limit_mib
            directory = root / str(position)
            directory.mkdir()
            path = directory / name
            try:
                with item.getbuffer() as content:
                    if not 0 < len(content) <= limit * MIB:
                        results.append({"file": name, "status": "rejected_size_limit",
                                        "error": f"Select a nonempty file up to {limit} MiB."})
                        continue
                    path.write_bytes(content)
                candidates = [path]
                if is_zip:
                    target = directory / "members"
                    inspection = safe_extract_zip(
                        path,
                        target,
                        max_files=MAX_ARCHIVE_ENTRIES,
                        max_uncompressed_bytes=MAX_ARCHIVE_EXPANDED_MIB * MIB,
                        max_entry_bytes=source_limit_mib * MIB,
                        allow_nested_archives=False,
                    )
                    candidates = sorted(member for member in target.rglob("*") if member.is_file())
                    if not candidates or inspection.warnings:
                        raise UnsafeArchiveError("The archive contains unsupported files or is empty.")
                member_results = []
                for candidate in candidates:
                    try:
                        result = process_file(candidate, database_url=database_url,
                                              settings=settings, write_overlay=False)
                    except Exception as exc:
                        LOGGER.warning("Upload processing could not finish (%s)", type(exc).__name__)
                        result = {"status": "failed", "error": "Retry the file or contact the operator."}
                    result.pop("path", None)
                    label = f"{name} / {candidate.relative_to(target).as_posix()}" if is_zip else name
                    member_results.append({"file": label, **result})
                if is_zip:
                    succeeded = sum(result["status"] in {"complete", "skipped_unchanged"} for result in member_results)
                    status = (
                        "complete" if succeeded == len(member_results)
                        else "partial" if succeeded else "failed"
                    )
                    results.append({"file": name, "status": status,
                                    "details": f"{succeeded}/{len(member_results)} members available"})
                results.extend(member_results)
            except (UnsafeArchiveError, zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
                LOGGER.info("Archive rejected (%s)", type(exc).__name__)
                results.append({"file": name, "status": "rejected_unsafe_archive",
                                "error": "Check archive contents, encryption, format and limits."})
            except OSError:
                results.append({"file": name, "status": "failed",
                                "error": "Temporary file storage failed. Retry or contact the operator."})
            finally:
                on_progress(position / len(uploaded))
    return results
