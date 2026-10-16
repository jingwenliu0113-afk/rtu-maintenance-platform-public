"""
M2 第二次獨立驗收（acceptance-v002，組長 2026-10-16 定案）的新畫面與拍攝清單｜測試

- 20 個可讀畫面：10 個直接輸出成乾淨圖、10 個給手機拍；內容各不相同，至少 15 個有警報碼
- 不照搬既有資料：警報碼都是沒用過的新代碼，外氣風門開度避開 draft-v001 產生器用過的 5／22／35／48（所以整張內容一定不同）
- 10 張不可讀／無關照片的拍攝要求：嚴重模糊、過曝、截斷、反光蓋字、空白螢幕各至少 1 張，至少 2 張與設備無關
- 同一個畫面拍出來的照片標同一個 source_scene_id；標註格式跟 draft-v001 一樣（docs/02 第 6.3 節）
- 重畫一次跟提交的檔案一模一樣

不需要資料庫。
    pytest tests/data_factory/test_m2_acceptance_targets.py -q
"""

import json
from collections import Counter
from pathlib import Path

from data_factory.generators import generate_m2, generate_m2_acceptance as gen

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "data_factory/releases/acceptance-v002/m2"


def committed_rows() -> list[dict]:
    return [json.loads(line) for line in (DATASET / "labels.jsonl").read_text(encoding="utf-8").splitlines() if line]


def test_twenty_different_readable_screens_with_at_least_fifteen_alarms():
    screens = gen.screens()
    assert len(screens) == 20
    assert [screen["use"] for screen in screens].count("clean") == 10
    assert [screen["use"] for screen in screens].count("phone") == 10
    texts = [screen["annotation"]["normalized_text"] for screen in screens]
    assert len(set(texts)) == 20, "20 個畫面的內容都要不同"
    assert sum(screen["values"]["alarm_code"] is not None for screen in screens) >= 15


def test_screens_do_not_copy_existing_content():
    """既有設備代碼、單一讀值可以重複，但整張內容組合不能照搬（定案方案第 1 節）。"""
    used_alarms = set(generate_m2.DEV_ALARMS) | set(generate_m2.HOLDOUT_ALARMS) | {"E23"}
    for screen in gen.screens():
        values = screen["values"]
        assert values["alarm_code"] not in used_alarms - {None}
        oad = next(item["value"] for item in values["readings"] if item["name"] == "OAD")
        assert oad not in gen.EXISTING_OAD_VALUES, "OAD 避開 draft-v001 產生器用過的值，整張內容就一定不同"
    assert gen.EXISTING_OAD_VALUES == {5, 22, 35, 48}


def test_alarm_codes_are_new_and_fit_the_parser():
    from app.modules.evidence_ocr.parsing import parse_words  # noqa: F401  解析規則存在
    for code in gen.NEW_ALARMS:
        assert len(code) == 3 and code[0] == "E" and code[1:].isdigit()
    assert not set(gen.NEW_ALARMS) & {"E05", "E07", "E12"}, "ReliaTel 手冊裡真的有的錯誤碼不用"


def test_committed_images_are_redrawn_exactly(tmp_path):
    rows = gen.generate(tmp_path)
    for path in sorted((DATASET / "images" / "clean").glob("*.png")) + sorted((DATASET / "capture_targets").glob("*.png")):
        redrawn = tmp_path / path.relative_to(DATASET)
        assert redrawn.read_bytes() == path.read_bytes(), path.name
    assert rows == committed_rows(), "labels.jsonl 跟產生器的輸出一樣"


def test_plan_has_thirty_rows_in_three_kinds():
    rows = committed_rows()
    assert Counter(row["kind"] for row in rows) == {"clean_generated": 10, "phone_recapture": 10, "negative": 10}
    assert len({row["image_id"] for row in rows}) == 30
    assert all(row["split"] == gen.DATASET_ID for row in rows)
    readable = [row for row in rows if row["quality_status"] == "readable"]
    assert len(readable) == 20 and sum(row["ground_truth"]["alarm_code"] is not None for row in readable) >= 15


def test_clean_rows_are_ready_but_still_need_human_review():
    for row in committed_rows():
        if row["kind"] == "clean_generated":
            assert row["file_status"] == "ready" and (DATASET / row["file_path"]).is_file()
            assert row["manual_review"]["status"] == "pending", "乾淨圖也要閔暄核對後才算確認"
            truth = row["ground_truth"]
            assert truth["screen_region"] and truth["text_regions"] and truth["normalized_text"]


def test_phone_rows_wait_for_capture_with_answers_from_their_target():
    targets = {screen["image_id"]: screen for screen in gen.screens() if screen["use"] == "phone"}
    rows = [row for row in committed_rows() if row["kind"] == "phone_recapture"]
    assert len(rows) == 10
    conditions = set()
    for row in rows:
        assert row["file_status"] == "pending_capture" and not (DATASET / row["file_path"]).exists()
        assert (DATASET / row["capture_target_path"]).is_file()
        screen = targets[row["image_id"]]
        assert row["ground_truth"]["normalized_text"] == screen["annotation"]["normalized_text"]
        assert row["ground_truth"]["screen_region"] is None, "螢幕四角等拍好後在 label_app 標"
        assert row["source_scene_id"] == screen["source_scene_id"]
        conditions.add((row["capture"]["angle"], row["capture"]["distance"], row["capture"]["light"]))
    assert len(conditions) == 10, "10 張的角度、遠近、光線組合都不同"


def test_negative_requirements_cover_every_kind():
    rows = [row for row in committed_rows() if row["kind"] == "negative"]
    kinds = Counter(row["negative_kind"] for row in rows)
    assert all(kinds[kind] >= 1 for kind in ("blur", "overexposed", "cropped", "glare", "blank"))
    assert kinds["unrelated"] >= 2
    for row in rows:
        assert row["file_status"] == "pending_capture"
        assert row["quality_status"] == ("unrelated" if row["negative_kind"] == "unrelated" else "needs_recapture")
        assert row["ground_truth"]["alarm_code"] is None and row["ground_truth"]["readings"] == []
        assert row["capture"]["instruction"]
    phone_sources = {row["source_scene_id"] for row in committed_rows() if row["kind"] == "phone_recapture"}
    for row in rows:
        if row.get("capture_target_path", "").startswith("capture_targets/m2acc_target_"):   # 拍某一個目標畫面的負例，跟那個畫面同一個來源
            assert row["source_scene_id"] in phone_sources


def test_dataset_is_separate_from_draft_v001():
    assert DATASET.is_dir() and DATASET.parent.name == gen.DATASET_ID
    assert not (ROOT / "data_factory/releases/draft-v001/m2" / "images" / "acceptance").exists()
