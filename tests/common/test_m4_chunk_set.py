"""
M4 正式段落｜測試（2026-09-30 組長決定：正式的段落以 Mac 為準，也就是正式展示那台）

- 不同版本的 poppler 切出來的段落會有小差異（9/30 實測：Windows 的 25.07.0 和 Mac 的 26.09.0 差了 77 段，Mac 多 1 段）
- 所以 repo 裡的段落清單（chunk_manifest.csv、rag_manifest.yaml）一律用 Mac 的 poppler 切；
  用別的版本切出來的不要提交，這個測試會擋下來
- 兩個檔案要是同一次切出來的：整組雜湊、索引版本號（含 embedding 模型，M4 第 6 步）、每份文件的段數都對得上

不需要資料庫，也不需要 PDF。
    pytest tests/common/test_m4_chunk_set.py -q
"""

import csv
import hashlib
from collections import Counter
from pathlib import Path

import yaml

from app.modules.knowledge.index import index_version_for

RELEASE = Path(__file__).resolve().parents[2] / "data_factory/releases/draft-v001/m4"
# 正式展示那台 Mac 用 Homebrew 裝的版本（已經用 brew pin 鎖住）；要換版本先跟組長說，在 Mac 重切後一起改
OFFICIAL_POPPLER = "26.09.0"


def rag_manifest():
    return yaml.safe_load((RELEASE / "rag_manifest.yaml").read_text(encoding="utf-8"))


def chunk_rows():
    with (RELEASE / "chunk_manifest.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_chunks_are_cut_with_the_mac_poppler():
    """段落清單是用 Mac 的 poppler 切的；用別的版本切出來的不要提交。"""
    version = rag_manifest()["extractor"]["version"]
    assert version == OFFICIAL_POPPLER, (
        f"段落是用 poppler {version} 切的，正式的是 Mac 的 {OFFICIAL_POPPLER}："
        "請不要提交 chunk_manifest.csv 和 rag_manifest.yaml，需要重切的話請組長在 Mac 上切")


def test_chunk_manifest_matches_rag_manifest():
    """兩個檔案是同一次切出來的：整組雜湊、索引版本號、每份文件的段數都對得上（雜湊算法跟 build_chunks 一樣）。"""
    manifest, rows = rag_manifest(), chunk_rows()
    digest = hashlib.sha256()
    for row in rows:
        digest.update(f"{row['chunk_id']} {row['sha256']}\n".encode("utf-8"))
    assert manifest["chunk_set_sha256"] == digest.hexdigest()
    assert manifest["index_version"] == index_version_for(manifest["chunk_set_sha256"], manifest.get("embedding"))
    counts = Counter(row["document_id"] for row in rows)
    assert {document["document_id"]: document["chunks"] for document in manifest["documents"]} == dict(counts)
