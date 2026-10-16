"""
標註工具（labeling.py、label_app、label_sheet）也能用在第二次獨立驗收的新批次（data_factory/releases/acceptance-v002/m2）：
- 負例種類照拍攝清單固定（negative_kind_fixed）：過曝、截斷也照實記，不在標註頁改成 draft-v001 的三種替換類別
- 標好後 capture_batch 還是 acceptance-v002（不會被改成 development／holdout）
- 拍某一個目標畫面的負例，全螢幕顯示時用那個目標
- label_app、label_sheet 可以用 --labels 指定新批次的 labels.jsonl
標註骨架用產生器在暫存區新畫一份（提交的 labels.jsonl 之後會被人工標註改掉，測試不跟著變），照片用假檔，不碰真的資料夾。

    pytest app/modules/evidence_ocr/tests/test_labeling_acceptance_v002.py -q
"""

import sys
import tempfile
import types
from functools import cache
from pathlib import Path

from app.modules.evidence_ocr import label_app, label_sheet, labeling
from app.modules.evidence_ocr.tests.m2_fixtures import PHOTO_SIZE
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
