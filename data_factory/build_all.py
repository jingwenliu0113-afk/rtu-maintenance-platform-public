from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from data_factory.common import (
    CONFIG_PATH,
    DATA_FACTORY_ROOT,
    load_dataset_plan,
    read_json,
    sha256_file,
    validate_release_id,
    write_json,
    write_jsonl,
)
from data_factory.generators.generate_m1 import build_m1_drafts
from data_factory.generators.generate_m2 import generate_m2_dataset
from data_factory.generators.generate_m5 import build_m5_scenarios
from data_factory.pipelines.ingest_m4 import build_question_plan, ingest_documents
from data_factory.validators.validate_release import validate_release


def _source_record(path: Path) -> dict[str, str]:
    return {
        "path": path.relative_to(DATA_FACTORY_ROOT).as_posix(),
        "sha256": sha256_file(path),
    }


def build_release(release_id: str, *, releases_root: Path | None = None) -> tuple[Path, dict[str, Any]]:
    release_id = validate_release_id(release_id)
    releases_root = releases_root or DATA_FACTORY_ROOT / "releases"
    release_dir = releases_root / release_id
    if release_dir.exists():
        raise FileExistsError(f"release already exists; choose a new ID: {release_dir}")

    plan = load_dataset_plan()
    for module in ("m1", "m2", "m3", "m4", "m5"):
        (release_dir / module).mkdir(parents=True, exist_ok=False)

    write_jsonl(release_dir / "m1" / "cases.jsonl", build_m1_drafts(plan))
    generate_m2_dataset(release_dir / "m2", plan)

    lbnl_path = DATA_FACTORY_ROOT / "sources" / "lbnl_manifest.json"
    lbnl = read_json(lbnl_path)
    write_json(
        release_dir / "m3" / "source_request.json",
        {
            "status": "pending_official_archive",
            "source_page": lbnl["source_page"],
            "download_url": lbnl["archive"]["download_url"],
            "expected_filename": lbnl["archive"]["expected_filename"],
            "required_labels": plan["modules"]["m3"]["required_labels"],
            "next_command": (
                "python -m data_factory.pipelines.prepare_m3 "
                f"--archive data_factory/work/m3/{lbnl['archive']['expected_filename']} "
                f"--output data_factory/releases/{release_id}/m3"
            ),
        },
    )

    write_jsonl(release_dir / "m4" / "question_plan.jsonl", build_question_plan(plan))
    ingest_documents(
        DATA_FACTORY_ROOT / "work" / "m4_sources",
        release_dir / "m4" / "document_manifest.csv",
    )
    write_jsonl(release_dir / "m5" / "scenarios.jsonl", build_m5_scenarios(plan))

    source_files = [
        CONFIG_PATH,
        lbnl_path,
        DATA_FACTORY_ROOT / "sources" / "trane_manifest.json",
    ]
    manifest = {
        "release_id": release_id,
        "status": "draft",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "plan_version": plan["version"],
        "sources": [_source_record(path) for path in source_files],
        "rules": plan["reporting_rules"],
    }
    write_json(release_dir / "release_manifest.json", manifest)

    report = validate_release(release_dir, mode="draft")
    write_json(release_dir / "validation_report.json", report)
    if report["errors"]:
        raise RuntimeError("generated draft failed structural validation: " + "; ".join(report["errors"]))
    return release_dir, report


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a complete draft data-factory release")
    parser.add_argument("--release-id", required=True)
    args = parser.parse_args()
    release_dir, report = build_release(args.release_id)
    print(
        json.dumps(
            {
                "release": str(release_dir),
                "valid_structure": report["valid_structure"],
                "warnings": report["warnings"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
