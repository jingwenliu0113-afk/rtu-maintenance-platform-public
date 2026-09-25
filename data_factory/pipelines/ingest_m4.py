from __future__ import annotations

import argparse
import csv
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from data_factory.common import DATA_FACTORY_ROOT, load_dataset_plan, read_json, sha256_file, write_jsonl


SOURCE_MANIFEST = DATA_FACTORY_ROOT / "sources" / "trane_manifest.json"


def _holdout_counts(question_types: dict[str, int], holdout_total: int) -> dict[str, int]:
    """
    各題型依比例分配鎖定測試名額（最大餘數法），加總剛好等於 holdout_total。

    docs/04 第 5 節：至少 20 題 locked test，各題型都要有代表，不能全是同一種。
    """
    total = sum(question_types.values())
    raw = {name: count * holdout_total / total for name, count in question_types.items()}
    counts = {name: int(value) for name, value in raw.items()}
    remaining = holdout_total - sum(counts.values())
    for name in sorted(raw, key=lambda n: raw[n] - counts[n], reverse=True)[:remaining]:
        counts[name] += 1
    return counts


def build_question_plan(plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m4"]
    holdout_by_type = _holdout_counts(config["question_types"], config["splits"]["holdout"])
    rows: list[dict[str, Any]] = []
    number = 1
    for question_type, count in config["question_types"].items():
        for position in range(count):
            # 每個題型的最後幾格是鎖定測試（holdout），由組長保管與執行正式評分
            split = "holdout" if position >= count - holdout_by_type[question_type] else "development"
            rows.append(
                {
                    "question_id": f"M4-Q-{number:03d}",
                    "question_type": question_type,
                    "split": split,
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


# 人工維護的欄位：重跑程式不會覆蓋。docs/04 第 3 節要求每份文件記錄版本／日期、頁數與授權。
#   document_version：owner 從文件封面填（來源清冊有寫的會先帶入）
#   page_count：      owner 看 PDF 頁數填
#   license_review：  owner 確認授權後填，例如 "ok: Trane 公開 E-Library，僅本機使用"
#   index_approved：  組長確認授權與內容後改成 true，才可以建索引
# 檔案內容一變（sha256 不同），license_review 與 index_approved 會自動清掉，要重新確認。
HUMAN_FIELDS = ("document_version", "page_count", "license_review", "index_approved")


def _read_previous_manifest(output_csv: Path) -> dict[str, dict[str, str]]:
    if not output_csv.is_file():
        return {}
    with output_csv.open("r", encoding="utf-8", newline="") as handle:
        return {row["document_id"]: row for row in csv.DictReader(handle)}


def ingest_documents(source_dir: Path, output_csv: Path) -> list[dict[str, Any]]:
    manifest = read_json(SOURCE_MANIFEST)
    policy = manifest["policy"]
    previous = _read_previous_manifest(output_csv)
    rows: list[dict[str, Any]] = []
    for document in manifest["documents"]:
        path = source_dir / document["local_filename"]
        status = "missing"
        digest = None
        size = None
        downloaded_at = ""
        if path.exists():
            with path.open("rb") as handle:
                header = handle.read(5)
            if path.suffix.lower() == ".pdf" and header != b"%PDF-":
                raise ValueError(f"expected a PDF file: {path}")
            digest = sha256_file(path)
            size = path.stat().st_size
            downloaded_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date().isoformat()
            status = "available_pending_license_review"

        old = previous.get(document["document_id"], {})
        human = {field: old.get(field, "") for field in HUMAN_FIELDS}
        human["document_version"] = human["document_version"] or (document.get("document_version") or "")
        if old.get("sha256") and digest and old["sha256"] != digest:
            human["license_review"] = ""        # 檔案換了，授權與索引都要重新確認
            human["index_approved"] = "false"
        human["index_approved"] = human["index_approved"] or "false"

        rows.append(
            {
                "document_id": document["document_id"],
                "title": document["title"],
                "source_owner": document["source_owner"],
                "manual_id": document["manual_id"],
                "role": document["role"],
                "approved_for_poc": str(document["approved_for_poc"]).lower(),
                "document_version": human["document_version"],
                "download_url": document["download_url"] or "",
                "local_filename": document["local_filename"],
                "local_status": status,
                "downloaded_at": downloaded_at,
                "sha256": digest or "",
                "bytes": size or "",
                "page_count": human["page_count"],
                "redistribution_policy": policy["redistribution"],
                "license_review": human["license_review"],
                "index_approved": human["index_approved"],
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
