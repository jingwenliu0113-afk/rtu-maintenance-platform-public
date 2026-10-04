"""
M2 照片標註頁（label_app.py）：用自己做的小資料，不碰真的 labels.jsonl。

    pytest app/modules/evidence_ocr/tests/test_label_app.py -q
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from data_factory.common import read_jsonl

from app.modules.evidence_ocr import label_app
from app.modules.evidence_ocr.tests.m2_fixtures import PHOTO_CORNERS, PHOTO_SIZE, jpeg, make_release


@pytest.fixture
def labels(tmp_path: Path) -> Path:
    return make_release(tmp_path)


@pytest.fixture
def client(labels: Path) -> TestClient:
    return TestClient(label_app.create_app(labels))


def row_of(labels: Path, image_id: str) -> dict:
    return next(r for r in read_jsonl(labels) if r["image_id"] == image_id)


def save_form(corners=PHOTO_CORNERS, **extra) -> dict:
    width, height = PHOTO_SIZE
    return {"corners": json.dumps(corners), "width": str(width), "height": str(height),
            "quality_status": "readable", **extra}


def test_list_shows_phone_photos_and_duplicate_negatives(client):
    page = client.get("/")
    assert page.status_code == 200
    for image_id in ("M2-PHONE-001", "M2-PHONE-002", "M2-NEG-010", "M2-NEG-019"):
        assert image_id in page.text
    assert ">M2-CLEAN-001<" not in page.text and ">M2-NEG-004<" not in page.text, "原圖不用標"
    assert "跟 M2-NEG-005 一模一樣" in page.text
    assert "還沒拍" in page.text and "待標" in page.text


def test_photo_page_has_frame_and_reference_regions(client):
    page = client.get("/photo/M2-PHONE-001")
    assert page.status_code == 200
    assert "[[22, 20], [618, 20], [618, 340], [22, 340]]" in page.text, "拍攝目標上的面板位置給 JavaScript 換算"
    assert "SAT 12.4 C" in page.text
    assert client.get("/photo/M2-PHONE-002").status_code == 404, "還沒拍的不能標"


def test_save_phone_label_writes_boxes_and_stays_pending(client, labels):
    response = client.post("/photo/M2-PHONE-001", data={**save_form(), "quality_issues": ["glare"]},
                           follow_redirects=False)
    assert response.status_code == 303
    row = row_of(labels, "M2-PHONE-001")
    truth = row["ground_truth"]
    assert truth["screen_region"] == PHOTO_CORNERS and truth["bbox_pending_human_label"] is False
    assert truth["readings"][0]["bbox"] == [110, 380, 464, 422]
    assert row["file_path"] == "images/phone/m2_phone_001.jpg" and row["file_status"] == "ready"
    assert row["quality_issues"] == ["glare"]
    assert row["manual_review"]["status"] == "pending"
    assert "已標" in client.get("/").text


def test_bad_corners_are_not_saved(client, labels):
    before = row_of(labels, "M2-PHONE-001")
    reversed_order = [PHOTO_CORNERS[0], PHOTO_CORNERS[3], PHOTO_CORNERS[2], PHOTO_CORNERS[1]]
    response = client.post("/photo/M2-PHONE-001", data=save_form(reversed_order))
    assert response.status_code == 422 and "順序不對" in response.text
    assert row_of(labels, "M2-PHONE-001") == before


def test_real_negative_photo_replaces_duplicate(client, labels, tmp_path):
    (tmp_path / "images/negative/m2_negative_010.jpg").write_bytes(jpeg(filler=b"real"))
    response = client.post("/photo/M2-NEG-010", data=save_form(None), follow_redirects=False)
    assert response.status_code == 303
    row = row_of(labels, "M2-NEG-010")
    assert row["file_path"] == "images/negative/m2_negative_010.jpg" and row["synthetic"] is False
    assert row["ground_truth"]["screen_region"] is None and row["quality_status"] == "unrelated"
    assert row["manual_review"]["status"] == "pending"
    assert "一模一樣" not in client.get("/").text.split("M2-NEG-010")[1].split("</tr>")[0]


def test_gps_warning(client, tmp_path):
    (tmp_path / "images/phone/m2_phone_001.jpg").write_bytes(jpeg((0x8825,)))
    assert "GPS" in client.get("/photo/M2-PHONE-001").text


def test_images_served_only_for_listed_rows(client):
    assert client.get("/image/M2-PHONE-001").status_code == 200
    assert client.get("/image/M2-CLEAN-001").status_code == 404
    assert client.get("/image/..%2Flabels.jsonl").status_code == 404
    assert client.get("/target-image/M2-PHONE-002").content == b"target-002"
    assert client.get("/target-image/M2-NEG-019").content == b"blank", "空白螢幕顯示原本的合成圖"
    assert client.get("/target-image/M2-NEG-010").status_code == 404, "非設備畫面沒有拍攝目標"


def test_fullscreen_page_lists_targets(client):
    page = client.get("/show?start=M2-PHONE-002")
    assert page.status_code == 200
    assert "/target-image/M2-PHONE-001" in page.text and "/target-image/M2-NEG-019" in page.text
    assert "/target-image/M2-NEG-010" not in page.text
    assert "let index = 1;" in page.text


def test_double_extension_is_explained(client, tmp_path):
    """Windows 藏副檔名，改名時多打一個 .jpg（10/3 實際發生）：清單上要說怎麼改。"""
    (tmp_path / "images/phone/m2_phone_002.jpg.jpeg").write_bytes(jpeg())
    page = client.get("/").text
    assert "m2_phone_002.jpg.jpeg 多了一個副檔名，請改成 m2_phone_002.jpeg" in page


def test_manual_box_is_saved_and_shown_again(client, labels):
    """手動調整的框存下來後，重新打開頁面要帶出來，不然再存一次會被自動框蓋掉。"""
    manual = [100, 370, 470, 430]
    response = client.post("/photo/M2-PHONE-001",
                           data={**save_form(), "box_overrides": json.dumps({"SAT 12.4 C": manual})},
                           follow_redirects=False)
    assert response.status_code == 303
    region = next(r for r in row_of(labels, "M2-PHONE-001")["ground_truth"]["text_regions"] if r["text"] == "SAT 12.4 C")
    assert region["bbox"] == manual and region["bbox_adjusted"] is True
    assert '"overrides": {"SAT 12.4 C": [100, 370, 470, 430]}' in client.get("/photo/M2-PHONE-001").text


def test_bad_manual_box_is_not_saved(client, labels):
    before = row_of(labels, "M2-PHONE-001")
    response = client.post("/photo/M2-PHONE-001",
                           data={**save_form(), "box_overrides": json.dumps({"SAT 12.4 C": [50, 50, 40, 60]})})
    assert response.status_code == 422 and "寬高是 0" in response.text
    assert row_of(labels, "M2-PHONE-001") == before


def test_after_everything_is_labeled_save_goes_to_next_photo(client, labels, tmp_path):
    """回頭檢查時：存完一張，跳到清單上的下一張有照片的，方便逐張調整。"""
    (tmp_path / "images/phone/m2_phone_002.jpg").write_bytes(jpeg(filler=b"2"))
    client.post("/photo/M2-PHONE-002", data=save_form(), follow_redirects=False)
    client.post("/photo/M2-PHONE-001", data=save_form(), follow_redirects=False)
    response = client.post("/photo/M2-PHONE-001", data=save_form(), follow_redirects=False)
    assert response.headers["location"] == "/photo/M2-PHONE-002"
