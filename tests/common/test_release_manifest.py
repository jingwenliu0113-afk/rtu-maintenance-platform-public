"""
Release manifest｜測試（docs/06 第 10 節：每個可展示版本建立 releases/<release_id>/manifest.yaml；docs/08 G4、G5）

- docs/06 第 10 節要的每一項都在：release、Git、API、資料庫、資料集、模型、RAG、環境、測試報告、已知限制、P1／P2、rollback
- 檔案的 SHA-256 跟檔案本身一樣；資料集任何一個檔案改了，雜湊就會變
- 這台電腦沒裝或沒開的工具（Docker、Ollama、Tesseract…）寫「待補」，不會當掉；要人判斷的寫「待填」
- 不放任何密鑰：.env 裡的值不會出現在清單裡
- 正式版本的清單寫好就不能覆蓋；draft- 開頭的可以重新產生

不需要資料庫，也不用開 Docker、Ollama。
    pytest tests/common/test_release_manifest.py -q
"""

import hashlib
import subprocess
from pathlib import Path

import pytest
import yaml

from app.common import llm, release_manifest

ROOT = Path(__file__).resolve().parents[2]
REAL_RUN = release_manifest.run_command


def only_git(cmd, **options):
    """假的外部指令：git 照常跑（只讀），其他工具（Docker、Ollama…）都當作沒裝。"""
    return REAL_RUN(cmd, **options) if cmd[0] == "git" else None


@pytest.fixture(scope="module")
def manifest():
    return release_manifest.build("draft-test", "組長", run=only_git)


def sha256(path):
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


# ---------- 內容齊全 ----------

def test_manifest_has_every_item_docs_06_requires(manifest):
    assert {"release", "git", "api", "database", "datasets", "models", "rag", "environment", "tests",
            "known_limitations", "p1_p2", "rollback_release"} <= set(manifest)
    assert {"release_id", "created_at", "created_by", "status"} <= set(manifest["release"])
    assert {"commit", "tag", "uncommitted_changes"} <= set(manifest["git"])
    assert {"migration_revision", "migrations", "seed", "image", "image_digest"} <= set(manifest["database"])
    assert {"m1", "m2", "m3", "m4", "m5", "llm"} <= set(manifest["models"])
    assert {"python", "platform", "mac_model", "requirements", "constraints", "runtimes"} <= set(manifest["environment"])
    assert manifest["release"]["release_id"] == "draft-test" and manifest["release"]["created_by"] == "組長"


def test_git_commit_is_the_current_commit(manifest):
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    assert manifest["git"]["commit"] == head
    assert isinstance(manifest["git"]["uncommitted_changes"], bool)


def test_file_hashes_match_the_files(manifest):
    assert manifest["api"]["openapi"] == {"path": "docs/openapi.json", "sha256": sha256("docs/openapi.json")}
    assert manifest["database"]["seed"] == {"path": "db/seed.sql", "sha256": sha256("db/seed.sql")}
    migrations = sorted(p.name for p in (ROOT / "db" / "migrations").glob("*.sql"))
    assert [Path(m["path"]).name for m in manifest["database"]["migrations"]] == migrations
    assert all(m["sha256"] == sha256(m["path"]) for m in manifest["database"]["migrations"])
    assert manifest["database"]["migration_revision"] == migrations[-1]
    m3 = manifest["models"]["m3"]
    assert m3["model"]["sha256"] == sha256("app/modules/fault_analysis/artifacts/rf_model.pkl")
    assert m3["rules"]["sha256"] == sha256("app/modules/fault_analysis/artifacts/baseline_rules.json")


def test_llm_is_the_selected_model_with_full_digest(manifest):
    """M4、M5 用的模型：選型定案的名稱和完整 digest（docs/11 第 8 節；10/25 後不換）。"""
    assert manifest["models"]["llm"]["model"] == llm.ACTIVE_MODEL
    assert manifest["models"]["llm"]["digest"] == llm.ACTIVE_DIGEST and len(llm.ACTIVE_DIGEST) == 64


def test_every_module_dataset_is_listed_with_a_hash(manifest):
    modules = manifest["datasets"]["modules"]
    assert set(modules) == {"m1", "m2", "m3", "m4", "m5"}
    for item in modules.values():
        assert item["files"] > 0 and len(item["sha256"]) == 64
    assert manifest["datasets"]["release"]["sha256"] == sha256(
        "data_factory/releases/draft-v001/release_manifest.json")


def test_dataset_hash_changes_when_any_file_changes(tmp_path):
    a, b = tmp_path / "a.jsonl", tmp_path / "b.csv"
    a.write_text("1\n", encoding="utf-8")
    b.write_text("2\n", encoding="utf-8")
    first = release_manifest.tree_sha256([a, b], tmp_path)
    assert release_manifest.tree_sha256([b, a], tmp_path) == first, "順序不影響"
    b.write_text("3\n", encoding="utf-8")
    assert release_manifest.tree_sha256([a, b], tmp_path) != first, "內容改了就要變"
    b.rename(tmp_path / "c.csv")
    assert release_manifest.tree_sha256([a, tmp_path / "c.csv"], tmp_path) != first, "改名也要變"


# ---------- 沒裝的工具、要人填的 ----------

def test_tool_versions_are_read_from_their_output():
    """Ollama 沒開時只印得出用戶端版本，前面還有 Warning：只留版本那一句。"""
    ollama_off = "Warning: could not connect to a running Ollama instance\nWarning: client version is 0.35.0"
    assert release_manifest._version_line(ollama_off) == "client version is 0.35.0"
    assert release_manifest._version_line("ollama version is 0.35.0") == "ollama version is 0.35.0"
    assert release_manifest._version_line("tesseract 5.5.3\n leptonica-1.85.0") == "tesseract 5.5.3"
    assert release_manifest._version_line(None) is None


def test_missing_tools_are_marked_instead_of_crashing(manifest):
    assert manifest["database"]["image_digest"].startswith("待補")
    assert manifest["environment"]["mac_model"].startswith("待補")
    assert all(str(value).startswith("待補") for value in manifest["environment"]["runtimes"].values())


def test_items_people_decide_start_as_todo(manifest):
    for key in ("known_limitations", "p1_p2", "rollback_release"):
        assert manifest[key] == release_manifest.TODO
    assert all(value == release_manifest.TODO for value in manifest["tests"]["reports"].values())


# ---------- 不放密鑰 ----------

def test_no_secret_values_end_up_in_the_manifest(monkeypatch):
    secrets = {"DATABASE_URL": "postgresql://rtu:pw-do-not-leak@127.0.0.1:5432/rtu_platform",
               "POSTGRES_PASSWORD": "pw-do-not-leak", "LINE_CHANNEL_SECRET": "line-secret-do-not-leak",
               "LINE_CHANNEL_ACCESS_TOKEN": "line-token-do-not-leak", "SESSION_SECRET_KEY": "session-do-not-leak"}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    text = release_manifest.to_yaml(release_manifest.build("draft-test", "組長", run=only_git))
    assert not [value for value in secrets.values() if value in text]


# ---------- 寫檔 ----------

def test_release_id_must_be_a_safe_folder_name():
    for good in ("draft-20261006", "v1.0-demo", "feature-freeze-2026-10-25"):
        assert release_manifest.check_release_id(good) == good
    for bad in ("", "../x", "a/b", "A B", "-x", "x" * 65):
        with pytest.raises(ValueError):
            release_manifest.check_release_id(bad)


def test_written_yaml_reads_back_the_same(tmp_path, manifest):
    path = tmp_path / "manifest.yaml"
    release_manifest.write(manifest, path)
    raw = path.read_bytes()
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    assert text.startswith("#"), "開頭要有說明：怎麼產生、待填／待補是什麼意思"
    assert yaml.safe_load(text) == manifest


def test_formal_release_is_not_overwritten_but_drafts_are(tmp_path, monkeypatch):
    monkeypatch.setattr(release_manifest, "RELEASES_DIR", tmp_path)
    monkeypatch.setattr(release_manifest, "run_command", only_git)
    assert release_manifest.main(["draft-1", "--created-by", "組長"]) == 0
    assert release_manifest.main(["draft-1", "--created-by", "組長"]) == 0, "draft 可以重新產生"
    assert (tmp_path / "draft-1" / "manifest.yaml").is_file()
    assert release_manifest.main(["v1.0-demo", "--created-by", "組長"]) == 0
    assert release_manifest.main(["v1.0-demo", "--created-by", "組長"]) == 1, "正式版本寫好就不能覆蓋"
