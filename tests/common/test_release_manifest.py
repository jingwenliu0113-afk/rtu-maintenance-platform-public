"""
Release manifest｜測試（docs/06 第 10 節：每個可展示版本建立 releases/<release_id>/manifest.yaml；docs/08 G4、G5）

- docs/06 第 10 節要的每一項都在：release、Git、API、資料庫、資料集、模型、RAG、環境、測試報告、已知限制、P1／P2、rollback
- 檔案的 SHA-256 跟檔案本身一樣；資料集任何一個檔案改了，雜湊就會變
- 這台電腦沒裝或沒開的工具（Docker、Ollama、Tesseract…）寫「待補」，不會當掉；要人判斷的寫「待填」
- M2 的版本照 M2 同一批版本常數組出來，跟改良版實際組的一樣；mock-v0 只是 Golden Case 假資料的版本（組長 2026-10-11 選方案 A：不 import M2，另加測試防兩邊不一致）
- LLM 放行（docs/09）：exact tag、digest、量化、有沒有換模；M4、M5 送給模型的提示詞和 JSON Schema 雜湊跟程式實際用的一樣（同樣不 import 模組）
- 不放任何密鑰：.env 裡的值不會出現在清單裡
- 正式版本的清單寫好就不能覆蓋；draft- 開頭的可以重新產生

不需要資料庫，也不用開 Docker、Ollama。
    pytest tests/common/test_release_manifest.py -q
"""

import dataclasses
import hashlib
import json
import shutil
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


def test_m5_records_the_wording_guard_version(manifest):
    """M5 低信心措辭防護（docs/05 第 10 節第 2 點；#122）的版本要寫進清單，跟程式的常數一樣。"""
    from app.modules.work_order import agent
    assert manifest["models"]["m5"]["wording_guard_version"] == agent.WORDING_GUARD_VERSION


def test_m1_ai_demo_page_is_recorded_apart_from_the_formal_flow(manifest):
    """M1 獨立 AI 對照頁（#121）：用同一個選定模型，提示詞和輸出格式的檔案雜湊跟頁面核對的一樣；正式報修流程仍是規則。"""
    from app.modules.intake.experiments import gemma_offline
    demo = manifest["models"]["m1"]["ai_demo_page"]
    assert demo["path"] == "/demo/intake/ai-demo"
    assert {name: entry["sha256"] for name, entry in demo["prompts"].items()} == {
        name: prompt.sha256 for name, prompt in gemma_offline.PROMPTS.items()}
    assert demo["schema"]["sha256"] == sha256(gemma_offline.SCHEMA_FILE.relative_to(ROOT))
    assert manifest["models"]["m1"]["method"].startswith("規則")
    # 用模型的地方照共用介面的名單（M4、M5、整合頁摘要、M1 對照頁）；清單不另外寫死 m1_demo（test_ai_demo 守著只有展示頁用）
    assert manifest["models"]["llm"]["used_by"] == list(llm.NUM_PREDICT)
    assert {"m4", "m5", "web", "m1_demo"} == set(manifest["models"]["llm"]["used_by"])


# ---------- LLM 放行（docs/09：exact tag、digest、量化、prompt、schema 與 switch log 寫進清單） ----------

def text_sha256(value):
    """提示詞、schema 的雜湊，跟 M5 比較／驗收封存方法設定的算法一樣（work_order/real_compare._text_sha256）。"""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_m4_records_the_prompt_and_schema_it_sends(manifest):
    """M4 送給模型的系統提示詞和 JSON Schema（正式設定 DEFAULT_LLM_SETTINGS）：版本、雜湊跟程式實際用的一樣。"""
    from app.modules.knowledge import rag
    m4 = manifest["models"]["m4"]
    assert m4["prompt_version"] == rag.DEFAULT_LLM_SETTINGS.prompt
    assert m4["prompt_sha256"] == text_sha256(rag.system_prompt(rag.DEFAULT_LLM_SETTINGS)) == text_sha256(rag.SYSTEM_PROMPT)
    assert m4["output_schema_sha256"] == text_sha256(rag.answer_schema(rag.DEFAULT_LLM_SETTINGS))
    assert m4["llm_settings"] == dataclasses.asdict(rag.DEFAULT_LLM_SETTINGS)


def test_m5_records_the_output_schema_hash(manifest):
    """M5 送給模型的 JSON Schema（agent.OUTPUT_SCHEMA）雜湊跟程式實際用的一樣；提示詞的雜湊照舊。"""
    from app.modules.work_order import agent
    m5 = manifest["models"]["m5"]
    assert m5["prompt_sha256"] == text_sha256(agent.SYSTEM_PROMPT)
    assert m5["output_schema_sha256"] == text_sha256(agent.OUTPUT_SCHEMA)


def test_prompt_and_schema_hashes_can_be_checked_against_sealed_runs(manifest):
    """跟 M5 比較、鎖定驗收開始時封存的方法設定（real_compare.method_settings）同一套算法，清單的值可以直接對照。"""
    from app.modules.work_order import real_compare
    sealed = real_compare.method_settings(None)
    assert manifest["models"]["m5"]["prompt_sha256"] == sealed["m5_system_prompt_sha256"]
    assert manifest["models"]["m5"]["output_schema_sha256"] == sealed["m5_output_schema_sha256"]
    assert manifest["models"]["m4"]["prompt_sha256"] == sealed["m4_system_prompt_sha256"]
    assert manifest["models"]["m4"]["llm_settings"] == sealed["m4_llm_settings"]


def test_prompt_and_schema_hashes_follow_the_source(monkeypatch):
    """雜湊是從程式檔讀出來算的，不是寫死的：規則改一個字就變；讀不到就寫「待補」，不當掉、不猜。"""
    before = release_manifest.build("draft-test", "組長", run=only_git)["models"]
    real = release_manifest._literal

    def edited(relpath, name):
        value = real(relpath, name)
        if name == "_RULES_V4":
            return [*value[:-1], value[-1] + "（改過）"]
        if name == "OUTPUT_SCHEMA":
            value["properties"]["suggested_title"]["maxLength"] = 81
        return value

    monkeypatch.setattr(release_manifest, "_literal", edited)
    after = release_manifest.build("draft-test", "組長", run=only_git)["models"]
    assert after["m4"]["prompt_sha256"] != before["m4"]["prompt_sha256"]
    assert after["m4"]["output_schema_sha256"] == before["m4"]["output_schema_sha256"]
    assert after["m5"]["output_schema_sha256"] != before["m5"]["output_schema_sha256"]

    monkeypatch.setattr(release_manifest, "_literal", lambda relpath, name: None)
    missing = release_manifest.build("draft-test", "組長", run=only_git)["models"]
    assert missing["m4"]["prompt_sha256"].startswith("待補")
    assert missing["m4"]["output_schema_sha256"].startswith("待補")
    assert missing["m5"]["output_schema_sha256"].startswith("待補")


def test_llm_records_the_quantization_of_the_exact_tag(manifest):
    """量化寫成 Ollama 顯示的樣子（ollama show 的 quantization：Q4_K_M），從 exact tag 讀；看不出來就寫「待補」。"""
    assert manifest["models"]["llm"]["quantization"] == "Q4_K_M"
    assert release_manifest._quantization("qwen3.5:9b-q4_K_M") == "Q4_K_M"
    assert release_manifest._quantization("llama3:8b-instruct-q8_0") == "Q8_0"
    assert release_manifest._quantization("gemma4:12b") is None


def test_llm_states_there_was_no_model_switch(manifest):
    """llm.py 的模型和 digest 跟 docs/11 第 8.1 節選型定案的一樣：清單寫明沒換模、所以沒有 switch log。"""
    switch = manifest["models"]["llm"]["switch_log"]
    assert switch["switched"] is False
    assert "沒有換模" in switch["log"] and "docs/11" in switch["selection"]


def test_llm_switch_needs_a_log_when_the_model_differs_from_the_selection(monkeypatch):
    """模型跟選型定案的不一樣（換過模）：要人填 switch log，不能寫成沒換模。"""
    monkeypatch.setattr(llm, "ACTIVE_DIGEST", "0" * 64)
    switch = release_manifest.build("draft-test", "組長", run=only_git)["models"]["llm"]["switch_log"]
    assert switch["switched"] is True and switch["log"] == release_manifest.TODO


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



# ---------- M2 的版本（組長 2026-10-11 選方案 A） ----------

M2_THRESHOLDS = "app/modules/evidence_ocr/improved_thresholds.json"


def tesseract_says(version_text):
    """假的外部指令：git 照常跑，tesseract --version 回指定的文字，其他工具都當作沒裝。"""
    def run(cmd, **options):
        if cmd[0] == "git":
            return REAL_RUN(cmd, **options)
        return version_text if cmd[:2] == ["tesseract", "--version"] else None
    return run


def m2_of(run):
    return release_manifest.build("draft-test", "組長", run=run)["models"]["m2"]


def test_m2_model_version_is_the_real_pipeline_not_mock():
    """M2 的版本要跟改良版實際組出來的一模一樣：M2 任何一段版本改了、manifest 沒跟上，這條就會紅。
    mock-v0 是 Golden Case 固定假資料的版本，不是辨識流程的版本，只能放在 mock_model_version。"""
    from app.modules.evidence_ocr import improved

    m2 = m2_of(tesseract_says("tesseract 5.5.3\n leptonica-1.85.0"))
    assert m2["ocr_method"] == "improved"
    assert m2["model_version"] == improved.build_model_version("tesseract-5.5.3", improved.load_thresholds())
    assert m2["model_version"] != "mock-v0"
    assert m2["mock_model_version"].startswith("mock-v0")


def test_m2_components_match_the_module_constants():
    """每一段都對得上 M2 程式裡的版本常數；門檻檔記版本、在哪個 split 選的、SHA-256。"""
    import json

    from app.modules.evidence_ocr import dot_matrix, improved, ocr_engine, parsing, preprocess, quality, screen

    thresholds = json.loads((ROOT / M2_THRESHOLDS).read_text(encoding="utf-8"))
    m2 = m2_of(tesseract_says("tesseract 5.5.3"))
    assert m2["components"] == {
        "screen": screen.SCREEN_VERSION, "quality": quality.QUALITY_VERSION, "preprocess": preprocess.PREPROCESS_VERSION,
        "ocr_engine": "tesseract-5.5.3", "page_segmentation_mode": f"psm{ocr_engine.IMPROVED_PAGE_SEGMENTATION_MODE}",
        "reread": dot_matrix.DOT_MATRIX_VERSION, "text": parsing.TEXT_VERSION, "parser": parsing.PARSER_VERSION,
        "gate": improved.GATE_VERSION,
        "thresholds": {"version": thresholds["version"], "selected_on": thresholds["selected_on"],
                       "file": {"path": M2_THRESHOLDS, "sha256": sha256(M2_THRESHOLDS)}},
    }


def test_m2_engine_version_is_written_like_pytesseract():
    """M2 用 pytesseract 讀引擎版本（ocr_engine.tesseract_version）；manifest 從 tesseract --version 讀，兩邊寫法要一樣。"""
    assert release_manifest._tesseract_engine("tesseract 5.5.3\n leptonica-1.85.0") == "tesseract-5.5.3"       # Mac（Homebrew）
    assert release_manifest._tesseract_engine("tesseract v5.5.3.20260724\n leptonica-1.85.0") == "tesseract-5.5.3.20260724"  # Windows
    assert release_manifest._tesseract_engine(None) is None


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="這台電腦沒裝 Tesseract")
def test_m2_engine_version_matches_this_computer():
    """裝了 Tesseract 的電腦上，manifest 寫的引擎版本跟 M2 執行時寫進 model_version 的一樣。"""
    from app.modules.evidence_ocr import ocr_engine

    def git_and_tesseract(cmd, **options):
        return REAL_RUN(cmd, **options) if cmd[0] in ("git", "tesseract") else None

    assert m2_of(git_and_tesseract)["components"]["ocr_engine"] == ocr_engine.tesseract_version()


def test_m2_baseline_method_uses_the_baseline_recipe(monkeypatch):
    """router.OCR_METHOD 改回 baseline 時，版本照 baseline 的組法。"""
    from app.modules.evidence_ocr import baseline

    real = release_manifest._constant
    monkeypatch.setattr(release_manifest, "_constant",
                        lambda relpath, name: "baseline" if name == "OCR_METHOD" else real(relpath, name))
    m2 = m2_of(tesseract_says("tesseract 5.5.3"))
    assert m2["ocr_method"] == "baseline"
    assert m2["model_version"] == baseline.build_model_version("tesseract-5.5.3")


def test_m2_without_tesseract_is_marked_instead_of_guessed(manifest):
    """沒裝 Tesseract 就不知道引擎版本：寫「待補」，不猜。"""
    assert manifest["models"]["m2"]["model_version"].startswith("待補")
    assert manifest["models"]["m2"]["components"]["ocr_engine"].startswith("待補")

def test_items_people_decide_start_as_todo(manifest):
    for key in ("known_limitations", "p1_p2", "rollback_release"):
        assert manifest[key] == release_manifest.TODO
    assert all(value == release_manifest.TODO for value in manifest["tests"]["reports"].values())



def test_ci_evidence_is_left_for_real_run_links(manifest):
    """產生清單的 commit 不一定有 GitHub 檢查（例如只多一個結果檔）：CI 要人填實際的執行連結和受測版本，
    不能寫「看這個 commit 的自動檢查」（組長複查 #127）。"""
    assert manifest["tests"]["ci"] == release_manifest.TODO


def test_release_records_planned_tag_and_source_commit():
    """正式版本：tag 是合併之後才建，清單記「預定 tag」，並說明 git.commit 是產生清單時的來源版本（組長複查 #127）。"""
    release = release_manifest.build("v9.9-test", "組長", run=only_git)
    assert release["git"]["planned_tag"] == "v9.9-test"
    assert release["git"]["commit"][:7] in release["git"]["tag_note"] and "來源版本" in release["git"]["tag_note"]


def test_draft_has_no_planned_tag(manifest):
    assert "planned_tag" not in manifest["git"] and "tag_note" not in manifest["git"]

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


# ---------- M2 選 Paddle 時（組長 10/16：manifest 要記實際引擎、備援、模型與門檻） ----------

PADDLE_PACKAGES = {"paddlepaddle": "3.3.1", "paddleocr": "3.7.0", "paddlex": "3.7.2"}


def paddle_m2(monkeypatch, tmp_path, packages=PADDLE_PACKAGES, with_models=True):
    """選 Paddle 產生 manifest：套件版本用假的（不用真的裝 Paddle），模型資料夾放在暫存區。"""
    monkeypatch.setattr(release_manifest, "_package_version", lambda name: packages.get(name))
    monkeypatch.setenv("PADDLE_PDX_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("RTU_PADDLE_MODEL_DIR", raising=False)
    monkeypatch.delenv("RTU_PADDLE_REC_MODEL_DIR", raising=False)
    if with_models:
        for name in ("PP-OCRv6_small_det", "PP-OCRv6_small_rec"):
            folder = tmp_path / "official_models" / name
            folder.mkdir(parents=True)
            (folder / "inference.json").write_text(name, encoding="utf-8")
    return release_manifest.build("draft-test", "組長", run=tesseract_says("tesseract 5.5.3"), ocr_engine="paddle")["models"]["m2"]


def test_m2_paddle_model_version_matches_the_module(monkeypatch, tmp_path):
    """選 Paddle：model_version 跟 M2 Paddle 模式實際寫的一樣（引擎那一段＝paddle_engine.configured_version，門檻 thr-e9b-1）。"""
    from app.modules.evidence_ocr import improved, paddle_engine

    monkeypatch.setattr(paddle_engine, "paddle_version", lambda: "paddleocr-3.7.0")
    m2 = paddle_m2(monkeypatch, tmp_path)
    assert m2["ocr_engine_selected"] == "paddle"
    assert m2["model_version"] == improved.build_model_version(
        paddle_engine.configured_version(), improved.load_thresholds(improved.PADDLE_THRESHOLDS_FILE), None)
    assert m2["components"]["thresholds"]["version"] == "thr-e9b-1"
    assert m2["components"]["quality"] == improved.PADDLE_QUALITY_VERSION
    assert m2["components"]["screen_fallback"] == improved.TEXT_SCREEN_VERSION
    assert m2["paddle"]["packages"] == PADDLE_PACKAGES


def test_m2_paddle_records_the_tesseract_fallback(monkeypatch, tmp_path):
    """Paddle 出錯時整張改走 Tesseract：備援的版本字串跟 M2 退回時寫的一樣（引擎那一段多 +fallback）。"""
    from app.modules.evidence_ocr import improved

    m2 = paddle_m2(monkeypatch, tmp_path)
    assert m2["fallback"]["model_version"] == improved.build_model_version("tesseract-5.5.3+fallback", improved.load_thresholds())
    assert m2["fallback"]["thresholds"]["version"] == improved.load_thresholds().version


def test_m2_paddle_model_files_are_hashed(monkeypatch, tmp_path):
    """找字、認字兩個模型資料夾都記雜湊；換了模型檔，雜湊就不同。"""
    m2 = paddle_m2(monkeypatch, tmp_path)
    det, rec = m2["paddle"]["models"]["detection"], m2["paddle"]["models"]["recognition"]
    assert det["name"] == "PP-OCRv6_small_det" and rec["name"] == "PP-OCRv6_small_rec"
    assert len(det["sha256"]) == 64 and det["sha256"] != rec["sha256"]
    assert m2["paddle"]["environment_lock"]["path"] == "requirements-paddle-server.txt"


def test_m2_paddle_without_packages_or_models_is_marked(monkeypatch, tmp_path):
    """這個環境沒裝 Paddle、或模型還沒下載：寫「待補」，不猜版本。"""
    m2 = paddle_m2(monkeypatch, tmp_path, packages={}, with_models=False)
    assert m2["model_version"].startswith("待補")
    assert m2["paddle"]["models"]["detection"].startswith("待補")


def test_m2_engine_follows_rtu_ocr_engine(monkeypatch):
    """沒指定時跟 M2 一樣看環境變數 RTU_OCR_ENGINE：組長 10/17 定案預設 Paddle，明確寫 tesseract 才是 Tesseract。"""
    from app.modules.evidence_ocr import improved

    monkeypatch.delenv("RTU_OCR_ENGINE", raising=False)
    assert m2_of(tesseract_says("tesseract 5.5.3"))["ocr_engine_selected"] == "paddle"
    for value in ("", "paddle", " Paddle ", "tesseract", " Tesseract ", "something-else"):
        monkeypatch.setenv("RTU_OCR_ENGINE", value)
        assert release_manifest.ocr_engine_choice() == improved.ocr_engine_choice(), f"跟 M2 判斷不一樣：{value!r}"
    monkeypatch.setenv("RTU_OCR_ENGINE", "tesseract")
    assert m2_of(tesseract_says("tesseract 5.5.3"))["ocr_engine_selected"] == "tesseract"
    monkeypatch.setenv("RTU_OCR_ENGINE", "paddle")
    assert release_manifest.build("draft-test", "組長", run=tesseract_says("tesseract 5.5.3"))["models"]["m2"][
        "ocr_engine_selected"] == "paddle"
