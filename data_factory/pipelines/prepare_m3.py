from __future__ import annotations

import argparse
import hashlib
import json
import re
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

from data_factory.common import DATA_FACTORY_ROOT, read_json, sha256_file, write_json, write_jsonl


SOURCE_MANIFEST = DATA_FACTORY_ROOT / "sources" / "lbnl_manifest.json"


def _safe_member_path(name: str) -> PurePosixPath:
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe ZIP member path: {name}")
    return path


def _compile_patterns(source: dict[str, Any]) -> dict[str, re.Pattern[str]]:
    return {
        label: re.compile(pattern)
        for label, pattern in source["required_filename_patterns"].items()
    }


def classify_member(name: str, patterns: dict[str, re.Pattern[str]]) -> str | None:
    if not name.lower().endswith(".csv"):
        return None
    matches = [label for label, pattern in patterns.items() if pattern.search(name)]
    if len(matches) > 1:
        raise ValueError(f"ambiguous label for archive member {name}: {matches}")
    return matches[0] if matches else None


def inspect_archive(archive_path: Path) -> dict[str, Any]:
    source = read_json(SOURCE_MANIFEST)
    patterns = _compile_patterns(source)
    counts: Counter[str] = Counter()
    matched: list[dict[str, str]] = []
    total_uncompressed = 0
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        if len(infos) > 10_000:
            raise ValueError("archive contains too many members")
        for info in infos:
            _safe_member_path(info.filename)
            total_uncompressed += info.file_size
            if total_uncompressed > 5 * 1024 * 1024 * 1024:
                raise ValueError("archive expands beyond the 5 GiB safety limit")
            if info.flag_bits & 0x1:
                raise ValueError(f"encrypted ZIP member is not allowed: {info.filename}")
            label = classify_member(info.filename, patterns)
            if label:
                counts[label] += 1
                matched.append({"archive_member": info.filename, "label": label})

    missing = sorted(set(patterns) - set(counts))
    return {
        "archive_path": str(archive_path),
        "archive_sha256": sha256_file(archive_path),
        "archive_bytes": archive_path.stat().st_size,
        "matched_counts": dict(sorted(counts.items())),
        "matched_members": matched,
        "missing_required_labels": missing,
        "valid": not missing,
    }


def _assign_splits(members: list[dict[str, str]]) -> dict[str, str]:
    by_label: dict[str, list[str]] = defaultdict(list)
    for member in members:
        by_label[member["label"]].append(member["archive_member"])
    result: dict[str, str] = {}
    for label, names in by_label.items():
        ordered = sorted(names, key=lambda name: hashlib.sha256(name.encode("utf-8")).hexdigest())
        size = len(ordered)
        if size == 1:
            cut_train, cut_validation = 1, 1
        elif size == 2:
            cut_train, cut_validation = 1, 1
        else:
            cut_train = max(1, int(size * 0.6))
            cut_validation = max(cut_train + 1, int(size * 0.8))
            cut_validation = min(cut_validation, size - 1)
        for index, name in enumerate(ordered):
            if index < cut_train:
                split = "train"
            elif index < cut_validation:
                split = "validation"
            else:
                split = "test"
            result[name] = split
    return result


def extract_matching_cases(archive_path: Path, output_dir: Path) -> dict[str, Any]:
    inspection = inspect_archive(archive_path)
    if not inspection["valid"]:
        raise ValueError(
            "LBNL archive is missing required labels: "
            + ", ".join(inspection["missing_required_labels"])
        )
    split_by_member = _assign_splits(inspection["matched_members"])
    rows: list[dict[str, Any]] = []
    extracted_dir = output_dir / "case_files"
    with zipfile.ZipFile(archive_path) as archive:
        for item in inspection["matched_members"]:
            member_name = item["archive_member"]
            safe_name = _safe_member_path(member_name)
            destination = extracted_dir / item["label"] / safe_name.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with archive.open(member_name) as source_handle, destination.open("wb") as output_handle:
                while True:
                    chunk = source_handle.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    output_handle.write(chunk)
            rows.append(
                {
                    "source_archive_sha256": inspection["archive_sha256"],
                    "archive_member": member_name,
                    "local_path": destination.relative_to(output_dir).as_posix(),
                    "sha256": digest.hexdigest(),
                    "label": item["label"],
                    "group_id": f"lbnl-file:{member_name}",
                    "split": split_by_member[member_name],
                    "row_or_window_random_split_forbidden": True,
                }
            )
    write_jsonl(output_dir / "data_manifest.jsonl", rows)
    inspection["extracted_case_files"] = len(rows)
    inspection["split_counts"] = dict(sorted(Counter(row["split"] for row in rows).items()))
    write_json(output_dir / "inspection.json", inspection)
    return inspection


def download_archive(destination: Path) -> Path:
    source = read_json(SOURCE_MANIFEST)
    archive = source["archive"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(archive["download_url"], headers={"User-Agent": "rtu-capstone-data-factory/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as handle:
        expected_max = archive["expected_max_bytes"]
        written = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > expected_max:
                raise ValueError("download exceeds configured safety limit")
            handle.write(chunk)
    expected_hash = archive.get("sha256")
    if expected_hash and sha256_file(destination) != expected_hash:
        raise ValueError("downloaded archive SHA-256 does not match the pinned manifest")
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description="Download/inspect the LBNL archive and extract only M3 labels")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--archive", type=Path)
    group.add_argument("--download", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--inspect-only", action="store_true")
    args = parser.parse_args()

    if args.download:
        source = read_json(SOURCE_MANIFEST)
        archive_path = DATA_FACTORY_ROOT / "work" / "m3" / source["archive"]["expected_filename"]
        if not archive_path.exists():
            download_archive(archive_path)
    else:
        archive_path = args.archive

    if args.inspect_only:
        report = inspect_archive(archive_path)
        args.output.mkdir(parents=True, exist_ok=True)
        write_json(args.output / "inspection.json", report)
    else:
        report = extract_matching_cases(archive_path, args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
