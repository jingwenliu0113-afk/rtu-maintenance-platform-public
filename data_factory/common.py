from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable


DATA_FACTORY_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = DATA_FACTORY_ROOT.parent
CONFIG_PATH = DATA_FACTORY_ROOT / "configs" / "dataset_plan.json"
RELEASE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
            handle.write("\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_dataset_plan() -> dict[str, Any]:
    plan = read_json(CONFIG_PATH)
    modules = plan.get("modules", {})
    required = {"m1", "m2", "m3", "m4", "m5"}
    missing = sorted(required - set(modules))
    if missing:
        raise ValueError(f"dataset plan missing modules: {missing}")
    return plan


def validate_release_id(release_id: str) -> str:
    if not RELEASE_ID_PATTERN.fullmatch(release_id):
        raise ValueError(
            "release_id must be 1-64 characters using letters, digits, dot, dash, or underscore"
        )
    return release_id


def allocate_splits(total: int, splits: dict[str, int]) -> list[str]:
    if sum(splits.values()) != total:
        raise ValueError(f"split total {sum(splits.values())} does not equal target {total}")
    allocation: list[str] = []
    for name, count in splits.items():
        if count < 0:
            raise ValueError(f"negative split count for {name}")
        allocation.extend([name] * count)
    return allocation
