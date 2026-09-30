"""
Mac 檢查、資產檢查｜測試（docs/08 G2：Mac 輕量啟動、API、DB、資產路徑檢查；docs/06 第 5.1 節：健康檢查回報資產）

- 資產清單：Golden Case 已放進來的素材、M4 清冊裡核准的手冊 PDF（data_factory/work/m4_sources）
- 檔案在、雜湊對 → ok；不在 → missing；雜湊不對 → hash_mismatch
- 健康檢查 /api/v1/health 多一項 assets
- Mac 檢查 python -m app.common.smoke：全部過就回 0；有沒過的回 1，並寫出哪一項、怎麼修；模型沒開只是提醒
- 資料庫的 migration 有沒有全部做過

有些要用資料庫（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/common/test_smoke.py -q
"""

import csv
import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.common import assets, db, smoke

ROOT = Path(__file__).resolve().parents[2]


def asset(path, content=b"demo"):
    return {"name": path.name, "path": path, "sha256": hashlib.sha256(content).hexdigest()}


# ---------- 資產清單 ----------

def test_golden_case_assets_are_listed():
    """Golden Case 已經放進來的素材都在清單上，雜湊跟 golden_case.json 記的一樣。
    手冊素材沒有檔案（PDF 不進 git）：它的 PDF 要在 M4 手冊那一類裡、雜湊一樣。"""
    golden = json.loads((ROOT / "fixtures/golden_case_001/golden_case.json").read_text(encoding="utf-8"))
    ready = {(ROOT / "fixtures/golden_case_001" / a["path"]).resolve(): a["sha256"]
             for a in golden["assets"] if a["status"] == "ready" and a.get("path")}
    listed = {item["path"].resolve(): item["sha256"] for item in assets.expected()}
    assert ready and all(listed.get(path) == sha for path, sha in ready.items())
    manuals = {f"M4 手冊：{a['document_id']}": a["sha256"] for a in golden["assets"]
               if a["status"] == "ready" and a.get("document_id")}
    listed_by_name = {item["name"]: item["sha256"] for item in assets.expected()}
    assert all(listed_by_name.get(name) == sha for name, sha in manuals.items())


def test_m4_documents_are_listed():
    """M4 清冊裡核准、已下載的手冊 PDF 都在清單上，放在 data_factory/work/m4_sources。"""
    rows = csv.DictReader((ROOT / "data_factory/releases/draft-v001/m4/document_manifest.csv").open(encoding="utf-8"))
    wanted = {r["local_filename"]: r["sha256"] for r in rows if r["approved_for_poc"] == "true" and r["sha256"]}
    listed = {item["path"].name: item["sha256"] for item in assets.expected()
              if item["path"].parent == ROOT / "data_factory/work/m4_sources"}
    assert wanted and listed == wanted


# ---------- 檢查結果 ----------

def test_assets_ok_missing_and_hash_mismatch(tmp_path, monkeypatch):
    """檔案在、雜湊對 → ok；不在 → missing；內容被換過 → hash_mismatch；整體狀態取最嚴重的。"""
    good, gone, changed = tmp_path / "good.png", tmp_path / "gone.pdf", tmp_path / "changed.csv"
    good.write_bytes(b"demo")
    changed.write_bytes(b"changed")
    monkeypatch.setattr(assets, "expected", lambda: [asset(good)])
    assert [item["status"] for item in assets.check()] == ["ok"] and assets.status() == "ok"

    monkeypatch.setattr(assets, "expected", lambda: [asset(good), asset(gone)])
    assert [item["status"] for item in assets.check()] == ["ok", "missing"] and assets.status() == "missing"

    monkeypatch.setattr(assets, "expected", lambda: [asset(gone), asset(changed)])
    assert assets.status() == "hash_mismatch"


def test_health_reports_assets(monkeypatch):
    """健康檢查多一項 assets（服務、資料庫、模型、資產，docs/06 第 5.1 節）。"""
    from app.main import app

    monkeypatch.setattr(assets, "expected", lambda: [])
    data = TestClient(app).get("/api/v1/health").json()["data"]
    assert data["assets"] == "ok"
    assert {"service", "database", "model", "assets"} <= set(data)


# ---------- Mac 檢查 ----------

def test_no_pending_migrations_after_migrate(use_test_database):
    """migration 都做過了，就沒有待做的。"""
    assert db.pending_migrations(use_test_database) == []


def test_smoke_passes_when_everything_is_ready(use_test_database, monkeypatch, capsys):
    """資料庫、migration、資產都好：回 0，最後一行寫全部通過；模型沒開只是提醒，不算沒過。"""
    monkeypatch.setattr(assets, "expected", lambda: [])
    monkeypatch.setattr(smoke.llm, "status", lambda: "unavailable")
    assert smoke.main() == 0
    output = capsys.readouterr().out
    assert "全部通過" in output.splitlines()[-1]
    assert "模型" in output and "固定模板" in output


def test_smoke_fails_and_says_how_to_fix(use_test_database, monkeypatch, tmp_path, capsys):
    """缺檔案、還有 migration 沒做：回 1，寫出是哪一項、哪個檔案、怎麼修。"""
    missing = tmp_path / "RT-SVD03N-EN.pdf"
    monkeypatch.setattr(assets, "expected", lambda: [asset(missing)])
    monkeypatch.setattr(smoke.db, "pending_migrations", lambda url=None: ["005_m4_chunks.sql"])
    assert smoke.main() == 1
    output = capsys.readouterr().out
    assert "RT-SVD03N-EN.pdf" in output and "005_m4_chunks.sql" in output
    assert "python -m app.common.db migrate" in output
    assert "2 項沒過" in output.splitlines()[-1]


def test_smoke_reports_database_down(monkeypatch, capsys):
    """資料庫連不上：回 1，提醒先啟動資料庫（不需要真的資料庫）。"""
    monkeypatch.setattr(smoke.db, "status", lambda: "unavailable")
    monkeypatch.setattr(assets, "expected", lambda: [])
    assert smoke.main() == 1
    assert "docker compose up -d --wait" in capsys.readouterr().out
