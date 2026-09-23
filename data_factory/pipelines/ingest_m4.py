from __future__ import annotations

import argparse
import csv
import urllib.request
from pathlib import Path
from typing import Any

from data_factory.common import DATA_FACTORY_ROOT, load_dataset_plan, read_json, sha256_file, write_jsonl


SOURCE_MANIFEST = DATA_FACTORY_ROOT / "sources" / "trane_manifest.json"


def build_question_plan(plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m4"]
    rows: list[dict[str, Any]] = []
    number = 1
    for question_type, count in config["question_types"].items():
        for _ in range(count):
            rows.append(
                {
                    "question_id": f"M4-Q-{number:03d}",
                    "question_type": question_type,
                    "question": None,
                    "expected_document_ids": [],
                    "expected_pages_or_sections": [],
                    "required_answer_points": [],
                    "expected_status": (
                        "grounded"
                        if question_type.startswith("answerable")
                        else "insufficient_evidence"
                        if question_type == "insufficient_evidence"
                        else "blocked_input"
                    ),
                    "annotation_status": "pending_real_document_review",
                    "annotator": None,
                    "reviewer": None,
                    "notes": None,
                }
            )
            number += 1
    if len(rows) != config["target_questions"]:
        raise AssertionError("M4 question plan does not match configured target")
    return rows


def _download_document(url: str, destination: Path, max_bytes: int = 100 * 1024 * 1024) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "rtu-capstone-data-factory/1.0"})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as handle:
        written = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                raise ValueError(f"document exceeds {max_bytes} bytes: {destination.name}")
            handle.write(chunk)


def download_primary_documents(source_dir: Path) -> list[Path]:
    manifest = read_json(SOURCE_MANIFEST)
    downloaded: list[Path] = []
    for document in manifest["documents"]:
        if document["role"] != "primary" or not document["approved_for_poc"]:
            continue
        filename = Path(document["local_filename"])
        if filename.name != document["local_filename"]:
            raise ValueError(f"unsafe local_filename: {document['local_filename']}")
        destination = source_dir / filename
        if not destination.exists():
            _download_document(document["download_url"], destination)
        downloaded.append(destination)
    return downloaded


def ingest_documents(source_dir: Path, output_csv: Path) -> list[dict[str, Any]]:
    manifest = read_json(SOURCE_MANIFEST)
    policy = manifest["policy"]
    rows: list[dict[str, Any]] = []
    for document in manifest["documents"]:
        path = source_dir / document["local_filename"]
        status = "missing"
        digest = None
        size = None
        if path.exists():
            with path.open("rb") as handle:
                header = handle.read(5)
            if path.suffix.lower() == ".pdf" and header != b"%PDF-":
                raise ValueError(f"expected a PDF file: {path}")
            digest = sha256_file(path)
            size = path.stat().st_size
            status = "available_pending_license_review"
        rows.append(
            {
                "document_id": document["document_id"],
                "title": document["title"],
                "source_owner": document["source_owner"],
                "manual_id": document["manual_id"],
                "role": document["role"],
                "approved_for_poc": str(document["approved_for_poc"]).lower(),
                "download_url": document["download_url"] or "",
                "local_filename": document["local_filename"],
                "local_status": status,
                "sha256": digest or "",
                "bytes": size or "",
                "redistribution_policy": policy["redistribution"],
                "index_approved": "false",
            }
        )

    primary = [row for row in rows if row["role"] == "primary" and row["approved_for_poc"] == "true"]
    if not primary:
        raise ValueError("M4 source manifest must contain approved real primary documents")
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Download/hash approved real M4 source documents")
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--question-plan", type=Path)
    args = parser.parse_args()

    if args.download:
        downloaded = download_primary_documents(args.source_dir)
        print(f"Downloaded/verified {len(downloaded)} primary documents")
    rows = ingest_documents(args.source_dir, args.output)
    if args.question_plan:
        write_jsonl(args.question_plan, build_question_plan())
    available = sum(row["local_status"].startswith("available") for row in rows)
    print(f"M4 wrote {len(rows)} source rows; {available} local files are available")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
