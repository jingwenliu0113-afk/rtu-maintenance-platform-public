"""
標註工具（labeling.py、label_app、label_sheet）也能用在第二次獨立驗收的新批次（data_factory/releases/acceptance-v002/m2）：
- 負例種類照拍攝清單固定（negative_kind_fixed）：過曝、截斷也照實記，不在標註頁改成 draft-v001 的三種替換類別
- 標好後 capture_batch 還是 acceptance-v002（不會被改成 development／holdout）
- 拍某一個目標畫面的負例，全螢幕顯示時用那個目標
- label_app、label_sheet 可以用 --labels 指定新批次的 labels.jsonl
- 截斷負例（NEG-24，照清單只拍到螢幕一角）可以如實標「沒有完整四角」，完成標註、核對、封存，不用捏造角點；
  其他照片點角的規定（要點滿 4 個、要在照片裡、順序對）照舊
- 完整流程不跳步：合成照片在標註頁標好 → 匯出 Excel 核對表 → 填核對者與 V → 用指令匯回成 approved → 整批封存。
  「能不能確認」跟「標註進度」的顯示文字分開判斷；沒拍、沒標、重複的照片照樣擋下
標註骨架用產生器在暫存區新畫一份（提交的 labels.jsonl 之後會被人工標註改掉，測試不跟著變），照片用假檔，不碰真的資料夾。

    pytest app/modules/evidence_ocr/tests/test_labeling_acceptance_v002.py -q
"""

import json
import sys
import tempfile
import types
from functools import cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.modules.evidence_ocr import acceptance, label_app, label_sheet, labeling, xlsx
from app.modules.evidence_ocr.tests.m2_fixtures import PHOTO_SIZE, jpeg
from data_factory.generators import generate_m2_acceptance

ROOT = Path(__file__).resolve().parents[4]
DATASET = ROOT / "data_factory/releases/acceptance-v002/m2"
CORNERS = [[44, 40], [1236, 40], [1236, 680], [44, 680]]


@cache
def skeleton() -> dict[str, dict]:
    with tempfile.TemporaryDirectory() as folder:
        return {item["image_id"]: item for item in generate_m2_acceptance.generate(Path(folder) / "m2")}


def row(image_id: str) -> dict:
    return labeling.copy_row(skeleton()[image_id])


def test_fixed_negative_kinds_are_kept():
    for image_id, kind in (("M2-ACC2-NEG-23", "overexposed"), ("M2-ACC2-NEG-24", "cropped"), ("M2-ACC2-NEG-25", "glare")):
        negative = row(image_id)
        assert not labeling.chooses_replacement_kind(negative), "新批次的負例種類照拍攝清單，不用選"
        updated, problems = labeling.apply_photo_label(negative, f"images/negative/{image_id}.jpeg", CORNERS, *PHOTO_SIZE)
        assert problems == []
        assert (updated["negative_kind"], updated["quality_status"], updated["quality_issues"]) == (
            kind, "needs_recapture", [kind])


def test_capture_batch_stays_acceptance_v002():
    phone, problems = labeling.apply_photo_label(row("M2-ACC2-PHONE-12"), "images/phone/m2acc_phone_12.jpeg",
                                                 CORNERS, *PHOTO_SIZE, quality_status="readable")
    assert problems == [] and phone["capture_batch"] == "acceptance-v002"
    assert phone["ground_truth"]["bbox_pending_human_label"] is False and phone["ground_truth"]["screen_region"] == CORNERS
    assert all(reading["bbox"] for reading in phone["ground_truth"]["readings"])
    negative, problems = labeling.apply_photo_label(row("M2-ACC2-NEG-28"), "images/negative/m2acc_negative_28.jpeg",
                                                    None, *PHOTO_SIZE)
    assert problems == [] and negative["capture_batch"] == "acceptance-v002"


def test_negative_of_a_target_displays_that_target():
    assert labeling.display_target(DATASET, row("M2-ACC2-NEG-23")) == DATASET / "capture_targets/m2acc_target_13.png"
    assert labeling.display_target(DATASET, row("M2-ACC2-NEG-27")) == DATASET / "capture_targets/m2acc_blank_27.png"
    assert labeling.display_target(DATASET, row("M2-ACC2-NEG-26")) is None, "螢幕關掉的那張不用顯示目標"


def test_label_app_can_open_another_labels_file(monkeypatch):
    opened = {}
    monkeypatch.setattr(label_app, "create_app", lambda labels: opened.setdefault("labels", labels) or "app")
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **options: opened.update(app=app)))
    monkeypatch.setattr(sys, "argv", ["label_app", "--labels", str(DATASET / "labels.jsonl")])
    assert label_app.main() == 0
    assert opened["labels"] == DATASET / "labels.jsonl"


def test_label_sheet_exports_the_new_batch(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["label_sheet", "export", "--labels", str(DATASET / "labels.jsonl"),
                                      "--out", str(tmp_path)])
    assert label_sheet.main() == 0
    sheets = list(tmp_path.glob("*.xlsx"))
    assert [sheet.name for sheet in sheets] == ["影像標註_acceptance-v002.xlsx"]


# ---------------------------------------------------------------------------
# 截斷負例沒有完整四角（組長 2026-10-17 審查 #107）
# ---------------------------------------------------------------------------

CROPPED = "M2-ACC2-NEG-24"
CROPPED_PHOTO = "images/negative/m2acc_negative_24.jpeg"


def test_cropped_negative_can_be_labeled_without_full_corners():
    negative = row(CROPPED)
    assert labeling.allows_missing_corners(negative)
    updated, problems = labeling.apply_photo_label(negative, CROPPED_PHOTO, None, *PHOTO_SIZE, no_full_corners=True)
    assert problems == []
    truth = updated["ground_truth"]
    assert truth["screen_region"] is None and truth["screen_region_status"] == labeling.NOT_FULLY_VISIBLE == "not_fully_visible"
    assert updated["file_status"] == "ready" and labeling.is_labeled(updated)
    assert (updated["negative_kind"], updated["quality_status"], updated["quality_issues"]) == (
        "cropped", "needs_recapture", ["cropped"])
    assert updated["manual_review"]["status"] == "pending", "存檔不會改成已確認"


def test_corner_rules_stay_for_everything_else():
    negative = row(CROPPED)
    _, problems = labeling.apply_photo_label(negative, CROPPED_PHOTO, None, *PHOTO_SIZE)
    assert problems == ["要點滿螢幕的 4 個角"], "沒勾「沒有完整四角」又沒點角：照舊擋"
    outside = [[-400, 40], [1236, 40], [1236, 680], [-400, 680]]
    _, problems = labeling.apply_photo_label(negative, CROPPED_PHOTO, outside, *PHOTO_SIZE)
    assert any("照片外面" in problem for problem in problems), "不能把角點在照片外面（不捏造角點）"
    _, problems = labeling.apply_photo_label(negative, CROPPED_PHOTO, CORNERS, *PHOTO_SIZE, no_full_corners=True)
    assert problems and "不用點角" in problems[0]
    for image_id, status in (("M2-ACC2-NEG-23", None), ("M2-ACC2-NEG-28", None), ("M2-ACC2-PHONE-12", "readable")):
        _, problems = labeling.apply_photo_label(row(image_id), "images/x.jpeg", None, *PHOTO_SIZE,
                                                 quality_status=status, no_full_corners=True)
        assert any("截斷" in problem for problem in problems), f"{image_id}：只有截斷的負例可以選「沒有完整四角」"
    draft = {**row(CROPPED), "negative_kind_fixed": False}
    assert not labeling.allows_missing_corners(draft), "draft-v001 的合成截斷圖要換成模糊／反光／傾斜實拍，不適用"


def test_clicking_the_corners_later_clears_the_mark():
    first, _ = labeling.apply_photo_label(row(CROPPED), CROPPED_PHOTO, None, *PHOTO_SIZE, no_full_corners=True)
    second, problems = labeling.apply_photo_label(first, CROPPED_PHOTO, CORNERS, *PHOTO_SIZE)
    assert problems == [] and second["ground_truth"]["screen_region"] == CORNERS
    assert "screen_region_status" not in second["ground_truth"]


@pytest.fixture
def batch(tmp_path):
    """暫存區新畫一份新批次骨架，放一張照清單拍的截斷照片（合成 JPEG，不是正式照片）。"""
    folder = tmp_path / "m2"
    generate_m2_acceptance.generate(folder)
    (folder / CROPPED_PHOTO).parent.mkdir(parents=True)
    (folder / CROPPED_PHOTO).write_bytes(jpeg(filler=b"cropped corner of the panel"))
    return folder


def saved_row(folder: Path, image_id: str) -> dict:
    return next(item for item in labeling.load_rows(folder / "labels.jsonl") if item["image_id"] == image_id)


def test_label_page_flow_for_the_cropped_photo(batch):
    client = TestClient(label_app.create_app(batch / "labels.jsonl"))
    page = client.get(f"/photo/{CROPPED}")
    assert page.status_code == 200 and "沒有完整四角" in page.text and 'name="no_full_corners"' in page.text
    assert "截斷（合成，待換實拍）" not in page.text, "新批次是實拍，不顯示 draft-v001 的「待換實拍」"
    form = {"corners": "null", "width": str(PHOTO_SIZE[0]), "height": str(PHOTO_SIZE[1])}
    refused = client.post(f"/photo/{CROPPED}", data=form, follow_redirects=False)
    assert refused.status_code == 422 and "要點滿螢幕的 4 個角" in refused.text
    assert saved_row(batch, CROPPED)["file_status"] == "pending_capture", "沒勾也沒點角：不存"
    saved = client.post(f"/photo/{CROPPED}", data={**form, "no_full_corners": "1"}, follow_redirects=False)
    assert saved.status_code == 303
    labeled = saved_row(batch, CROPPED)
    assert labeled["file_status"] == "ready" and labeled["ground_truth"]["screen_region"] is None
    assert labeled["ground_truth"]["screen_region_status"] == "not_fully_visible"
    again = client.get(f"/photo/{CROPPED}")
    assert '"no_full_corners": true' in again.text, "重新打開這張，「沒有完整四角」還是勾著"
    assert "已標" in client.get("/").text
    progress = label_sheet.to_sheet_row(labeled, batch, {})["標註進度"]
    assert progress.startswith("可以核對") and "沒有完整四角" in progress, "核對表看得出這張沒有螢幕四角"


# ---------------------------------------------------------------------------
# 完整流程：標註頁 → 匯出核對表 → 填核對者與 V → 匯回 → 封存（組長 2026-10-17 複查 90f338e）
# ---------------------------------------------------------------------------

def put_photo(folder: Path, row: dict, content: bytes | None = None) -> None:
    path = folder / row["file_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content or jpeg(filler=row["image_id"].encode()))


def label_on_page(client: TestClient, row: dict) -> None:
    """照標註頁的操作存一張：手機照點 4 個角；非設備畫面不用點；截斷的勾「沒有完整四角」；其他負例點 4 個角。"""
    form = {"width": str(PHOTO_SIZE[0]), "height": str(PHOTO_SIZE[1]), "corners": json.dumps(CORNERS)}
    if row["kind"] == "phone_recapture":
        form["quality_status"] = "readable"
    elif row.get("negative_kind") == "unrelated":
        form["corners"] = "null"
    elif row.get("negative_kind") == "cropped":
        form.update(corners="null", no_full_corners="1")
    response = client.post(f"/photo/{row['image_id']}", data=form, follow_redirects=False)
    assert response.status_code == 303, (row["image_id"], response.text[:500])


def run_sheet(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["label_sheet", *map(str, argv)])
    return label_sheet.main()


def confirm_in_excel(path: Path, image_ids: set[str] | None = None) -> list[dict]:
    """模擬在 Excel 填「核對者」、選「已確認 V」後存檔。"""
    rows = label_sheet.read_sheet(path)[0]
    for item in rows:
        if image_ids is None or item["圖片編號"] in image_ids:
            item.update(核對者="閔暄（測試）", 已確認="V")
    xlsx.write_workbook(path, tuple(rows[0]), rows)
    return rows


def test_full_flow_label_export_confirm_import_and_seal(batch, monkeypatch):
    labels = batch / "labels.jsonl"
    client = TestClient(label_app.create_app(labels))
    for item in labeling.load_rows(labels):
        if item["kind"] != "clean_generated":
            if item["image_id"] != CROPPED:
                put_photo(batch, item)
            label_on_page(client, item)
    assert run_sheet(monkeypatch, "export", "--labels", labels, "--out", batch / "review") == 0
    sheet = batch / "review" / "影像標註_acceptance-v002.xlsx"
    shown = confirm_in_excel(sheet)
    assert len(shown) == 30
    assert "沒有完整四角" in next(item for item in shown if item["圖片編號"] == CROPPED)["標註進度"]
    assert run_sheet(monkeypatch, "import", "--labels", labels, sheet) == 0, "合法標註的 30 張都要能匯回成已確認"
    rows = labeling.load_rows(labels)
    assert all(item["manual_review"]["status"] == "approved" for item in rows)
    cropped = next(item for item in rows if item["image_id"] == CROPPED)
    assert cropped["ground_truth"]["screen_region"] is None and cropped["ground_truth"]["screen_region_status"] == "not_fully_visible"
    acceptance.freeze_method("組長", dataset_dir=batch, collect=lambda: {"code": {"dirty": []}, "model": {}, "environment": {}},
                             warm_up=lambda runners: {"method_versions": {}, "paddle": {"status": "ok"}}, runners={})
    sealed = acceptance.seal("組長", dataset_dir=batch)
    assert CROPPED_PHOTO in sealed["files"] and len(sealed["files"]) == 30


def test_unready_photos_still_cannot_be_confirmed(batch, monkeypatch):
    """沒拍、沒標、重複的照樣不能確認；同一份核對表裡合法的「沒有完整四角」那張不在問題裡。整批都不寫入。"""
    labels = batch / "labels.jsonl"
    client = TestClient(label_app.create_app(labels))
    rows = {item["image_id"]: item for item in labeling.load_rows(labels)}
    put_photo(batch, rows["M2-ACC2-PHONE-11"])                       # 拍了、還沒標
    put_photo(batch, rows["M2-ACC2-NEG-21"])                         # 拍了、還沒標
    put_photo(batch, rows["M2-ACC2-NEG-22"], b"same photo")
    put_photo(batch, rows["M2-ACC2-NEG-23"], b"same photo")          # 跟 22 一模一樣
    for image_id in ("M2-ACC2-NEG-22", "M2-ACC2-NEG-23", CROPPED):
        label_on_page(client, rows[image_id])
    assert run_sheet(monkeypatch, "export", "--labels", labels, "--out", batch / "review") == 0
    sheet = batch / "review" / "影像標註_acceptance-v002.xlsx"
    confirm_in_excel(sheet, {"M2-ACC2-PHONE-11", "M2-ACC2-PHONE-12", "M2-ACC2-NEG-21", "M2-ACC2-NEG-23", CROPPED})
    before = labels.read_bytes()
    _, _, problems, _ = label_sheet.import_sheets([sheet], labels)
    expected = {"M2-ACC2-PHONE-11": "螢幕範圍還沒標", "M2-ACC2-PHONE-12": "還沒拍", "M2-ACC2-NEG-21": "照片還沒標",
                "M2-ACC2-NEG-23": "重複圖"}
    for image_id, message in expected.items():
        assert any(problem.startswith(image_id) and message in problem for problem in problems), (image_id, problems)
    assert not any(problem.startswith(CROPPED) for problem in problems), "合法的沒有完整四角可以確認"
    assert labels.read_bytes() == before, "有擋下的就整批不寫入"
