"""
M2 第二次獨立驗收（acceptance-v002，組長 2026-10-16 定案）的新畫面與拍攝清單｜測試

- 20 個可讀畫面：10 個直接輸出成乾淨圖、10 個給手機拍；內容各不相同，至少 15 個有警報碼
- 不照搬既有資料：警報碼都是沒用過的新代碼，外氣風門開度避開 draft-v001 產生器用過的 5／22／35／48（所以整張內容一定不同）
- 10 張不可讀／無關照片的拍攝要求：嚴重模糊、過曝、截斷、反光蓋字、空白螢幕各至少 1 張，至少 2 張與設備無關
- 同一個畫面拍出來的照片標同一個 source_scene_id；標註格式跟 draft-v001 一樣（docs/02 第 6.3 節）
- 重畫一次跟提交的檔案一模一樣：圖片逐 byte 比對；標註骨架比對 #107 提交時的 SHA-256（SKELETON_SHA256）
- 拍照、標註、固定方法、封存之後也照樣成立：骨架的性質用新畫的骨架檢查，提交的 labels.jsonl 只檢查標註不會改的欄位
  （不會因為閔暄標好就讓測試失敗、逼人重畫）
- 防覆寫：輸出資料夾已經有任何資料（圖片、人工標註、固定方法、封存紀錄）就拒絕，原檔一個 byte 都不變；
  也不能輸出到 data_factory/releases/acceptance-v002 裡面。重畫只能寫到新的空資料夾

不需要資料庫。
    pytest tests/data_factory/test_m2_acceptance_targets.py -q
"""

import hashlib
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

from data_factory.generators import generate_m2, generate_m2_acceptance as gen

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "data_factory/releases/acceptance-v002/m2"


# #107 提交的標註骨架（還沒拍照、還沒標註）的 SHA-256。之後 labels.jsonl 會因人工標註改變，這個值不跟著改
SKELETON_SHA256 = "940a8e2122c9118fc960177d025b14d5229de81aabb7bf7b6f419d4b4abe9978"
# 拍照、標註都不會改的欄位（label_app／label_sheet 只改檔案路徑、品質、螢幕四角、文字框、核對狀態）
PLAN_FIELDS = ("image_id", "kind", "split", "capture_batch", "source_scene_id", "screen_template_id",
               "negative_kind", "negative_kind_fixed", "capture", "capture_target_path")


def committed_rows() -> list[dict]:
    return [json.loads(line) for line in (DATASET / "labels.jsonl").read_text(encoding="utf-8").splitlines() if line]


@pytest.fixture(scope="module")
def skeleton(tmp_path_factory):
    """在暫存區新畫一份（新的空資料夾）：回傳 (資料夾, 30 筆標註骨架)。"""
    folder = tmp_path_factory.mktemp("skeleton") / "m2"
    return folder, gen.generate(folder)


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


def test_committed_images_are_redrawn_exactly(skeleton):
    folder, _ = skeleton
    pngs = lambda base: sorted(path.relative_to(base) for sub in ("images/clean", "capture_targets") for path in (base / sub).glob("*.png"))
    assert pngs(DATASET) == pngs(folder) and len(pngs(folder)) == 21
    for relative in pngs(DATASET):
        assert (folder / relative).read_bytes() == (DATASET / relative).read_bytes(), relative.name
    assert hashlib.sha256((folder / "labels.jsonl").read_bytes()).hexdigest() == SKELETON_SHA256, "標註骨架跟 #107 提交的一樣"


def test_committed_labels_keep_the_plan(skeleton):
    """提交的 labels.jsonl（拍照、標註後也一樣）：同樣 30 筆，拍攝計畫的欄位沒被改。"""
    _, rows = skeleton
    planned = {row["image_id"]: row for row in rows}
    committed = committed_rows()
    assert [row["image_id"] for row in committed] == list(planned)
    for row in committed:
        for field in PLAN_FIELDS:
            assert row.get(field) == planned[row["image_id"]].get(field), (row["image_id"], field)
    for row in committed:
        if row["kind"] == "clean_generated":
            assert row["file_path"] == planned[row["image_id"]]["file_path"] and (DATASET / row["file_path"]).is_file()
        if row.get("capture_target_path"):
            assert (DATASET / row["capture_target_path"]).is_file()


def test_plan_has_thirty_rows_in_three_kinds(skeleton):
    _, rows = skeleton
    assert Counter(row["kind"] for row in rows) == {"clean_generated": 10, "phone_recapture": 10, "negative": 10}
    assert len({row["image_id"] for row in rows}) == 30
    assert all(row["split"] == gen.DATASET_ID for row in rows)
    readable = [row for row in rows if row["quality_status"] == "readable"]
    assert len(readable) == 20 and sum(row["ground_truth"]["alarm_code"] is not None for row in readable) >= 15


def test_clean_rows_are_ready_but_still_need_human_review(skeleton):
    folder, rows = skeleton
    for row in rows:
        if row["kind"] == "clean_generated":
            assert row["file_status"] == "ready" and (folder / row["file_path"]).is_file()
            assert row["manual_review"]["status"] == "pending", "乾淨圖也要閔暄核對後才算確認"
            truth = row["ground_truth"]
            assert truth["screen_region"] and truth["text_regions"] and truth["normalized_text"]


def test_phone_rows_wait_for_capture_with_answers_from_their_target(skeleton):
    folder, all_rows = skeleton
    targets = {screen["image_id"]: screen for screen in gen.screens() if screen["use"] == "phone"}
    rows = [row for row in all_rows if row["kind"] == "phone_recapture"]
    assert len(rows) == 10
    conditions = set()
    for row in rows:
        assert row["file_status"] == "pending_capture" and not (folder / row["file_path"]).exists()
        assert (folder / row["capture_target_path"]).is_file()
        screen = targets[row["image_id"]]
        assert row["ground_truth"]["normalized_text"] == screen["annotation"]["normalized_text"]
        assert row["ground_truth"]["screen_region"] is None, "螢幕四角等拍好後在 label_app 標"
        assert row["source_scene_id"] == screen["source_scene_id"]
        conditions.add((row["capture"]["angle"], row["capture"]["distance"], row["capture"]["light"]))
    assert len(conditions) == 10, "10 張的角度、遠近、光線組合都不同"


def test_negative_requirements_cover_every_kind(skeleton):
    _, all_rows = skeleton
    rows = [row for row in all_rows if row["kind"] == "negative"]
    kinds = Counter(row["negative_kind"] for row in rows)
    assert all(kinds[kind] >= 1 for kind in ("blur", "overexposed", "cropped", "glare", "blank"))
    assert kinds["unrelated"] >= 2
    for row in rows:
        assert row["file_status"] == "pending_capture"
        assert row["quality_status"] == ("unrelated" if row["negative_kind"] == "unrelated" else "needs_recapture")
        assert row["ground_truth"]["alarm_code"] is None and row["ground_truth"]["readings"] == []
        assert row["capture"]["instruction"]
    phone_sources = {row["source_scene_id"] for row in all_rows if row["kind"] == "phone_recapture"}
    for row in rows:
        if row.get("capture_target_path", "").startswith("capture_targets/m2acc_target_"):   # 拍某一個目標畫面的負例，跟那個畫面同一個來源
            assert row["source_scene_id"] in phone_sources


def test_dataset_is_separate_from_draft_v001():
    assert DATASET.is_dir() and DATASET.parent.name == gen.DATASET_ID
    assert not (ROOT / "data_factory/releases/draft-v001/m2" / "images" / "acceptance").exists()


# ---------------------------------------------------------------------------
# 防覆寫（組長 2026-10-17 審查 #107：generate() 會直接覆寫圖片和 labels.jsonl，重跑可能清掉人工標註）
# ---------------------------------------------------------------------------

def snapshot(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


@pytest.fixture
def labeled_copy(tmp_path):
    """複製一份提交的資料夾，模擬閔暄已經拍好、標好，組長也固定方法、封存過。"""
    folder = tmp_path / "acceptance-v002" / "m2"
    shutil.copytree(DATASET, folder)
    rows = committed_rows()
    for row in rows:
        if row["image_id"] == "M2-ACC2-PHONE-11":
            row["file_status"] = "ready"
            row["ground_truth"]["screen_region"] = [[40, 30], [1200, 30], [1200, 700], [40, 700]]
            row["manual_review"] = {"status": "confirmed", "reviewer": "閔暄"}
    (folder / "labels.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    (folder / "images" / "phone").mkdir(parents=True, exist_ok=True)
    (folder / "images" / "phone" / "m2acc_phone_11.jpeg").write_bytes(b"\xff\xd8 real photo \xff\xd9")
    (folder / "METHOD_LOCK.json").write_text('{"locked_by": "組長"}\n', encoding="utf-8")
    (folder / "SEALED.json").write_text('{"sealed_by": "組長"}\n', encoding="utf-8")
    return folder


def test_generate_refuses_a_labeled_folder_and_keeps_every_file(labeled_copy):
    before = snapshot(labeled_copy)
    with pytest.raises(gen.OutputRefused):
        gen.generate(labeled_copy)
    assert snapshot(labeled_copy) == before, "圖片、人工標註、固定方法、封存紀錄都不能被改"


@pytest.mark.parametrize("name", ["labels.jsonl", "METHOD_LOCK.json", "SEALED.json",
                                  "images/phone/m2acc_phone_11.jpeg", "capture_targets/m2acc_target_11.png"])
def test_any_existing_file_is_enough_to_refuse(labeled_copy, tmp_path, name):
    folder = tmp_path / "only"
    (folder / name).parent.mkdir(parents=True)
    shutil.copyfile(labeled_copy / name, folder / name)
    before = snapshot(folder)
    with pytest.raises(gen.OutputRefused):
        gen.generate(folder)
    assert snapshot(folder) == before, "只有一個檔也拒絕，不多寫也不覆寫"


def test_checks_before_drawing_anything(labeled_copy, monkeypatch):
    """寫入前先檢查：拒絕時連畫面都還沒開始畫。"""
    monkeypatch.setattr(gen, "screens", lambda: pytest.fail("已有資料，不應該開始畫"))
    with pytest.raises(gen.OutputRefused):
        gen.generate(labeled_copy)


def test_refuses_any_folder_inside_the_release(labeled_copy, monkeypatch):
    """就算是空的子資料夾，也不能寫進 acceptance-v002（會混進正式資料夾）。"""
    monkeypatch.setattr(gen, "RELEASE_DIR", labeled_copy.parent)
    before = snapshot(labeled_copy.parent)
    for folder in (labeled_copy / "redraw", labeled_copy.parent / "m2_redraw"):
        with pytest.raises(gen.OutputRefused):
            gen.generate(folder)
        assert not folder.exists()
    assert snapshot(labeled_copy.parent) == before


def test_writes_into_a_new_folder(tmp_path):
    gen.generate(tmp_path / "new" / "m2")
    assert hashlib.sha256((tmp_path / "new" / "m2" / "labels.jsonl").read_bytes()).hexdigest() == SKELETON_SHA256


def test_cli_needs_a_new_empty_folder(labeled_copy, monkeypatch, capsys):
    monkeypatch.setattr(gen, "screens", lambda: pytest.fail("不應該開始畫"))
    monkeypatch.setattr(sys, "argv", ["generate_m2_acceptance"])
    with pytest.raises(SystemExit) as error:
        gen.main()
    assert error.value.code == 2, "沒有指定 --out 就不執行（不會寫到提交的資料夾）"
    before = snapshot(labeled_copy)
    monkeypatch.setattr(sys, "argv", ["generate_m2_acceptance", "--out", str(labeled_copy)])
    assert gen.main() == 1
    assert "已有資料" in capsys.readouterr().err
    assert snapshot(labeled_copy) == before
