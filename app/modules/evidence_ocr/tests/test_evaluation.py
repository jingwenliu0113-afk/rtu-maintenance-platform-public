"""
評估程式（evaluation.py）和選門檻（calibrate.py）：讀資料不碰 holdout、指標算法、相對改善規則、門檻選法。
用假的 labels.jsonl 和假的方法，不跑 OCR、不讀真的資料集。

    pytest app/modules/evidence_ocr/tests/test_evaluation.py -q
"""

import dataclasses
import json

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import calibrate, evaluation, improved, paddle_engine
from app.modules.evidence_ocr.evaluation import MethodOutput
from app.modules.evidence_ocr.tests.m2_images import panel_photo
from app.modules.evidence_ocr.tests.test_improved import fake_ocr
from app.modules.evidence_ocr.tests.test_ocr_engine_choice import PADDLE_ENGINE, PADDLE_READER


def label(image_id, split, status="readable", alarm=None, readings=(), text="ALARM E07"):
    return {"image_id": image_id, "split": split, "kind": "clean_generated", "file_path": f"{image_id}.png",
            "quality_status": status, "quality_issues": [],
            "ground_truth": {"alarm_code": alarm, "normalized_text": text, "readings": list(readings),
                             "text_regions": [{"text": text, "bbox": [0, 0, 10, 10]}]}}


@pytest.fixture
def labels_file(tmp_path):
    """開發組 2 張、驗證組 1 張；holdout 那一行故意不是合法 JSON：只要程式解析了它就會出錯。"""
    path = tmp_path / "labels.jsonl"
    lines = [json.dumps(label("D1", "development", alarm="E07")),
             json.dumps(label("D2", "development", status="needs_recapture")),
             json.dumps(label("V1", "validation", alarm="E12")),
             '{"split": "holdout", 這一行不是 JSON}']
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


TESSERACT_SOURCE = {"engine": "tesseract-5.5.0", "engine_mode": "psm6", "preprocess": "pre-v4",
                    "reread": None, "composer": "text-v1"}


def output(alarm=None, status="success", quality="readable", readings=(), text="ALARM E07", ms=100,
           tesseract=None, source=TESSERACT_SOURCE):
    """一個方法的假輸出。text 是完整全文（recognized_text）；tesseract 不給就跟 text 一樣（沒有重辨識）。"""
    data = {"alarm_code": alarm, "quality_status": quality, "quality_issues": [], "readings": list(readings),
            "recognized_text": text, "normalized_text": text,
            "tesseract_text": text if tesseract is None else tesseract, "text_source": source}
    return MethodOutput(data=data, status=status, processing_ms=ms, model_version="m", warnings=[])


# ---------- 讀資料 ----------

def test_holdout_is_refused_without_the_final_flag(labels_file):
    with pytest.raises(ValueError, match="holdout"):
        evaluation.load_split("holdout", labels_file=labels_file)


def test_other_splits_never_parse_holdout_lines(labels_file):
    assert [row["image_id"] for row in evaluation.load_split("development", labels_file=labels_file)] == ["D1", "D2"]
    assert [row["image_id"] for row in evaluation.load_split("validation", labels_file=labels_file)] == ["V1"]


# ---------- 比對工具 ----------

def test_edit_distances():
    assert evaluation.edit_distance("SAT 12.0 C", "SAT 12.8 C") == 1
    assert evaluation.edit_distance("ABC", "") == 3
    assert evaluation.substring_distance("SAT 12.0 C", "RTU X SAT 12.0 C OAD 5 %") == 0, "只比最像的那一段"
    assert evaluation.substring_distance("E07", "ALARM E0?") == 1


def test_reading_outcomes():
    truth = [{"name": "SAT", "value": 12.0, "unit": "C"}, {"name": "RAT", "value": 22.0, "unit": "C"},
             {"name": "OAD", "value": 5, "unit": "%"}]
    out = [{"name": "SAT", "value": 12.0, "unit": "C"}, {"name": "RAT", "value": 22.8, "unit": "C"}]
    assert evaluation.reading_outcomes(truth, out) == ["correct", "wrong", "missed"]


def test_p95_uses_nearest_rank():
    assert evaluation.percentile_nearest_rank(list(range(1, 21)), 95) == 19


# ---------- 組長 10/10：metrics.json 不能有 NaN（不是合法 JSON，評估頁讀不了） ----------

def test_values_that_cannot_be_computed_are_none_not_nan():
    """沒有資料時算不出 p95、分母是 0 時算不出信賴區間：用 None（JSON 的 null），不用 NaN。"""
    assert evaluation.percentile_nearest_rank([], 95) is None
    assert evaluation.wilson_interval(0, 0) == [None, None]


def test_published_metrics_json_is_strict_json(tmp_path, labels_file):
    """這組資料沒有任何照片被拒絕 → 不可讀精確率的分母是 0，以前會寫出 NaN。"""
    report = evaluation.evaluate("development", labels_file=labels_file,
                                 load=lambda row: np.zeros((2, 2, 3), np.uint8),
                                 methods={"improved": lambda pixels: output("E07")})
    out_dir = evaluation.publish(report, tmp_path)

    def refuse(constant):
        raise AssertionError(f"metrics.json 出現 {constant}，不是合法 JSON")
    metrics = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"), parse_constant=refuse)
    assert metrics["methods"]["improved"]["metrics"]["unreadable_precision"]["ci95"] == [None, None]


def test_json_output_refuses_nan_as_a_guard():
    """護欄：之後如果又有地方算出 NaN，寫檔時直接報錯，不會安靜寫出不合法的 JSON。"""
    with pytest.raises(ValueError):
        evaluation.to_json({"rate": float("nan")})


# ---------- 契約第 9 節指標 ----------

def test_metrics_follow_the_contract_definitions():
    rows = [label("A", "development", alarm="E07"), label("B", "development", alarm="E12"),
            label("N1", "development", status="needs_recapture"), label("N2", "development", status="unrelated")]
    outputs = {"A": output("E07"),
               "B": output("E99", status="success"),                    # 讀錯又沒標示 → 高信心錯誤
               "N1": output(None, status="needs_review", quality="needs_recapture"),
               "N2": output("E01", status="success")}                    # 負例當成可讀，還輸出警報碼
    metrics = evaluation.compute_metrics(rows, outputs)
    assert metrics["alarm_accuracy"]["successes"] == 1 and metrics["alarm_accuracy"]["total"] == 2
    assert metrics["high_confidence_error_rate"]["image_ids"] == ["B", "N2"]
    assert metrics["unreadable_recall"]["successes"] == 1 and metrics["unreadable_recall"]["total"] == 2
    assert metrics["unreadable_precision"]["successes"] == 1 and metrics["unreadable_precision"]["total"] == 1


def test_flagged_wrong_alarm_is_not_a_high_confidence_error():
    rows = [label("A", "development", alarm="E07")]
    metrics = evaluation.compute_metrics(rows, {"A": output("E01", status="needs_review")})
    assert metrics["high_confidence_error_rate"]["successes"] == 0
    assert metrics["alarm_wrong_outputs"] == 1, "錯的數量照樣列出來"


def test_relative_improvement_rule():
    def m(alarm, cer):
        return {"alarm_accuracy": {"rate": alarm}, "cer_whole": {"rate": cer}, "cer_line": {"rate": 0.5}}
    assert evaluation.relative_improvement(m(0.5, 0.20), m(0.6, 0.21))["passed"], "警報碼 +20%，CER 只差 1 個百分點"
    assert not evaluation.relative_improvement(m(0.5, 0.20), m(0.6, 0.25))["passed"], "CER 變差 5 個百分點"
    assert evaluation.relative_improvement(m(0.0, 0.20), m(0.0, 0.10))["passed"], "baseline 是 0 時看 CER"


def test_evaluate_runs_every_method_on_the_same_rows(labels_file):
    seen = {"a": [], "b": []}

    def method(name):
        def run(pixels):
            seen[name].append(int(pixels[0, 0, 0]))
            return output("E07")
        return run

    images = {"D1": 1, "D2": 2}
    report = evaluation.evaluate("development", labels_file=labels_file,
                                 load=lambda row: np.full((2, 2, 3), images[row["image_id"]], np.uint8),
                                 methods={"a": method("a"), "b": method("b")})
    assert seen["a"] == seen["b"] == [1, 1, 2], "第一張先暖機一次，之後每張各跑一次，兩個方法同一批照片"
    assert set(report["methods"]) == {"a", "b"}
    assert "# M2 評估報告｜development" in evaluation.markdown_report(report)


# ---------- 選門檻 ----------

def test_threshold_is_the_smallest_with_few_enough_errors():
    candidates = [{"confidence": 0.3, "correct": False}, {"confidence": 0.6, "correct": True},
                  {"confidence": 0.9, "correct": True}]
    table = calibrate.threshold_table(candidates)
    assert calibrate.choose_threshold(table) == 0.35


def test_calibration_only_reads_validation(labels_file):
    seen = []

    def fake_run(pixels):
        seen.append(int(pixels[0, 0, 0]))
        return improved.ImprovedResult(data={}, status="success", confidence=0.9, model_version="m", processing_ms=1,
                                       candidates={"alarm_code": "E12", "alarm_confidence": 0.8, "readings": []})

    content = calibrate.calibrate(labels_file=labels_file, load=lambda row: np.full((2, 2, 3), 7, np.uint8),
                                  run=fake_run)
    assert content["selected_on"] == "validation" and content["images"] == 1 and seen == [7]
    assert content["candidates"]["alarm_code"] == [{"image_id": "V1", "confidence": 0.8, "correct": True}]
    assert content["alarm_code"] == 0.0


# ---------- 組長 10/9 要求多列的數字、提交用的報告 ----------

def test_output_rate_and_false_reject_rate():
    """有輸出的比例（不管對錯）、可讀照片被誤拒的比例；正確率的分母仍是全部應該有的值。"""
    readings = [{"name": "SAT", "value": 12.0, "unit": "C"}, {"name": "RAT", "value": 22.0, "unit": "C"}]
    rows = [label("A", "development", alarm="E07", readings=readings),
            label("B", "development", alarm="E12", readings=readings),
            label("C", "development", alarm="E23")]
    outputs = {"A": output("E07", readings=[{"name": "SAT", "value": 12.0, "unit": "C"}]),
               "B": output(None, status="needs_review"),
               "C": output(None, status="needs_review", quality="needs_recapture")}
    metrics = evaluation.compute_metrics(rows, outputs)
    assert (metrics["output_rate"]["alarm_code"]["successes"], metrics["output_rate"]["alarm_code"]["total"]) == (1, 3)
    assert (metrics["output_rate"]["readings"]["successes"], metrics["output_rate"]["readings"]["total"]) == (1, 4)
    assert (metrics["alarm_accuracy"]["successes"], metrics["alarm_accuracy"]["total"]) == (1, 3), "拒答也算沒答對"
    assert (metrics["readable_false_reject_rate"]["successes"],
            metrics["readable_false_reject_rate"]["total"]) == (1, 3)


def test_published_report_has_no_per_image_text(tmp_path, labels_file):
    report = evaluation.evaluate("development", labels_file=labels_file,
                                 load=lambda row: np.zeros((2, 2, 3), np.uint8),
                                 methods={"improved": lambda pixels: output("E07", text="SECRET TEXT")})
    out_dir = evaluation.publish(report, tmp_path)
    assert out_dir == tmp_path / "development"
    metrics = (out_dir / "metrics.json").read_text(encoding="utf-8")
    assert "per_image" not in metrics and "SECRET TEXT" not in metrics, "逐張讀到的文字只留本機"
    assert "有輸出的比例" in (out_dir / "report.md").read_text(encoding="utf-8")


def test_holdout_report_cannot_be_published(tmp_path):
    with pytest.raises(ValueError, match="holdout"):
        evaluation.publish({"split": "holdout", "methods": {}}, tmp_path)


# ---------- 組長 10/9：CER 改成完整文字計分 ----------
# 原本主要的 CER 是「答案每一行到輸出裡找最像的一段」，多讀出來的雜字不扣分。改成整段輸出跟整段答案比。

def test_main_cer_is_whole_text_and_extra_text_counts():
    """輸出比答案多了一串雜字：完整文字 CER 要扣分（逐行的對照算法不扣，只當參考）。"""
    rows = [label("A", "development", alarm="E07", text="ALARM E07")]
    metrics = evaluation.compute_metrics(rows, {"A": output("E07", text="ALARM E07 JUNK TEXT")})
    assert metrics["cer_whole"]["errors"] == len(" JUNK TEXT")
    assert metrics["cer_line"]["errors"] == 0, "逐行的對照算法不扣多讀的字（這就是改算法的原因）"


# ---------- 組長 10/10 第 E 點、10/11：兩種 CER，同一套正規化、同一份答案、同一組分母 ----------

def test_two_cers_share_reference_normalization_and_denominator():
    """完整文字 CER 用 recognized_text（含點陣重辨識）；Tesseract 原文 CER 用 tesseract_text；答案、字數一樣。"""
    rows = [label("A", "development", alarm="E07", text="ALARM E07 SAT 12.0 C")]
    outputs = {"A": output("E07", text="alarm  e07 SAT 12.0 C", tesseract="ALARM E@? SAT 12.8 C")}
    metrics = evaluation.compute_metrics(rows, outputs)
    assert metrics["cer_whole"]["errors"] == 0, "大小寫、多的空白由同一個正規化處理"
    assert metrics["cer_tesseract"]["errors"] == 3
    assert metrics["cer_whole"]["chars"] == metrics["cer_tesseract"]["chars"] == len("ALARM E07 SAT 12.0 C")


def test_rejected_readable_photo_stays_in_both_cer_denominators():
    """可讀照片在讀字前被誤拒：兩種 CER 都算成空字串（整段答案都算錯），不能從分母拿掉。"""
    rows = [label("A", "development", alarm="E07", text="ALARM E07"), label("B", "development", text="SAT 1 C")]
    outputs = {"A": output("E07", text="ALARM E07"),
               "B": output(None, status="needs_review", quality="needs_recapture", text="", tesseract="", source=None)}
    outputs["B"].data["tesseract_text"] = None
    metrics = evaluation.compute_metrics(rows, outputs)
    for key in ("cer_whole", "cer_tesseract"):
        assert (metrics[key]["errors"], metrics[key]["chars"]) == (len("SAT 1 C"), len("ALARM E07") + len("SAT 1 C"))


def paddle_output(alarm="E07", text="ALARM E07"):
    """主引擎是 Paddle 的假輸出：tesseract_text 是 null（沒有 Tesseract 原文）。"""
    result = output(alarm, text=text, source={**TESSERACT_SOURCE, "engine": "paddleocr-3.7.0"})
    result.data["tesseract_text"] = None
    return result


def test_tesseract_cer_is_not_applicable_when_the_main_engine_is_not_tesseract():
    """
    主引擎不是 Tesseract（Paddle）時沒有 Tesseract 原文：不能當成空字串算（組長 10/10 第 E 點）。
    10/17 預設改 Paddle 後（組長複查 #114）不再讓整個評估報錯停止：這一項整項標「不適用」、寫明原因，其他指標照算。
    """
    rows = [label("A", "development", alarm="E07")]
    paddle = paddle_output()
    with pytest.raises(ValueError, match="Tesseract"):
        evaluation.tesseract_text_of(paddle.data)
    metrics = evaluation.compute_metrics(rows, {"A": paddle})
    assert metrics["cer_tesseract"]["errors"] is None and metrics["cer_tesseract"]["rate"] is None, "不能當成空字串算"
    assert "paddleocr-3.7.0" in metrics["cer_tesseract"]["not_applicable"]
    assert metrics["cer_whole"]["errors"] == 0, "完整文字 CER 照算"


def test_report_lists_both_cers(labels_file):
    report = evaluation.evaluate("development", labels_file=labels_file,
                                 load=lambda row: np.zeros((2, 2, 3), np.uint8),
                                 methods={"improved": lambda pixels: output("E07")})
    assert "| CER（Tesseract 原文，對照） | — |" in evaluation.markdown_report(report)


def test_relative_improvement_uses_whole_text_cer():
    """相對改善要看完整文字 CER：逐行的變好但完整文字變差，不能算通過。"""
    base = {"alarm_accuracy": {"rate": 0.5}, "cer_whole": {"rate": 0.20}, "cer_line": {"rate": 0.20}}
    new = {"alarm_accuracy": {"rate": 0.5}, "cer_whole": {"rate": 0.30}, "cer_line": {"rate": 0.10}}
    result = evaluation.relative_improvement(base, new)
    assert result["cer_relative"] == -0.5 and not result["passed"]


def test_report_labels_whole_text_cer_as_the_main_one(labels_file):
    report = evaluation.evaluate("development", labels_file=labels_file,
                                 load=lambda row: np.zeros((2, 2, 3), np.uint8),
                                 methods={"improved": lambda pixels: output("E07")})
    markdown = evaluation.markdown_report(report)
    assert "| CER（完整文字，主要） | ≤ 12% |" in markdown
    assert "| CER（逐行，對照） | — |" in markdown


def test_published_files_use_lf_line_endings_on_every_platform(tmp_path, labels_file):
    """
    報告要用 LF 換行：Windows 上 Path.write_text 預設會轉成 CRLF，Mac 上重跑產生的檔案就會跟 Windows 的不一樣。
    （專案的 .gitattributes 規定 eol=lf。）
    """
    report = evaluation.evaluate("development", labels_file=labels_file,
                                 load=lambda row: np.zeros((2, 2, 3), np.uint8),
                                 methods={"improved": lambda pixels: output("E07")})
    out_dir = evaluation.publish(report, tmp_path)
    for name in ("report.md", "metrics.json"):
        assert b"\r\n" not in (out_dir / name).read_bytes(), name


# ---------- 組長 10/10：門檻要用「現在的管線」選（換了品質規則，母體就不一樣） ----------

def test_committed_thresholds_were_selected_on_the_current_pipeline():
    """
    improved_thresholds.json 記的 pipeline 要跟程式現在組出來的一樣（不含引擎版本和門檻版本）。
    改了品質檢查、找螢幕、前處理、解析任何一段卻沒重跑 calibrate，這個測試會失敗，提醒要用 validation 重選。
    """
    content = json.loads(improved.THRESHOLDS_FILE.read_text(encoding="utf-8"))
    current = improved.build_model_version("(engine)", improved.NO_THRESHOLDS).rsplit("+", 1)[0]
    assert content["pipeline"] == current
    assert content["version"] == calibrate.THRESHOLDS_VERSION



# ---------- 組長 10/17 預設改 Paddle 後（組長複查 #114）：兩支舊工具只看 --engine，不跟著 RTU_OCR_ENGINE ----------
# 不帶 --engine 跟以前一樣用 Tesseract（重現 draft-v001 的報告與 thr-v5）；--engine paddle 用 Paddle 自己的門檻檔、管線字串。
# acceptance 共用的方法（evaluation.run_*_method）照樣跟著環境變數走，由 acceptance 每個方法自己切（test_acceptance_v002.py）。

COMMITTED_THRESHOLDS = {"tesseract": json.loads(improved.THRESHOLDS_FILE.read_text(encoding="utf-8")),
                        "paddle": json.loads(improved.PADDLE_THRESHOLDS_FILE.read_text(encoding="utf-8"))}


@pytest.fixture
def engine_unset(monkeypatch):
    """跟產品一樣沒設 RTU_OCR_ENGINE（產品預設 Paddle）；根目錄 conftest 先設了 tesseract，這裡拿掉。"""
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    assert improved.ocr_engine_choice() == "paddle"


def blank(row):
    return np.zeros((2, 2, 3), np.uint8)


def fake_run_improved(seen, *, fallback=False):
    """假的 improved.run_improved：記下當下的讀字引擎，回一個有候選欄位的結果（不跑 OCR、不需要 Paddle）。"""
    def run(pixels, **kwargs):
        seen.append(improved.ocr_engine_choice())
        details = {"engine_fallback": {"from": "paddleocr-3.7.0", "error": "FileNotFoundError: 模型不見了"}} if fallback else {}
        return improved.ImprovedResult(data={}, status="success", confidence=0.8, model_version="m", processing_ms=1,
                                       details=details,
                                       candidates={"alarm_code": "E12", "alarm_confidence": 0.8, "readings": []})
    return run


@pytest.fixture
def calibrate_sandbox(monkeypatch, tmp_path, labels_file):
    """calibrate.main 用假的驗證組和假的改良版；兩個門檻檔改指到 tmp（不碰提交的檔案）。回傳 (每次讀字的引擎, 兩個檔案)。"""
    seen = []
    real = calibrate.calibrate
    monkeypatch.setattr(calibrate, "calibrate", lambda **kwargs: real(labels_file=labels_file, load=blank, **kwargs))
    monkeypatch.setattr(improved, "run_improved", fake_run_improved(seen))
    files = {"tesseract": tmp_path / "improved_thresholds.json", "paddle": tmp_path / "improved_thresholds_paddle.json"}
    monkeypatch.setattr(improved, "THRESHOLDS_FILE", files["tesseract"])
    monkeypatch.setattr(improved, "PADDLE_THRESHOLDS_FILE", files["paddle"])
    return seen, files


def test_calibrate_without_engine_uses_tesseract_although_the_product_default_is_paddle(engine_unset, calibrate_sandbox):
    seen, files = calibrate_sandbox
    assert calibrate.main([]) == 0
    assert seen == ["tesseract"], "沒指定就跟以前一樣用 Tesseract 選，不跟著產品預設跑 Paddle"
    assert not files["paddle"].exists(), "不能動 Paddle 的門檻檔"
    content = json.loads(files["tesseract"].read_text(encoding="utf-8"))
    assert content["pipeline"] == COMMITTED_THRESHOLDS["tesseract"]["pipeline"]
    assert content["version"] == COMMITTED_THRESHOLDS["tesseract"]["version"]
    assert improved.ocr_engine_choice() == "paddle", "跑完環境變數還原（仍是沒設）"


def test_calibrate_engine_paddle_writes_the_paddle_file_with_the_paddle_pipeline(engine_unset, calibrate_sandbox):
    seen, files = calibrate_sandbox
    assert calibrate.main(["--engine", "paddle"]) == 0
    assert seen == ["paddle"]
    assert not files["tesseract"].exists(), "Paddle 的候選不能寫進 Tesseract 門檻檔"
    content = json.loads(files["paddle"].read_text(encoding="utf-8"))
    assert content["pipeline"] == COMMITTED_THRESHOLDS["paddle"]["pipeline"], "要記 Paddle 模式實際的管線（quality-v5p、沒有 psm6、reread-none）"
    assert content["version"] == COMMITTED_THRESHOLDS["paddle"]["version"]


def test_calibrate_ignores_the_environment_variable(monkeypatch, calibrate_sandbox):
    """環境變數設 paddle、沒加 --engine：照樣是 Tesseract，寫 Tesseract 的檔（引擎只看 --engine）。"""
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    seen, files = calibrate_sandbox
    assert calibrate.main([]) == 0
    assert seen == ["tesseract"] and files["tesseract"].exists() and not files["paddle"].exists()


def test_calibrate_stops_when_paddle_falls_back_to_tesseract(engine_unset, calibrate_sandbox, monkeypatch):
    """選了 Paddle 但 Paddle 出錯、整張改走 Tesseract：那是 Tesseract 的候選，不能拿來選 Paddle 門檻 → 停下、不寫檔。"""
    seen, files = calibrate_sandbox
    monkeypatch.setattr(improved, "run_improved", fake_run_improved(seen, fallback=True))
    assert calibrate.main(["--engine", "paddle"]) == 2
    assert not files["paddle"].exists() and not files["tesseract"].exists()


def test_committed_paddle_thresholds_were_selected_on_the_current_paddle_pipeline():
    """improved_thresholds_paddle.json 記的 pipeline 跟 calibrate 現在給 Paddle 組出來的一樣（同 Tesseract 那個檢查）。"""
    content = COMMITTED_THRESHOLDS["paddle"]
    assert content["pipeline"] == calibrate.pipeline_of("paddle")
    assert content["version"] == calibrate.PADDLE_THRESHOLDS_VERSION


def engine_recording(seen):
    """假的改良版：記下當下的讀字引擎；Paddle 時回主引擎是 Paddle 的輸出，Tesseract 時回 Tesseract 的輸出。"""
    def run(pixels):
        engine = improved.ocr_engine_choice()
        seen.append(engine)
        return paddle_output() if engine == "paddle" else output("E07")
    return run


def test_evaluation_without_engine_uses_tesseract_although_the_product_default_is_paddle(engine_unset, labels_file):
    seen = []
    report = evaluation.evaluate("development", labels_file=labels_file, load=blank,
                                 methods={"improved": engine_recording(seen)})
    assert set(seen) == {"tesseract"}, "沒指定就跟以前一樣用 Tesseract，不跟著產品預設跑 Paddle"
    assert report["run"]["ocr_engine"] == "tesseract"
    assert report["run"]["thresholds"]["version"] == COMMITTED_THRESHOLDS["tesseract"]["version"]
    assert report["methods"]["improved"]["metrics"]["cer_tesseract"]["errors"] == 0
    assert improved.ocr_engine_choice() == "paddle", "跑完環境變數還原（仍是沒設）"


def test_evaluation_engine_paddle_finishes_and_marks_tesseract_cer_not_applicable(engine_unset, labels_file):
    seen = []
    report = evaluation.evaluate("development", engine="paddle", labels_file=labels_file, load=blank,
                                 methods={"baseline": lambda pixels: output("E07"), "improved": engine_recording(seen)})
    assert set(seen) == {"paddle"}
    paddle_cer = report["methods"]["improved"]["metrics"]["cer_tesseract"]
    assert paddle_cer["errors"] is None and paddle_cer["rate"] is None and "paddleocr" in paddle_cer["not_applicable"]
    assert report["methods"]["baseline"]["metrics"]["cer_tesseract"]["errors"] == 0, "baseline 一律是 Tesseract，照算"
    assert report["methods"]["improved"]["metrics"]["cer_whole"]["errors"] == 0
    assert report["run"]["ocr_engine"] == "paddle"
    assert report["run"]["thresholds"]["version"] == COMMITTED_THRESHOLDS["paddle"]["version"], "記 Paddle 用的門檻"
    assert "不適用" in evaluation.markdown_report(report)


def test_evaluation_stops_when_paddle_falls_back_to_tesseract(engine_unset, labels_file):
    """選了 Paddle 但 Paddle 出錯、整張改走 Tesseract（+fallback）：不能把 Tesseract 的結果記成 Paddle 的成績。"""
    fallback = dataclasses.replace(output("E07"), model_version="improved+screen-v2+tesseract-5.5.3+fallback+thr-v5")
    with pytest.raises(ValueError, match="改走 Tesseract"):
        evaluation.evaluate("development", engine="paddle", labels_file=labels_file, load=blank,
                            methods={"improved": lambda pixels: fallback})


def test_evaluation_command_line_passes_the_engine(engine_unset, labels_file, tmp_path, monkeypatch):
    seen = []
    real = evaluation.evaluate
    monkeypatch.setattr(evaluation, "evaluate", lambda split, **kwargs: real(
        split, labels_file=labels_file, load=blank, methods={"improved": engine_recording(seen)}, **kwargs))
    assert evaluation.main(["--split", "development", "--out", str(tmp_path / "default")]) == 0
    assert evaluation.main(["--split", "development", "--engine", "paddle", "--out", str(tmp_path / "paddle")]) == 0
    assert seen == ["tesseract"] * 3 + ["paddle"] * 3, "暖機 1 次＋2 張"
    saved = json.loads((tmp_path / "paddle" / "report.json").read_text(encoding="utf-8"))
    assert saved["run"]["ocr_engine"] == "paddle"


def test_paddle_report_cannot_overwrite_the_committed_tesseract_report(engine_unset, labels_file, tmp_path, monkeypatch):
    """已提交的 reports/<split>/ 是 Tesseract 的報告：--engine paddle 不能 --publish 蓋掉它（一開始就擋，不白跑）。"""
    report = evaluation.evaluate("development", engine="paddle", labels_file=labels_file, load=blank,
                                 methods={"improved": engine_recording([])})
    with pytest.raises(ValueError, match="Tesseract"):
        evaluation.publish(report, tmp_path)
    assert not (tmp_path / "development").exists()
    monkeypatch.setattr(evaluation, "evaluate", lambda *args, **kwargs: pytest.fail("不該開始跑"))
    with pytest.raises(SystemExit):
        evaluation.main(["--split", "development", "--engine", "paddle", "--publish"])


# ---------- 組長複查 P3（#114 之後）：Tesseract 原文 CER 依方法的引擎版本判斷，不只看有沒有讀出文字 ----------
# Paddle 在讀字前就擋下的照片：文字全空、text_source 也是 null，但 model_version 寫的是 Paddle，不是「Tesseract 讀到空字串」。
# 用真的改良版管線（假的 Paddle／Tesseract 讀字器、合成面板照，不需要裝 Paddle），看實際輸出的版本和欄位。

P3_TEXT = {"R1": "ALARM E07 SAT 12.0 C", "R2": "ALARM E12"}


@pytest.fixture
def p3_labels(tmp_path):
    """可讀 2 張（R1 有一個讀值）、應重拍 1 張。"""
    rows = [label("R1", "development", alarm="E07", text=P3_TEXT["R1"], readings=[{"name": "SAT", "value": 12.0, "unit": "C"}]),
            label("R2", "development", alarm="E12", text=P3_TEXT["R2"]),
            label("N1", "development", status="needs_recapture")]
    path = tmp_path / "p3_labels.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


@pytest.fixture
def photos():
    clear = panel_photo()[0]
    return {"clear": clear, "blurred": cv2.GaussianBlur(clear, (0, 0), 12)}


@pytest.fixture
def fake_readers(monkeypatch):
    """Paddle、Tesseract 讀字器都換成假的（回固定的面板字）；點陣重認關掉（假字沒有畫在圖上）。"""
    readers = {"paddle": fake_ocr(engine=PADDLE_READER), "tesseract": fake_ocr()}
    monkeypatch.setattr(paddle_engine, "default_reader", lambda: readers["paddle"])
    monkeypatch.setattr(paddle_engine, "configured_version", lambda: PADDLE_ENGINE)
    monkeypatch.setattr(improved, "_default_ocr", readers["tesseract"])
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: (list(words), []))
    return readers


def run_real(labels_file, engine, pictures, **extra_methods):
    """用真的改良版（evaluation.run_improved_method）跑；pictures 是每張照片用哪張合成圖。"""
    return evaluation.evaluate("development", engine=engine, labels_file=labels_file,
                               load=lambda row: pictures[row["image_id"]],
                               methods={**extra_methods, "improved": evaluation.run_improved_method})


def test_paddle_blocking_every_photo_before_reading_makes_tesseract_cer_not_applicable(p3_labels, photos, fake_readers):
    report = run_real(p3_labels, "paddle", dict.fromkeys(("R1", "R2", "N1"), photos["blurred"]))
    result = report["methods"]["improved"]
    assert not fake_readers["paddle"].calls, "全部在讀字前就被擋下"
    assert all(item["data"]["text_source"] is None and item["data"]["tesseract_text"] is None
               for item in result["per_image"].values()), "文字全空、沒有來源：只看文字分不出是哪個引擎"
    assert "+paddleocr-3.7.0+" in result["model_version"]
    cer = result["metrics"]["cer_tesseract"]
    assert cer["errors"] is None and cer["rate"] is None, "不能把 Paddle 擋下的照片當成 Tesseract 讀到空字串"
    assert "paddleocr-3.7.0" in cer["not_applicable"]
    # 主要指標照算：誤拒的可讀照片留在分母、整段算錯
    metrics, chars = result["metrics"], len(P3_TEXT["R1"]) + len(P3_TEXT["R2"])
    assert (metrics["cer_whole"]["errors"], metrics["cer_whole"]["chars"]) == (chars, chars)
    assert (metrics["alarm_accuracy"]["successes"], metrics["alarm_accuracy"]["total"]) == (0, 2)
    assert metrics["reading_outcomes"] == {"correct": 0, "wrong": 0, "missed": 1}
    assert metrics["readable_false_reject_rate"]["successes"] == 2
    assert "CER（Tesseract 原文）不適用" in evaluation.markdown_report(report)


@pytest.mark.parametrize("read", ["R1", "N1"])
def test_paddle_partly_read_partly_blocked_is_still_not_applicable(p3_labels, photos, fake_readers, read):
    """有的讀到字、有的讀字前被擋：整項仍不適用。讀到字的只有負例（可讀照片全被擋）也一樣。"""
    pictures = {image_id: photos["clear" if image_id == read else "blurred"] for image_id in ("R1", "R2", "N1")}
    result = run_real(p3_labels, "paddle", pictures)["methods"]["improved"]
    sources = {image_id: item["data"]["text_source"] for image_id, item in result["per_image"].items()}
    assert sources[read] is not None and all(sources[i] is None for i in sources if i != read)
    cer = result["metrics"]["cer_tesseract"]
    assert cer["errors"] is None and cer["rate"] is None and "paddleocr-3.7.0" in cer["not_applicable"]
    assert result["metrics"]["cer_whole"]["chars"] == len(P3_TEXT["R1"]) + len(P3_TEXT["R2"]), "分母不變"


def test_tesseract_rejections_keep_the_denominator_and_still_count_as_wrong(p3_labels, photos, fake_readers):
    """
    明確 Tesseract 在讀字前誤拒可讀照片：Tesseract 原文算空字串、留在分母、整段算錯（跟以前一樣，組長 10/10 第 E 點）。
    baseline 的版本也是 Tesseract：讀到空字串照樣算錯，不能被當成不適用。
    """
    baseline = dataclasses.replace(output(None, text=""), model_version="baseline-raw+tesseract-5.5.3+text-v1+regex-v2")
    report = run_real(p3_labels, "tesseract", dict.fromkeys(("R1", "R2", "N1"), photos["blurred"]),
                      baseline=lambda pixels: baseline)
    chars = len(P3_TEXT["R1"]) + len(P3_TEXT["R2"])
    improved_result = report["methods"]["improved"]
    assert not fake_readers["tesseract"].calls and "paddleocr" not in improved_result["model_version"]
    for name in ("baseline", "improved"):
        metrics = report["methods"][name]["metrics"]
        for key in ("cer_whole", "cer_tesseract"):
            assert (metrics[key]["errors"], metrics[key]["chars"]) == (chars, chars), (name, key)
        assert "not_applicable" not in metrics["cer_tesseract"], name
        assert (metrics["alarm_accuracy"]["successes"], metrics["alarm_accuracy"]["total"]) == (0, 2), name
        assert metrics["reading_outcomes"]["missed"] == 1, name
    assert report["methods"]["improved"]["metrics"]["readable_false_reject_rate"]["successes"] == 2
