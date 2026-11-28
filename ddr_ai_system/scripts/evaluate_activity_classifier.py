from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from ddr_ai.config import PROJECT_ROOT
from ddr_ai.db.models import Report
from ddr_ai.db.session import session_scope
from ddr_ai.nlp.activity_classifier import (
    DEFAULT_ACTIVITY_METADATA_PATH,
    build_training_dataset,
    load_activity_classifier,
    train_and_evaluate,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export the recorded grouped holdout evaluation.")
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data/processed/evaluations/activity_classifier.json",
    )
    parser.add_argument("--retrain-grouped", action="store_true",
                        help="Fit report- and well-grouped holdouts from the same snapshot in memory.")
    args = parser.parse_args()
    metadata = json.loads(DEFAULT_ACTIVITY_METADATA_PATH.read_text(encoding="utf-8"))
    classifier = load_activity_classifier()
    if classifier is None:
        raise SystemExit("The controlled activity artifact failed its hash/promotion contract.")
    result = {
        "evaluation_name": metadata["evaluation_name"],
        "timestamp": datetime.now(UTC).isoformat(),
        "git_sha": metadata["git_sha"],
        "parser_version": metadata["parser_version"],
        "model_version": metadata["model_version"],
        "data_fingerprint": metadata["data_fingerprint"],
        "sample_count": metadata["sample_count"],
        "parameters": metadata["parameters"],
        "actual_metrics": metadata["actual_metrics"],
        "limitations": metadata["limitations"],
        "artifact_sha256": metadata["artifact_sha256"],
        "promoted": metadata["promoted"],
    }
    if args.retrain_grouped:
        source = PROJECT_ROOT / "data/processed/ddr_ai.db"
        with session_scope(f"sqlite:///{source.as_posix()}") as session:
            dataset = build_training_dataset(session)
            wells_by_report = dict(session.execute(select(Report.id, Report.wellbore)).all())
        names = sorted({name for name in wells_by_report.values() if name})
        group_ids = {name: position for position, name in enumerate(names, start=1)}
        _, report_metrics = train_and_evaluate(dataset)
        well_groups = [group_ids.get(wells_by_report.get(report_id) or "", 0)
                       for report_id in dataset.report_groups]
        _, well_metrics = train_and_evaluate(dataset, holdout_groups=well_groups)
        result["retrained"] = {
            "data_fingerprint": dataset.fingerprint,
            "source_rows": dataset.source_rows,
            "deduplicated_rows": dataset.deduplicated_rows,
            "report_grouped": report_metrics,
            "well_grouped": well_metrics,
            "well_group_lookup": {group: well for well, group in group_ids.items()},
            "limitations": [
                "Both runs retain the original globally deduplicated dataset for comparison.",
                "Duplicate label resolution precedes the split. Near-duplicate language can cross folds.",
                "The well holdout measures transfer across the wells in one split of this corpus.",
            ],
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "promoted": result["promoted"]}, indent=2))


if __name__ == "__main__":
    main()
