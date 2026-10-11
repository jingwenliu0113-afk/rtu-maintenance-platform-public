"""
M2 評估頁的測試（docs/02 第 8 節第 3 點；組長 10/11 同意第 7 步先做）。

組長 10/11 的條件，每一條都有測試：
  - 只讀已保存的評估結果（reports/<split>/metrics.json），頁面不自己跑評估、不碰資料庫
  - 失敗案例只開放 development、validation；holdout 的照片、答案、逐題內容，後端一律不回傳
  - 只有主管、稽核看得到（使用者 10/11 決定）

    pytest app/modules/evidence_ocr/tests/test_evaluation_page.py -q
"""

import io
import re
import json

import psycopg
import pytest
from PIL import Image

from app.modules.evidence_ocr import evaluation, evaluation_view, evidence_db, evidence_store
from app.modules.evidence_ocr.tests.test_pages import login

PAGE = "/demo/evidence/evaluation"


def saved(split: str) -> dict:
    """測試直接讀同一份已保存的結果，用來比對頁面上的數字。"""
    return json.loads((evaluation.PUBLISH_DIR / split / "metrics.json").read_text(encoding="utf-8"))


def first_failure(split: str, method: str = "improved") -> str:
    return saved(split)["methods"][method]["failures"][0]["image_id"]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """選單上的待覆核張數會讀照片存放區；換成空的暫存資料夾，不碰本機的照片。"""
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")


@pytest.fixture(autouse=True)
def no_live_evaluation(monkeypatch):
    """頁面不能自己啟動評估：只要有人呼叫跑 OCR 的函式，測試就失敗。"""
    def forbidden(*args, **kwargs):
        raise AssertionError("評估頁不能自己跑評估")
    monkeypatch.setattr(evaluation, "run_method", forbidden)
    monkeypatch.setattr(evaluation, "evaluate", forbidden, raising=False)


# ---------------------------------------------------------------------------
# 誰看得到
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("account", ["supervisor_a", "auditor"])
def test_supervisor_and_auditor_can_open(account):
    page = login(account).get(PAGE)
    assert page.status_code == 200
    assert "評估結果" in page.text


@pytest.mark.parametrize("account", ["supervisor_a", "auditor"])
def test_page_opens_when_photo_database_is_down(account, monkeypatch):
    """
    評估頁只讀存好的報告，不需要照片資料庫。主管的選單會顯示「待覆核幾張」（要查資料庫）：
    資料庫連不上時頁面照樣打得開，只是不顯示張數（組長 10/11 審 #85 第 2 點）。
    """
    def database_down():
        raise psycopg.OperationalError("資料庫斷線（測試）")

    monkeypatch.setattr(evidence_db, "connection", database_down)
    page = login(account).get(PAGE)
    assert page.status_code == 200, page.text[:300]
    assert "評估結果" in page.text


@pytest.mark.parametrize("account, home", [("reporter_a", "/demo/evidence"), ("technician_a", "/demo/evidence")])
def test_other_roles_are_sent_home(account, home):
    response = login(account).get(PAGE, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"{home}?moved=evaluation"


def test_menu_shows_evaluation_only_to_allowed_roles():
    assert PAGE in login("supervisor_a").get("/demo/evidence/review").text
    assert PAGE not in login("reporter_a").get("/demo/evidence").text


# ---------------------------------------------------------------------------
# 顯示的內容跟已保存的結果一致
# ---------------------------------------------------------------------------

def test_page_shows_saved_numbers_and_versions():
    data = saved("validation")
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved"}).text
    improved = data["methods"]["improved"]
    assert improved["model_version"] in page
    assert data["methods"]["baseline"]["model_version"] in page          # 預設跟 baseline 對照
    assert data["run"]["thresholds"]["version"] in page
    alarm = improved["metrics"]["alarm_accuracy"]
    assert f"{alarm['rate'] * 100:.1f}%" in page and f"{alarm['successes']}/{alarm['total']}" in page
    assert "模型原始結果" in page and "人工覆核修正過的值不算進來" in page   # 契約第 9 節
    assert "met" in _contract_badges(page)                             # 模型欄照常判達標


def test_methods_come_from_the_saved_file():
    """版本選單照檔案裡有的方法列，之後評估程式多一個方法，頁面不用改。"""
    page = login("auditor").get(PAGE, params={"split": "development"}).text
    for name in saved("development")["methods"]:
        assert f'value="{name}"' in page


def test_failure_cases_list_the_saved_failures():
    data = saved("validation")
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved"}).text
    for failure in data["methods"]["improved"]["failures"]:
        assert failure["image_id"] in page
    assert data["methods"]["improved"]["failures"][0]["problems"][0] in page


def test_quality_matrix_is_shown():
    matrix = saved("validation")["methods"]["improved"]["metrics"]["quality_matrix"]
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved"}).text
    assert "品質拒絕矩陣" in page
    for count in matrix.values():
        assert f">{count}<" in page


def test_tesseract_cer_row_is_shown_when_saved(monkeypatch, tmp_path):
    """
    E 點（組長 10/11）之後，metrics.json 多一個 cer_tesseract（Tesseract 原文 CER，跟完整文字 CER 同一套正規化與分母）。
    評估頁要多一列顯示它。
    """
    report = saved("validation")
    report["methods"]["improved"]["metrics"]["cer_tesseract"] = {"errors": 123, "chars": 1159, "rate": 0.1061}
    (tmp_path / "validation").mkdir()
    (tmp_path / "validation" / "metrics.json").write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(evaluation_view, "REPORTS_DIR", tmp_path)
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved"}).text
    assert "Tesseract 原文" in page
    assert "10.6%" in page and "123/1159 字" in page


def test_old_report_without_tesseract_cer_still_shows(monkeypatch, tmp_path):
    """
    E 點之前產生的舊報告沒有 cer_tesseract：頁面照樣打得開，那一格寫「—」並說明舊報告沒有這個欄位。
    自己造一份「拿掉 cer_tesseract」的報告來測，不依賴 repo 裡目前提交的是哪一種格式
    （#79 合併後 main 的報告已經是新格式；原本寫死「提交的報告沒有這個欄位」，在 GitHub 上就失敗了）。
    """
    report = saved("validation")
    for result in report["methods"].values():
        result["metrics"].pop("cer_tesseract", None)
    (tmp_path / "validation").mkdir()
    (tmp_path / "validation" / "metrics.json").write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(evaluation_view, "REPORTS_DIR", tmp_path)
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved"})
    assert page.status_code == 200
    assert "Tesseract 原文" in page.text and "舊報告沒有這個欄位" in page.text


# ---------------------------------------------------------------------------
# 人工框選欄（第 6 步 #80 加的 improved_manual_screen；組長 10/11 審 #82 的兩個 P2）
# ---------------------------------------------------------------------------

STATUS_NOTE = "人工框選結果使用修正前的排序與面積檢查，待更新（測試用說明）"
FALLBACKS_NOTE = "M2-PHONE-018、M2-NEG-018 當時被座標檢查擋下、改用自動找螢幕，不算人工框選成功（測試用說明）"


@pytest.fixture
def with_manual_column(monkeypatch, tmp_path):
    """
    造一份有「人工框選」欄的驗證組報告（格式照 #80 的 metrics.json）：
    成績抄改良版，再把完整文字 CER 改成 4.9%（會「達標」的數字），用來確認頁面不會把它當成模型成績判達標。
    """
    report = saved("validation")
    manual = json.loads(json.dumps(report["methods"]["improved"]))
    manual["metrics"]["cer_whole"] = {"errors": 57, "chars": 1159, "rate": 0.0492}
    manual["status_note"] = STATUS_NOTE
    manual["manual_screen_fallbacks"] = ["M2-NEG-018", "M2-PHONE-018"]
    manual["manual_screen_fallbacks_note"] = FALLBACKS_NOTE
    report["methods"]["improved_manual_screen"] = manual
    (tmp_path / "validation").mkdir()
    (tmp_path / "validation" / "metrics.json").write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(evaluation_view, "REPORTS_DIR", tmp_path)


def _contract_badges(page: str) -> list[str]:
    """指標表「達標」欄的標示（達標／未達／不判定）。"""
    return re.findall(r'data-m2-meets="([^"]+)"', page)


def test_manual_column_is_not_called_model_result_and_not_judged(with_manual_column):
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved_manual_screen"}).text
    assert "4.9%" in page
    assert "用標註答案的螢幕四角當輸入" in page and "不算模型原始成績" in page and "不用來判定達標" in page
    assert set(_contract_badges(page)) == {"skipped"}                 # 人工主欄一律不判達標


def test_model_column_is_still_judged(with_manual_column):
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved"}).text
    assert set(_contract_badges(page)) <= {"met", "missed", "none"} and "met" in _contract_badges(page)


def test_every_column_shows_its_source(with_manual_column):
    """對照欄也要標來源：模型原始結果，或用答案當輸入的人工框選。"""
    page = login("supervisor_a").get(PAGE, params={"split": "validation", "method": "improved",
                                                   "compare": "improved_manual_screen"}).text
    assert re.search(r'data-m2-source="model".*?data-m2-source="manual"', page, re.S)
    assert "不算模型原始成績" in page


@pytest.mark.parametrize("params", [{"method": "improved_manual_screen"},
                                    {"method": "improved", "compare": "improved_manual_screen"}])
def test_saved_notes_are_shown_for_main_and_compare_columns(with_manual_column, params):
    """status_note、manual_screen_fallbacks(_note) 照 JSON 原文顯示；人工欄當主欄或對照欄都要看得到。"""
    page = login("supervisor_a").get(PAGE, params={"split": "validation", **params}).text
    assert STATUS_NOTE in page
    assert FALLBACKS_NOTE in page
    assert "M2-NEG-018" in page and "M2-PHONE-018" in page


def test_missing_results_show_how_to_produce_them(monkeypatch, tmp_path):
    monkeypatch.setattr(evaluation_view, "REPORTS_DIR", tmp_path)
    page = login("supervisor_a").get(PAGE, params={"split": "validation"})
    assert page.status_code == 200
    assert "--publish" in page.text


# ---------------------------------------------------------------------------
# holdout 一律不回傳；只有白名單內的參數
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("params", [{"split": "holdout"}, {"split": "../holdout"}, {"split": "test"},
                                    {"split": "validation", "method": "nope"},
                                    {"split": "validation", "method": "improved", "compare": "nope"}])
def test_unknown_or_holdout_choices_are_not_found(params):
    assert login("supervisor_a").get(PAGE, params=params).status_code == 404


def test_holdout_is_never_read(monkeypatch):
    """就算有人偷放一份 holdout 結果，頁面也不讀；照片也只從 development、validation 找。"""
    asked = []
    original = evaluation.load_split
    monkeypatch.setattr(evaluation, "load_split", lambda split, **kw: asked.append(split) or original(split, **kw))
    browser = login("supervisor_a")
    browser.get(PAGE, params={"split": "holdout"})
    browser.get(f"{PAGE}/holdout/M2-PHONE-001/image")
    browser.get(f"{PAGE}/validation/{first_failure('validation')}/image")
    assert "holdout" not in asked


# ---------------------------------------------------------------------------
# 失敗案例的原圖
# ---------------------------------------------------------------------------

def test_failure_image_is_upright_jpeg_without_exif():
    response = login("auditor").get(f"{PAGE}/validation/{first_failure('validation')}/image")
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert not Image.open(io.BytesIO(response.content)).getexif()


def test_thumbnail_is_small():
    response = login("auditor").get(f"{PAGE}/development/{first_failure('development')}/image?size=thumb")
    assert max(Image.open(io.BytesIO(response.content)).size) <= 320


def test_only_failure_cases_of_that_split_can_be_opened(monkeypatch, tmp_path):
    browser = login("supervisor_a")
    # 驗證組每張照片都至少被 baseline 認錯過，所以另外放一份「只有改良版」的結果，才有沒認錯的照片可以測
    only_improved = saved("validation")
    only_improved["methods"] = {"improved": only_improved["methods"]["improved"]}
    (tmp_path / "validation").mkdir()
    (tmp_path / "validation" / "metrics.json").write_text(json.dumps(only_improved), encoding="utf-8")
    monkeypatch.setattr(evaluation_view, "REPORTS_DIR", tmp_path)
    failures = {f["image_id"] for f in only_improved["methods"]["improved"]["failures"]}
    passed = next(row["image_id"] for row in evaluation.load_split("validation") if row["image_id"] not in failures)
    assert browser.get(f"{PAGE}/validation/{passed}/image").status_code == 404           # 沒認錯的不開放


def test_failure_of_another_split_or_holdout_cannot_be_opened():
    browser = login("supervisor_a")
    assert browser.get(f"{PAGE}/development/{first_failure('validation')}/image").status_code == 404   # 別組的
    assert browser.get(f"{PAGE}/holdout/{first_failure('validation')}/image").status_code == 404


def test_failure_image_needs_allowed_role():
    url = f"{PAGE}/validation/{first_failure('validation')}/image"
    assert login().get(url).status_code == 401
    assert login("technician_a").get(url).status_code == 403
