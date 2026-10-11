"""
評估程式（evaluation.py）和選門檻（calibrate.py）：讀資料不碰 holdout、指標算法、相對改善規則、門檻選法。
用假的 labels.jsonl 和假的方法，不跑 OCR、不讀真的資料集。

    pytest app/modules/evidence_ocr/tests/test_evaluation.py -q
"""

import json

import numpy as np
import pytest

from app.modules.evidence_ocr import calibrate, evaluation, improved
from app.modules.evidence_ocr.evaluation import MethodOutput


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


def test_tesseract_cer_needs_a_separate_run_when_the_main_engine_is_not_tesseract():
    """主引擎不是 Tesseract（例如 Paddle）時 tesseract_text 是 null，要另外跑 Tesseract 對照，不能當成空字串。"""
    rows = [label("A", "development", alarm="E07")]
    paddle = output("E07", source={**TESSERACT_SOURCE, "engine": "paddleocr-3.0"})
    paddle.data["tesseract_text"] = None
    with pytest.raises(ValueError, match="Tesseract"):
        evaluation.compute_metrics(rows, {"A": paddle})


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

