"""
M2 標註共用邏輯（labeling.py）：透視轉換、點角檢查、存回標註、找照片、重複圖、GPS。

    pytest app/modules/evidence_ocr/tests/test_labeling.py -q
"""

from pathlib import Path

import pytest

from data_factory.generators.generate_m2 import LAYOUTS

from app.modules.evidence_ocr import labeling
from app.modules.evidence_ocr.tests.m2_fixtures import (FRAME_A, PHOTO_CORNERS, PHOTO_SIZE, jpeg, make_release,
                                                        negative_row, phone_row)


def test_screen_frame_comes_from_generator_layouts():
    x, y, w, h = LAYOUTS["A"]["frame"]
    assert labeling.screen_frame(phone_row()) == [[x, y], [x + w, y], [x + w, y + h], [x, y + h]] == FRAME_A
    holdout = {**phone_row(), "screen_template_id": "B4"}
    x, y, w, h = LAYOUTS["B"]["frame"]
    assert labeling.screen_frame(holdout)[0] == [x, y], "B 版面看第一個字母"


def test_homography_maps_the_four_corners_exactly():
    tilted = [[130, 95], [1180, 60], [1210, 700], [100, 650]]
    h = labeling.homography(FRAME_A, tilted)
    for (x, y), (u, v) in zip(FRAME_A, tilted):
        px, py = labeling.project(h, x, y)
        assert px == pytest.approx(u, abs=1e-6) and py == pytest.approx(v, abs=1e-6)


def test_project_box_takes_outer_box_and_clips_to_photo():
    h = labeling.homography(FRAME_A, PHOTO_CORNERS)   # 放大兩倍
    assert labeling.project_box(h, [55, 190, 232, 211], *PHOTO_SIZE) == [110, 380, 464, 422]
    shifted = labeling.homography(FRAME_A, [[x + 900, y] for x, y in PHOTO_CORNERS])
    assert labeling.project_box(shifted, [335, 190, 476, 211], *PHOTO_SIZE)[2] == PHOTO_SIZE[0], "超出照片的切掉"


def test_homography_rejects_degenerate_points():
    with pytest.raises(ValueError):
        labeling.homography([[0, 0]] * 4, PHOTO_CORNERS)


@pytest.mark.parametrize("corners, message", [
    ([[44, 40], [1236, 40], [1236, 680]], "4 個角"),
    ([[44, 40], [44, 680], [1236, 680], [1236, 40]], "順序"),         # 逆時針
    ([[44, 40], [1236, 680], [1236, 40], [44, 680]], "順序"),         # 交叉
    ([[44, 40], [1236, 40], [1236, 900], [44, 680]], "照片外面"),
])
def test_check_corners_rejects_bad_clicks(corners, message):
    problems = labeling.check_corners(corners, *PHOTO_SIZE)
    assert any(message in problem for problem in problems), problems


def test_check_corners_accepts_clockwise_from_top_left():
    assert labeling.check_corners(PHOTO_CORNERS, *PHOTO_SIZE) == []


def test_apply_phone_label_converts_boxes_and_keeps_review_pending():
    updated, problems = labeling.apply_photo_label(
        phone_row(), "images/phone/m2_phone_001.jpg", PHOTO_CORNERS, *PHOTO_SIZE, "readable", ["skew"])
    assert problems == []
    truth = updated["ground_truth"]
    assert truth["screen_region"] == PHOTO_CORNERS
    assert truth["text_regions"][0] == {"text": "RTU CONTROL", "bbox": [104, 96, 494, 138]}
    assert [r["bbox"] for r in truth["readings"]] == [[110, 380, 464, 422], [670, 380, 952, 422]]
    assert truth["bbox_pending_human_label"] is False
    assert truth["reference_text_regions"] == phone_row()["ground_truth"]["reference_text_regions"], "原本的留著"
    assert updated["file_path"] == "images/phone/m2_phone_001.jpg" and updated["file_status"] == "ready"
    assert updated["quality_status"] == "readable" and updated["quality_issues"] == ["skew"]
    assert updated["manual_review"]["status"] == "pending", "不可以自動改成已確認"


def test_apply_phone_label_refuses_unreadable_and_unknown_issue():
    _, problems = labeling.apply_photo_label(phone_row(), "x.jpg", PHOTO_CORNERS, *PHOTO_SIZE, "needs_recapture")
    assert any("重拍" in p for p in problems)
    _, problems = labeling.apply_photo_label(phone_row(), "x.jpg", PHOTO_CORNERS, *PHOTO_SIZE, "readable", ["dirty"])
    assert any("品質問題" in p for p in problems)


def test_apply_negative_labels():
    blank, problems = labeling.apply_photo_label(
        negative_row(19, "blank", "validation"), "images/negative/m2_negative_019.jpg", PHOTO_CORNERS, *PHOTO_SIZE)
    assert problems == []
    assert blank["synthetic"] is False and blank["origin"] == labeling.REAL_NEGATIVE_ORIGIN
    assert blank["ground_truth"]["screen_region"] == PHOTO_CORNERS
    assert blank["quality_status"] == "needs_recapture" and blank["quality_issues"] == ["blank"]
    assert blank["capture_batch"] == "development" and blank["manual_review"]["status"] == "pending"

    unrelated, problems = labeling.apply_photo_label(
        negative_row(25, "unrelated", "holdout"), "images/negative/m2_negative_025.jpg", None, *PHOTO_SIZE)
    assert problems == [] and unrelated["ground_truth"]["screen_region"] is None
    assert unrelated["capture_batch"] == "holdout"
    _, problems = labeling.apply_photo_label(negative_row(25, "unrelated"), "x.jpg", PHOTO_CORNERS, *PHOTO_SIZE)
    assert any("不用點角" in p for p in problems)
    _, problems = labeling.apply_photo_label(negative_row(19, "blank"), "x.jpg", None, *PHOTO_SIZE)
    assert any("4 個角" in p for p in problems), "空白螢幕還是要點出螢幕範圍"


def test_find_photo_and_targets(tmp_path: Path):
    labels = make_release(tmp_path)
    rows = labeling.load_rows(labels)
    by_id = {row["image_id"]: row for row in rows}
    assert labeling.find_photo(tmp_path, by_id["M2-PHONE-001"]).name == "m2_phone_001.jpg"
    assert labeling.find_photo(tmp_path, by_id["M2-PHONE-002"]) is None
    assert labeling.find_photo(tmp_path, by_id["M2-NEG-019"]) is None, "原本的合成 PNG 不算實拍"
    (tmp_path / "images/negative/m2_negative_019.JPG").write_bytes(jpeg())
    assert labeling.find_photo(tmp_path, by_id["M2-NEG-019"]).name == "m2_negative_019.JPG"

    repeated = labeling.duplicates(rows, tmp_path)
    assert repeated == {"M2-NEG-019": "M2-NEG-004", "M2-NEG-010": "M2-NEG-005"}
    targets = [row["image_id"] for row in rows if labeling.is_labeling_target(row, tmp_path, repeated)]
    assert targets == ["M2-PHONE-001", "M2-PHONE-002", "M2-NEG-010", "M2-NEG-019"]


def test_unsupported_photo_is_reported(tmp_path: Path):
    labels = make_release(tmp_path)
    row = labeling.load_rows(labels)[2]   # M2-PHONE-002
    (tmp_path / "images/phone/m2_phone_002.HEIC").write_bytes(b"heic")
    assert labeling.find_photo(tmp_path, row) is None
    assert labeling.unsupported_photo(tmp_path, row).name == "m2_phone_002.HEIC"


def test_exif_gps_detection(tmp_path: Path):
    with_gps, without = tmp_path / "gps.jpg", tmp_path / "plain.jpg"
    with_gps.write_bytes(jpeg((0x0112, 0x8825)))
    without.write_bytes(jpeg((0x0112,)))
    assert labeling.exif_has_gps(with_gps) is True
    assert labeling.exif_has_gps(without) is False
    png = tmp_path / "x.png"
    png.write_bytes(b"\x89PNG\r\n")
    assert labeling.exif_has_gps(png) is False


# ---------- 手動調整單一個文字框（曲面螢幕、廣角變形時自動框會偏） ----------

def test_manual_box_replaces_auto_box_and_is_marked():
    manual = [100, 370, 470, 430]
    updated, problems = labeling.apply_photo_label(
        phone_row(), "images/phone/m2_phone_001.jpg", PHOTO_CORNERS, *PHOTO_SIZE, "readable",
        box_overrides={"SAT 12.4 C": manual})
    assert problems == []
    regions = {r["text"]: r for r in updated["ground_truth"]["text_regions"]}
    assert regions["SAT 12.4 C"]["bbox"] == manual and regions["SAT 12.4 C"]["bbox_adjusted"] is True
    assert "bbox_adjusted" not in regions["OAD 35 %"], "沒調整的維持自動算的，也不加註記"
    assert regions["OAD 35 %"]["bbox"] == [670, 380, 952, 422]
    readings = {r["name"]: r["bbox"] for r in updated["ground_truth"]["readings"]}
    assert readings["SAT"] == manual, "讀值的 bbox 跟著同一段文字的手動框"


@pytest.mark.parametrize("overrides, message", [
    ({"NOT THERE": [1, 1, 10, 10]}, "不是這張圖的文字段"),
    ({"SAT 12.4 C": [1, 1, 10]}, "格式不對"),
    ({"SAT 12.4 C": [50, 50, 40, 60]}, "寬高是 0"),
    ({"SAT 12.4 C": [0, 0, 5000, 10]}, "超出照片"),
    (["SAT 12.4 C"], "格式讀不懂"),
])
def test_bad_manual_boxes_are_rejected(overrides, message):
    _, problems = labeling.apply_photo_label(phone_row(), "x.jpg", PHOTO_CORNERS, *PHOTO_SIZE, "readable",
                                             box_overrides=overrides)
    assert any(message in p for p in problems), problems


def test_negative_cannot_have_manual_boxes():
    _, problems = labeling.apply_photo_label(negative_row(19, "blank"), "x.jpg", PHOTO_CORNERS, *PHOTO_SIZE,
                                             box_overrides={"SAT 12.4 C": [1, 1, 10, 10]})
    assert any("負例沒有文字框" in p for p in problems)


# ---------- 負例替換：合成的模糊、過曝、截斷 → 實拍的模糊、反光、傾斜（組長 10/5 定案） ----------

def synthetic_negative(number: int, kind: str, split: str = "development") -> dict:
    """還沒換成實拍的合成負例（模糊、過曝、截斷都是 needs_recapture）。"""
    row = negative_row(number, "unrelated", split)
    row.update({"negative_kind": kind, "quality_status": "needs_recapture", "quality_issues": [kind]})
    return row


@pytest.mark.parametrize("old_kind, new_kind", [("blur", "blur"), ("overexposed", "glare"), ("cropped", "skew")])
def test_replacement_negative_takes_the_chosen_kind(old_kind, new_kind):
    """選了哪一種，negative_kind 和 quality_issues 就改成那一種；品質是 needs_recapture；改成實拍。"""
    updated, problems = labeling.apply_photo_label(
        synthetic_negative(7, old_kind), "images/negative/m2_negative_007.jpeg", PHOTO_CORNERS, *PHOTO_SIZE,
        negative_kind=new_kind)
    assert problems == []
    assert (updated["negative_kind"], updated["quality_status"], updated["quality_issues"]) == (
        new_kind, "needs_recapture", [new_kind])
    assert updated["synthetic"] is False and updated["file_path"].endswith(".jpeg")
    assert updated["ground_truth"]["screen_region"] == [[round(x), round(y)] for x, y in PHOTO_CORNERS]
    assert updated["manual_review"] == synthetic_negative(7, old_kind)["manual_review"], "不會自動改成已確認"


def test_replacement_negative_must_choose_a_kind():
    for choice in (None, "overexposed", "blank"):
        _, problems = labeling.apply_photo_label(synthetic_negative(8, "cropped"), "x.jpeg", PHOTO_CORNERS,
                                                 *PHOTO_SIZE, negative_kind=choice)
        assert any("哪一種" in problem for problem in problems), choice


def test_suggested_replacement_matches_the_leaders_plan():
    assert labeling.SUGGESTED_REPLACEMENT["blur"] == "blur"
    assert labeling.SUGGESTED_REPLACEMENT["overexposed"] == "glare"
    assert labeling.SUGGESTED_REPLACEMENT["cropped"] == "skew"


def test_blank_and_unrelated_do_not_choose_a_kind():
    assert not labeling.chooses_replacement_kind(negative_row(19, "blank"))
    assert not labeling.chooses_replacement_kind(negative_row(25, "unrelated"))
    assert labeling.chooses_replacement_kind(synthetic_negative(1, "blur"))
