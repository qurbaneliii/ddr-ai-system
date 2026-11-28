"""Verify the checked-in corpus without opening the snapshot for writing."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> None:
    snapshot = DATA / "processed/ddr_ai.db"
    with (snapshot.parent / "input_inventory.csv").open(encoding="utf-8", newline="") as stream:
        inventory = {row["sha256"]: row for row in csv.DictReader(stream)}
    groups = {
        "physical_pdfs": list(DATA.rglob("*.pdf")),
        "physical_archives": list(DATA.rglob("*.zip")),
        "source_images": sorted((DATA / "demo_images/source").rglob("*.png")),
        "overlays": sorted((DATA / "demo_images/overlays").rglob("*.png")),
        "models": list((DATA / "models").glob("*.joblib")),
    }
    physical = {}
    hash_sets = {}
    for name, paths in groups.items():
        hashes = Counter(digest(path) for path in paths)
        hash_sets[name] = set(hashes)
        physical[name] = {
            "count": len(paths),
            "bytes": sum(path.stat().st_size for path in paths),
            "extra_files_with_identical_bytes": len(paths) - len(hashes),
            "sha256": {path.relative_to(DATA).as_posix(): digest(path) for path in paths},
        }
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as db:
        query = db.execute
        tables = query("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        dates = query(
            """SELECT min(period_end), max(period_end), count(distinct date(period_end)),
                      count(distinct wellbore), sum(period_end IS NULL), sum(wellbore IS NULL),
                      sum(period_end < spud_date), sum(excluded_from_default_trends)
               FROM reports"""
        ).fetchone()
        assert dates is not None
        sentinels = Counter(
            term
            for (page,) in query("SELECT raw_text FROM pages")
            for term in re.findall(r"(?<!\d)-999\.(?:99|9)(?!\d)", page)
        )
        result = {
            "snapshot_sha256": digest(snapshot),
            "sqlite": {
                "integrity": query("PRAGMA integrity_check").fetchone()[0],
                "quick_check": query("PRAGMA quick_check").fetchone()[0],
                "foreign_key_violations": len(query("PRAGMA foreign_key_check").fetchall()),
                "schema": query("SELECT version_num FROM alembic_version").fetchone()[0],
            },
            "rows_by_table": {name: query(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                              for (name,) in tables},
            "physical": physical,
            "inventory_distinct_hashes": len(inventory),
            "physical_images_matching_inventory": len(hash_sets["source_images"] & inventory.keys()),
            "source_metadata_by_kind": query(
                "SELECT asset_kind, count(*), sum(byte_size) FROM source_documents GROUP BY asset_kind"
            ).fetchall(),
            "dates": dict(zip(
                ["first", "last", "distinct_dates", "distinct_wellbores", "missing_date",
                 "missing_wellbore", "raw_before_spud", "excluded_from_trends"], dates, strict=True,
            )),
            "same_well_same_date_groups": query(
                """SELECT count(*) FROM (
                   SELECT 1 FROM reports WHERE period_end IS NOT NULL AND wellbore IS NOT NULL
                   GROUP BY wellbore, date(period_end) HAVING count(*) > 1)"""
            ).fetchone()[0],
            "before_spud_boundary": query(
                """SELECT s.file_name, julianday(spud_date) - julianday(period_end)
                   FROM reports r JOIN source_documents s on s.id = r.source_document_id
                   WHERE period_end < spud_date AND NOT excluded_from_default_trends"""
            ).fetchall(),
            "source_hash_duplicates": query(
                "SELECT count(*) - count(distinct sha256) FROM source_documents"
            ).fetchone()[0],
            "sentinels_in_stored_page_text": sentinels,
            "sentinels_in_normalized_numeric_fields": query(
                "SELECT count(*) FROM extracted_values WHERE normalized_number IN (-999.99, -999.9)"
            ).fetchone()[0],
            "extracted_value_coverage": dict(zip(
                ["rows", "page_present", "bbox_present", "raw_value_present",
                 "numeric_present", "raw_unit_present", "normalized_unit_present"],
                query(
                    """SELECT count(*), count(page_number),
                              sum(json_type(bbox_json) IN ('array', 'object') AND json(bbox_json) NOT IN ('{}', '[]')),
                              count(raw_value), count(normalized_number), count(unit_raw), count(unit_normalized)
                       FROM extracted_values"""
                ).fetchone(),
                strict=True,
            )),
            "unit_pairs_by_plot_type": query(
                "SELECT plot_type, x_unit, y_unit, unit_status, count(*) FROM plots GROUP BY 1,2,3,4"
            ).fetchall(),
            "identity_mappings_by_status": query(
                "SELECT mapping_status, count(*) FROM identity_mappings GROUP BY mapping_status"
            ).fetchall(),
            "candidate_counts": query("SELECT detector_type, count(*) FROM anomalies GROUP BY 1").fetchall(),
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
