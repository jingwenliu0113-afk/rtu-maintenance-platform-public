"""
Golden Case｜測試（docs/06 第 9 節；docs/08 第 2 週：組長定稿並記錄雜湊，之後不得為配合新模型臨時替換）

fixtures/golden_case_001/golden_case.json 要符合：
- 照 docs/06 第 9 節的 9 個步驟，順序、模組都對；6 種反例都有
- 每個素材都寫明來源和狀態；已經放進來的檔案，SHA-256 要跟記錄的一樣（有人偷換檔案就會失敗）
- 手冊 PDF 不放進 repo（docs/04）：手冊素材改對 M4 清冊，要是核准的文件，雜湊、版本跟清冊一樣
- inputs/ 裡只有素材清單列出的檔案：換掉的舊素材要刪掉，免得有人拿錯
- 從資料工廠複製來的素材，跟來源檔案一模一樣，而且不是任何模組的鎖定測試（holdout）
- 圖片素材的副檔名跟真正的格式一樣（JPEG 照片不能取名 .png）
- 預期結果只用全組共用的案件狀態、M3 的四種故障類別
- 步驟 2 的預期欄位只用 M1 的輸出欄位（docs/01 第 4.2 節）：畫面才看得到的地點名稱寫在 must_see；影響程度的預期是 M1 負責人確認的 medium
- 草稿（draft）要寫明還缺什麼（待補的素材，或 pending 裡待負責人確認的事）；定稿（final）時素材都要到齊、都有雜湊，pending 也要清空
- 步驟 5 的問題和「手冊沒有依據」的反例，就是 M4 評估題裡開發用的題目；步驟 5 要引用的頁碼跟評估題一樣
- M4 的 pending（定稿前在 Mac 用 Golden 流程帶 M3 標籤再確認）2026-10-11 已確認，從 pending 拿掉，README 記下結果
- 步驟 3 的面板圖跟步驟 4 的感測片段說的是同一件事：讀數一樣（外氣風門卡在全開）
- 面板的警報碼是 M2 開發用的示範代碼，而且手冊裡沒有（拿去查手冊不會查到不相干的真實故障）
- 面板圖是程式畫的，重畫一次內容一模一樣；故障分析由主管執行
- 步驟 3 的讀數連單位一起核對（閔暄 10/16 在 #105 的建議）：golden_case.json 的 reading_units 跟畫面板圖用的單位一致
  （畫圖程式 golden_case_panel.py 不改：它在 M2 驗收固定方法的程式指紋裡，#110）
- 2026-10-17 定稿：M2 負責人在 #105 確認步驟 3 的三類核對後，status=final、version=final-1、pending 清空

不需要資料庫。
    pytest tests/common/test_golden_case.py -q
"""

import csv
import hashlib
import json
from pathlib import Path
from typing import get_args

from app.common.schemas import CaseState
from data_factory.generators import generate_m2

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/golden_case_001"
DATA_FACTORY = ROOT / "data_factory/releases/draft-v001"
M4_RELEASE = DATA_FACTORY / "m4"
M4_SOURCES = ROOT / "data_factory/work/m4_sources"  # 手冊 PDF，每台電腦自己下載，不進 git
FAULT_LABELS = {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"}
COUNTEREXAMPLES = {"low_quality_image", "missing_field", "unknown_or_low_confidence", "rag_no_evidence",
                   "unauthorized_approval", "duplicate_request"}
# ReliaTel 手冊（RT-SVD03N-EN）第 81～82 頁真的有 E-05、E-07、E-12 這幾個錯誤碼，意思跟我們的示範代碼無關
CODES_IN_MANUALS = {"E05", "E07", "E12"}


def load():
    return json.loads((FIXTURE / "golden_case.json").read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_nine_steps_in_order():
    """9 個步驟照 docs/06 第 9 節的順序；每一步都寫明模組、誰做、輸入和必須看到的結果。"""
    case = load()
    assert case["golden_case_id"] == "golden_case_001"
    assert [step["step"] for step in case["steps"]] == list(range(1, 10))
    assert [step["module"] for step in case["steps"]] == ["M1", "M1", "M2", "M3", "M4", "M5", "M5", "M5", "M5"]
    for step in case["steps"]:
        assert step["actor"] and step["input"] and step["expected"], step["step"]


def test_all_six_counterexamples():
    """docs/06 第 9 節要求的 6 種反例都有，而且都要安全失敗。"""
    kinds = {item["kind"] for item in load()["counterexamples"]}
    assert kinds == COUNTEREXAMPLES


def test_expected_results_use_shared_names():
    """預期的案件狀態只用全組共用的那一套；M3 預期的故障類別是四種之一，主案例是外氣風門卡住。"""
    case = load()
    states = set(get_args(CaseState))
    for step in case["steps"]:
        for state in step["expected"].get("case_states", []):
            assert state in states, (step["step"], state)
    m3 = next(step for step in case["steps"] if step["module"] == "M3")
    assert m3["expected"]["label"] in FAULT_LABELS and m3["expected"]["label"] == "oa_damper_stuck"
    assert case["steps"][-1]["expected"]["case_states"][-1] == "CLOSED"


def test_assets_match_their_recorded_hashes():
    """放進來的素材，SHA-256 要跟記錄的一樣；每個素材都寫明來源和狀態。（手冊素材沒有檔案，下一個測試對清冊）"""
    case = load()
    assert case["assets"]
    for asset in case["assets"]:
        assert asset["source"] and asset["status"] in ("ready", "pending_owner"), asset["asset_id"]
        if asset["status"] == "ready" and not asset.get("document_id"):
            path = FIXTURE / asset["path"]
            assert path.is_file(), asset["path"]
            assert sha256(path) == asset["sha256"], f"{asset['path']} 的內容跟記錄的雜湊不一樣"


def manifest_row(document_id):
    with (M4_RELEASE / "document_manifest.csv").open(encoding="utf-8", newline="") as handle:
        return next((row for row in csv.DictReader(handle) if row["document_id"] == document_id), None)


def test_manual_asset_matches_the_m4_manifest():
    """手冊 PDF 不放進 repo（docs/04），手冊素材改對 M4 清冊：要是核准建索引的文件，雜湊、版本跟清冊一樣。
    這台電腦有下載 PDF 的話，也核對檔案本身（自動檢查上沒有 PDF，只核對清冊）。"""
    manual = next(asset for asset in load()["assets"] if asset["asset_id"] == "m4_documents")
    assert manual["status"] == "ready", "手冊素材還沒補齊"
    row = manifest_row(manual["document_id"])
    assert row is not None, f"M4 清冊裡沒有 {manual['document_id']}"
    assert row["index_approved"] == "true", "Golden Case 只能引用核准建索引的文件"
    assert (manual["sha256"], manual["source_version"]) == (row["sha256"], row["document_version"])
    pdf = M4_SOURCES / row["local_filename"]
    if pdf.is_file():
        assert sha256(pdf) == manual["sha256"], f"{pdf.name} 跟清冊記的雜湊不一樣"


def test_inputs_folder_has_only_listed_assets():
    """inputs/ 裡的每個檔案都列在素材清單裡；換掉的舊素材要刪掉，免得有人拿錯檔案。"""
    listed = {asset["path"] for asset in load()["assets"] if asset.get("path")}
    files = {path.relative_to(FIXTURE).as_posix() for path in (FIXTURE / "inputs").rglob("*")
             if path.is_file() and not path.name.startswith(".")}  # Mac 的 .DS_Store 這類隱藏檔不算
    assert files <= listed, f"素材清單裡沒有這些檔案：{sorted(files - listed)}"


def test_copied_assets_come_from_non_locked_data():
    """從資料工廠複製來的素材，跟來源一模一樣，而且不是鎖定測試（holdout）的資料。"""
    labels = {row["image_id"]: row for row in map(json.loads, (DATA_FACTORY / "m2/labels.jsonl").read_text(
        encoding="utf-8").splitlines()) if row}
    copied = [asset for asset in load()["assets"] if asset.get("data_factory_id")]
    assert copied
    for asset in copied:
        label = labels[asset["data_factory_id"]]
        assert label["split"] != "holdout", asset["data_factory_id"]
        assert sha256(DATA_FACTORY / "m2" / label["file_path"]) == asset["sha256"], asset["data_factory_id"]


# 檔案開頭幾個位元組就看得出真正的格式
IMAGE_FORMATS = {b"\x89PNG\r\n\x1a\n": {".png"}, b"\xff\xd8\xff": {".jpeg", ".jpg"}}


def test_image_assets_have_the_right_extension():
    """圖片素材的副檔名要跟真正的格式一樣：JPEG 照片不能取名 .png（10/6 低品質圖片換成實拍的 JPEG）。"""
    images = [FIXTURE / asset["path"] for asset in load()["assets"]
              if asset["status"] == "ready" and (asset.get("path") or "").lower().endswith((".png", ".jpeg", ".jpg"))]
    assert images
    for path in images:
        head = path.read_bytes()[:8]
        allowed = next((suffixes for signature, suffixes in IMAGE_FORMATS.items() if head.startswith(signature)), set())
        assert path.suffix.lower() in allowed, f"{path.name} 的副檔名跟真正的格式不一樣"


def test_final_version_has_every_asset():
    """草稿要寫明還缺什麼：待補的素材，或 pending 裡待負責人確認的事（每一項寫明是哪個模組、確認什麼）。
    定稿時所有素材都要到齊、都有雜湊，pending 也要清空（docs/08 第 2 週）。"""
    case = load()
    assert case["status"] in ("draft", "final")
    pending = case.get("pending", [])
    assert all(item["owner"] in {"M1", "M2", "M3", "M4", "M5"} and item["item"] for item in pending)
    if case["status"] == "final":
        assert not pending, "定稿前 pending 裡的事都要確認完"
        assert all(asset["status"] == "ready" and asset["sha256"] for asset in case["assets"])
    else:
        assert pending or any(asset["status"] == "pending_owner" for asset in case["assets"])  # 草稿要寫明還缺什麼


def step_of(case, module):
    return next(step for step in case["steps"] if step["module"] == module)


def test_panel_readings_match_the_sensor_fragment():
    """步驟 3 面板圖的讀數，跟步驟 4 感測片段最後一筆一樣（同一台設備、同一個時間），故事前後才對得上。"""
    case = load()
    fragment = json.loads((FIXTURE / step_of(case, "M3")["input"]["sensor_fragment"]).read_text(encoding="utf-8"))
    last = fragment["observations"][-1]
    assert step_of(case, "M2")["expected"]["readings"] == {
        "SAT": round(last["supply_air_temp_c"], 1),
        "RAT": round(last["return_air_temp_c"], 1),
        "OAD": round(last["oa_damper_command_pct"]),
    }


def test_panel_alarm_is_a_demo_code_not_found_in_manuals():
    """警報碼是 M2 開發用的示範代碼（不是 M2 鎖定測試用的），而且核准的手冊裡沒有這個代碼。"""
    alarm = step_of(load(), "M2")["expected"]["alarm_code"]
    assert alarm in generate_m2.DEV_ALARMS and alarm not in generate_m2.HOLDOUT_ALARMS
    assert alarm not in CODES_IN_MANUALS, f"{alarm} 是 ReliaTel 手冊裡真的錯誤碼，拿去查手冊會查到不相干的故障"


def test_panel_image_is_redrawn_exactly(tmp_path):
    """面板圖用 data_factory/generators/golden_case_panel.py 畫：照預期結果重畫一次，畫面跟放進來的一模一樣。"""
    from data_factory.generators import golden_case_panel

    image = FIXTURE / step_of(load(), "M2")["input"]["image"]
    assert golden_case_panel.pixels(golden_case_panel.render(tmp_path / "panel.png")) == golden_case_panel.pixels(image)


def test_fault_analysis_is_run_by_a_supervisor():
    """故障分析只有主管可以執行（M3 的決定，docs/06 第 3 節），劇本的第 4 步也是主管。"""
    assert step_of(load(), "M3")["actor"] == "supervisor_a"


def m4_questions():
    rows = map(json.loads, (M4_RELEASE / "question_plan.jsonl").read_text(encoding="utf-8").splitlines())
    return {row["question_id"]: row for row in rows if row}


def test_m4_step_is_a_development_evaluation_question():
    """步驟 5 的問題就是 M4 評估題（開發用，不是鎖定測試）；要引用的文件和頁碼跟那一題一樣。"""
    m4 = step_of(load(), "M4")
    question = m4_questions().get(m4["input"].get("question_id"))
    assert question, "步驟 5 要寫明是哪一題 M4 評估題（question_id）"
    assert question["split"] == "development"
    assert (question["question"], question["expected_status"]) == (m4["input"]["question"],
                                                                     m4["expected"]["answer_status"])
    assert m4["expected"]["cite_documents"] == question["expected_document_ids"]
    # 組長 2026-10-07 選 A：Golden Case 只要求「至少引用第 64 頁」（第 90 頁 Service Test Mode 檢索前 5 段找不到）；
    # M4 評估題的預期頁碼不改（第 90 頁照樣算漏掉，Recall@5 照實），所以這裡是「子集合」不是「相等」
    golden_pages = m4["expected"]["pages_or_sections"]
    assert golden_pages == [{"document_id": "TRANE-RELIATEL-SERVICE-RT-SVD03N-EN", "page": 64,
                             "section": "Economizer Fault Detection and Diagnostics"}]
    assert all(page in question["expected_pages_or_sections"] for page in golden_pages)
    assert any("90" in item for item in m4["expected"]["must_see"]), "第 90 頁改成『有更好、沒有也算過』要寫在 must_see"


def test_rag_counterexample_is_a_development_evaluation_question():
    """「手冊沒有依據」的反例，就是 M4 評估題裡開發用、應該拒答（insufficient_evidence）的那一題。"""
    example = next(item for item in load()["counterexamples"] if item["kind"] == "rag_no_evidence")
    question = m4_questions().get(example["input"].get("question_id"))
    assert question, "反例要寫明是哪一題 M4 評估題（question_id）"
    assert question["split"] == "development"
    assert (question["question"], question["expected_status"]) == (example["input"]["question"],
                                                                     "insufficient_evidence")


def test_m1_expected_fields_are_intake_output_fields():
    """步驟 2 的預期欄位只用 M1 輸出的欄位名稱（docs/01 第 4.2 節；site_name 不是輸出欄位，地點名稱是畫面用共用名冊對出來顯示的，
    寫在 must_see）。影響程度「整層三十幾個人都受影響」的預期是 medium（M1 負責人 2026-10-08 用規則版重現後確認）。"""
    from app.modules.intake.draft import IntakeDraft

    expected = next(step for step in load()["steps"] if step["step"] == 2)["expected"]
    output_names = set(IntakeDraft(reporter_id="reporter_a").output_fields())
    assert set(expected["fields"]) <= output_names, f"不是 M1 輸出欄位：{sorted(set(expected['fields']) - output_names)}"
    assert expected["fields"]["impact_level"] == "medium"
    assert any("桃園辦公室" in item for item in expected["must_see"]), "地點名稱要寫在 must_see（畫面顯示）"


def test_m4_pending_confirmed_with_golden_flow():
    """M4 的 pending：定稿前在正式 Mac 用 Golden 流程（帶 M3 故障標籤）再確認 M4-Q-001、M4-Q-041。
    2026-10-11 確認：M3 規則版判 oa_damper_stuck；Q-001 grounded、引用第 64、144 頁；Q-041 拒答（insufficient_evidence）。
    確認完就從 pending 拿掉，README 記下日期和結果，免得之後的人以為還沒確認。"""
    case = load()
    assert not [item for item in case.get("pending", []) if item["owner"] == "M4"], "M4 的 pending 10/11 已確認，要拿掉"
    readme = (FIXTURE / "README.md").read_text(encoding="utf-8")
    assert "10/11" in readme and "Golden 流程" in readme and "第 64、144 頁" in readme, "README 要記下 10/11 的確認結果"


def test_photo_step_names_where_each_expectation_comes_from():
    """
    步驟 3 分三類核對（組長 10/16）：設備 RTU-02 是上傳時帶的關聯資料（不是 OCR 讀的）；警報碼和三個讀數是 M2 辨識的結構化輸出；
    「STATUS FAULT」只出現在辨識全文，M2 沒有 status 這個結構化欄位，所以不能寫成 OCR 欄位的預期。
    """
    expected = step_of(load(), "M2")["expected"]
    assert "status" not in expected, "FAULT 不是 M2 的結構化欄位，改寫在 full_text_contains"
    assert expected["full_text_contains"] == ["STATUS FAULT"]
    assert set(expected["sources"]) == {"asset_id", "alarm_code_and_readings", "full_text"}
    assert "上傳" in expected["sources"]["asset_id"]
    assert "辨識" in expected["sources"]["alarm_code_and_readings"]
    assert "全文" in expected["sources"]["full_text"]


def test_photo_readings_are_checked_with_their_units():
    """
    閔暄 10/16 在 #105 建議讀數連單位一起比：每個讀數都有單位，跟畫面板圖用的單位一致。
    畫圖程式（data_factory/generators）在 M2 驗收固定方法的程式指紋裡（#110），所以不改它，只核對兩邊一樣。
    """
    from data_factory.generators import golden_case_panel

    expected = step_of(load(), "M2")["expected"]
    assert expected["reading_units"] == {"SAT": "C", "OAD": "%", "RAT": "C"}
    assert set(expected["reading_units"]) == set(expected["readings"])
    assert {item["name"]: item["unit"] for item in golden_case_panel.panel_values()["readings"]} == expected["reading_units"]
    assert golden_case_panel.UNITS == expected["reading_units"], "畫面板圖的單位要跟預期結果一樣"
    assert "單位" in expected["sources"]["alarm_code_and_readings"]


def test_golden_case_is_final():
    """組長 2026-10-17 依 M2 負責人在 #105 的確認定稿：status=final、version=final-1、pending 清空，README 寫明。"""
    case = load()
    assert (case["status"], case["version"], case.get("pending", [])) == ("final", "final-1", [])
    readme = (FIXTURE / "README.md").read_text(encoding="utf-8")
    assert readme.splitlines()[0] == "# Golden Case 001（定稿 final-1）"
    assert "#105" in readme and "2026-10-17" in readme and "草稿" not in readme.split("\n## ")[0]
