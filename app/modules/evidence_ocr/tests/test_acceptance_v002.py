"""
M2 第二次獨立驗收工具（acceptance.py；組長 2026-10-16 定案方案 ACCEPTANCE_V002.md）｜測試

全部用合成資料和假的 OCR（不讀正式新照片、不開模型）：
- 固定方法（freeze-method）只記程式、模型、門檻、環境和各方法實際版本，不碰照片；封存（seal）要照片和標註齊全、核對過
- 正式開始前核對資料、標註、程式、模型、環境指紋；預檢失敗而且還沒有任何照片開始，可以修好再來
- 同時只能一個程序跑；同一批資料不能換批次名稱重跑
- 每個「方法 × 照片」呼叫前存 started，完成後馬上存原始結果、版本、耗時；出錯存 failed
- 中斷後：做完的保留；開始了沒做完的記 interrupted、不重跑；只接著做還沒開始的
- 拒答、誤拒、失敗、中斷都留在原本的分母；人工框選另外列；備援的時間算在完整耗時裡
- 五條切換條件用精確分數比，不用四捨五入；分母是 0 算無法判定；契約門檻另外照實列
- 產生報告前再核對：照片、標註、方法固定紀錄要跟封存一樣，執行紀錄要是這次封存的批次；不符就停、舊報告不動
- 沒有完整螢幕四角的照片（截斷負例、非設備畫面）人工框選欄註明「未使用人工框」，不當成人工框選成功

不需要資料庫。
    pytest app/modules/evidence_ocr/tests/test_acceptance_v002.py -q
"""

import fcntl
import json
import os
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import acceptance, evaluation
from app.modules.evidence_ocr.evaluation import MethodOutput

FINGERPRINTS = {"code": {"git_commit": "a" * 40, "dirty": [], "m2_tree_sha256": "c" * 64},
                "model": {"tesseract": "tesseract 5.5.3", "paddle": {"paddleocr": "3.7.0"}},
                "environment": {"python": "3.13.9", "pip_freeze_sha256": "e" * 64}}
VERSIONS = {method: f"{method}-v1" for method in acceptance.ORDER}
READING_TEXT = "SAT 12.3 C OAD 40 % RAT 22.0 C"


# ---------------------------------------------------------------------------
# 合成資料：30 張小圖＋標註（10 乾淨、10 手機、10 負例；可讀 20 張裡 16 張有警報碼）
# ---------------------------------------------------------------------------

def _truth(number: int, alarm: str | None) -> dict:
    text = f"UNIT RTU-{number:02d} ALARM {alarm or 'NONE'} {READING_TEXT}"
    return {"alarm_code": alarm, "normalized_text": text, "screen_region": [[1, 1], [30, 1], [30, 30], [1, 30]],
            "readings": [{"name": "SAT", "value": 12.3, "unit": "C"}, {"name": "OAD", "value": 40, "unit": "%"},
                         {"name": "RAT", "value": 22.0, "unit": "C"}],
            "text_regions": [{"text": text, "bbox": [1, 1, 30, 30]}], "bbox_pending_human_label": False}


def make_dataset(folder: Path) -> Path:
    rows = []
    for number in range(1, 31):
        kind = "clean_generated" if number <= 10 else "phone_recapture" if number <= 20 else "negative"
        image = np.full((240, 320, 3), number * 7 % 255, np.uint8)
        relative = f"images/{kind}/{number:02d}.png"
        (folder / relative).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(folder / relative), image)
        row = {"image_id": f"ACC-{number:02d}", "kind": kind, "split": acceptance.DATASET_ID, "file_path": relative,
               "file_status": "ready", "source_scene_id": f"SRC-{number:02d}",
               "manual_review": {"status": "approved", "reviewer": "MSC", "notes": None}}
        if kind == "negative":
            # 29、30 非設備畫面（沒有螢幕）；24 截斷（只拍到螢幕一角，沒有完整四角）；其他負例有點螢幕四角
            negative_kind = "unrelated" if number > 28 else "cropped" if number == 24 else "blur"
            truth = {"alarm_code": None, "normalized_text": "", "readings": [], "text_regions": [],
                     "screen_region": None if negative_kind in ("unrelated", "cropped") else [[1, 1], [30, 1], [30, 30], [1, 30]]}
            if negative_kind == "cropped":
                truth["screen_region_status"] = "not_fully_visible"
            row.update(quality_status="unrelated" if number > 28 else "needs_recapture", negative_kind=negative_kind,
                       negative_kind_fixed=True, quality_issues=[], ground_truth=truth)
        else:
            row.update(quality_status="readable", quality_issues=[],
                       ground_truth=_truth(number, None if number in (7, 10, 15, 19) else f"E{number + 40:02d}"))
        rows.append(row)
    (folder / "labels.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                                         encoding="utf-8")
    return folder


def labels(folder: Path) -> list[dict]:
    return [json.loads(line) for line in (folder / "labels.jsonl").read_text(encoding="utf-8").splitlines() if line]


def write_labels(folder: Path, rows: list[dict]) -> None:
    (folder / "labels.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def output(row: dict, *, correct: bool = True, quality: str | None = None, status: str = "success",
           model: str = "m-v1", text: str | None = None) -> MethodOutput:
    """一個方法對一張照片的假輸出：correct=True 就照答案輸出，False 就什麼都不輸出（拒答）。"""
    truth = row["ground_truth"]
    readable = row["quality_status"] == "readable"
    shown = quality or (row["quality_status"] if readable else row["quality_status"])
    good = correct and shown == "readable"
    return MethodOutput(
        data={"quality_status": shown, "alarm_code": truth["alarm_code"] if good else None,
              "readings": [dict(item) for item in truth["readings"]] if good else [],
              "recognized_text": text if text is not None else (truth["normalized_text"] if good else ""),
              "tesseract_text": None, "text_source": None},
        status=status, processing_ms=100, model_version=model, warnings=[])


def perfect_runners(calls: list | None = None):
    def make(method):
        def runner(pixels, row):
            if calls is not None:
                calls.append((method, row["image_id"]))
            return output(row, model=VERSIONS[method])
        return runner
    return {method: make(method) for method in acceptance.ORDER}


def fake_warm_up(runners):
    return {"method_versions": dict(VERSIONS), "paddle": {"status": "ok"}, "image_sha256": "f" * 64}


@pytest.fixture
def ready(tmp_path):
    """固定好方法、封存好資料的合成批次（回傳資料夾和輸出資料夾）。"""
    data = make_dataset(tmp_path / "data")
    acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                             runners=perfect_runners())
    acceptance.seal("組長", dataset_dir=data)
    return data, tmp_path / "out"


def run(ready, runners=None, *, collect=None, warm_up=None, batch="acc2-run1", clock=None):
    data, out = ready
    return acceptance.run(batch, dataset_dir=data, out_dir=out, runners=runners or perfect_runners(),
                          collect=collect or (lambda: FINGERPRINTS), warm_up=warm_up or fake_warm_up,
                          **({"clock": clock} if clock else {}))


def journal(ready) -> list[dict]:
    path = acceptance.journal_path(*ready)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ---------------------------------------------------------------------------
# 一、固定方法、封存
# ---------------------------------------------------------------------------

def test_freeze_method_records_versions_without_touching_photos(tmp_path, monkeypatch):
    data = make_dataset(tmp_path / "data")
    monkeypatch.setattr(acceptance, "load_image", lambda *args: pytest.fail("固定方法時不能讀正式照片"))
    lock = acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                                    runners=perfect_runners())
    saved = json.loads((data / acceptance.METHOD_LOCK_NAME).read_text(encoding="utf-8"))
    assert saved == lock
    assert saved["fingerprints"] == FINGERPRINTS and saved["method_versions"] == VERSIONS
    assert saved["locked_by"] == "組長"
    assert saved["thresholds"] == {"switch": acceptance.SWITCH_RULES, "contract": acceptance.CONTRACT_TARGETS}
    with pytest.raises(acceptance.RunRefused, match="已經固定"):
        acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                                 runners=perfect_runners())


def test_freeze_method_records_photos_already_present(tmp_path, monkeypatch):
    """照片早於方法固定（組長 10/17 同意保留並揭露）：固定時照實記下已經在的檔案雜湊，時間用實際固定的時間。"""
    data = make_dataset(tmp_path / "data")
    monkeypatch.setattr(acceptance, "load_image", lambda *args: pytest.fail("只算雜湊，不讀圖、不辨識"))
    lock = acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                                    runners=perfect_runners())
    present = lock["data_present_at_freeze"]
    assert present["photo_count"] == 20 and len(present["files"]) == 30 and "早於" in present["note"]
    assert present["labels_sha256"] == acceptance.sha256_file(data / "labels.jsonl")
    assert lock["locked_at"] >= "2026-10-17", "固定時間是實際執行的時間，不倒填"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert acceptance.freeze_method("組長", dataset_dir=empty, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                                    runners=perfect_runners())["data_present_at_freeze"] is None


def test_seal_lists_photos_changed_since_the_method_was_fixed(tmp_path):
    data = make_dataset(tmp_path / "data")
    acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                             runners=perfect_runners())
    cv2.imwrite(str(data / "images/phone_recapture/12.png"), np.full((240, 320, 3), 3, np.uint8))
    sealed = acceptance.seal("組長", dataset_dir=data)
    assert sealed["photos_changed_since_freeze"] == ["images/phone_recapture/12.png"], "固定方法後換過的照片照實列出"


def test_freeze_method_refuses_uncommitted_code(tmp_path):
    data = make_dataset(tmp_path / "data")
    dirty = {**FINGERPRINTS, "code": {**FINGERPRINTS["code"], "dirty": ["app/modules/evidence_ocr/improved.py"]}}
    with pytest.raises(acceptance.RunRefused, match="還沒提交"):
        acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: dirty, warm_up=fake_warm_up,
                                 runners=perfect_runners())


def test_freeze_method_needs_a_working_paddle_warm_up(tmp_path):
    data = make_dataset(tmp_path / "data")
    broken = lambda runners: {**fake_warm_up(runners), "paddle": {"status": "failed", "error": "沒裝"}}
    with pytest.raises(acceptance.RunRefused, match="暖機"):
        acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=broken,
                                 runners=perfect_runners())


def test_seal_needs_the_method_fixed_first(tmp_path):
    data = make_dataset(tmp_path / "data")
    with pytest.raises(acceptance.RunRefused, match="先固定方法"):
        acceptance.seal("組長", dataset_dir=data)


@pytest.mark.parametrize("change, problem", [
    (lambda rows: rows.pop(), "張數"),
    (lambda rows: rows[12]["manual_review"].update(status="pending"), "核對"),
    (lambda rows: rows[13].update(file_status="pending_capture"), "還沒拍"),
    (lambda rows: [row["ground_truth"].update(alarm_code=None) for row in rows[:5]], "警報碼"),
    (lambda rows: rows[14]["ground_truth"].update(screen_region=None), "四角"),
    (lambda rows: rows[21]["ground_truth"].update(screen_region=None), "四角"),        # 拍到螢幕的負例要點角
    (lambda rows: rows[21]["ground_truth"].update(screen_region_status="not_fully_visible"), "截斷"),
    (lambda rows: rows[23]["ground_truth"].pop("screen_region_status"), "四角"),     # 截斷的也要明確標「沒有完整四角」
])
def test_seal_checks_the_plan_and_labels(tmp_path, change, problem):
    data = make_dataset(tmp_path / "data")
    acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                             runners=perfect_runners())
    rows = labels(data)
    change(rows)
    (data / "labels.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(acceptance.RunRefused, match=problem):
        acceptance.seal("組長", dataset_dir=data)


def test_seal_records_every_file_hash_once(ready):
    data, _ = ready
    sealed = json.loads((data / acceptance.SEAL_NAME).read_text(encoding="utf-8"))
    assert len(sealed["files"]) == 30 and sealed["labels_sha256"]
    assert sealed["method_lock_sha256"] == acceptance.sha256_file(data / acceptance.METHOD_LOCK_NAME)
    with pytest.raises(acceptance.RunRefused, match="已經封存"):
        acceptance.seal("組長", dataset_dir=data)


# ---------------------------------------------------------------------------
# 二、正式開始前的核對
# ---------------------------------------------------------------------------

def test_run_refuses_before_the_data_is_sealed(tmp_path):
    data = make_dataset(tmp_path / "data")
    acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                             runners=perfect_runners())
    with pytest.raises(acceptance.RunRefused, match="封存"):
        run((data, tmp_path / "out"))


@pytest.mark.parametrize("target", ["image", "labels"])
def test_run_refuses_when_photos_or_labels_changed_after_sealing(ready, target):
    data, _ = ready
    path = data / ("images/phone_recapture/12.png" if target == "image" else "labels.jsonl")
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(acceptance.RunRefused, match="資料"):
        run(ready)


@pytest.mark.parametrize("part", ["code", "model", "environment"])
def test_run_refuses_when_code_model_or_environment_changed(ready, part):
    changed = json.loads(json.dumps(FINGERPRINTS))
    changed[part]["changed"] = True
    calls = []
    with pytest.raises(acceptance.RunRefused, match=part):
        run(ready, perfect_runners(calls), collect=lambda: changed)
    assert calls == [], "核對沒過，一張照片都不能跑"


def test_a_new_commit_that_only_adds_data_is_not_a_code_change(ready):
    """固定方法後還要提交 METHOD_LOCK、照片、標註、SEALED（commit 會變）；程式資料夾的樹沒變就不算改程式。"""
    later = json.loads(json.dumps(FINGERPRINTS))
    later["code"]["git_commit"] = "b" * 40
    assert run(ready, collect=lambda: later)["finished"]


def test_code_tree_change_is_refused(ready):
    changed = json.loads(json.dumps(FINGERPRINTS))
    changed["code"]["trees"] = {"app": "9" * 40}
    with pytest.raises(acceptance.RunRefused, match="code"):
        run(ready, collect=lambda: changed)


def test_code_fingerprint_uses_git_trees_of_the_code_folders():
    calls = []

    def fake(cmd, **options):
        calls.append(cmd)
        return {"rev-parse": "t" * 40}.get(cmd[1], "")

    code = acceptance.code_fingerprint(fake)
    assert set(code["trees"]) == set(acceptance.CODE_PATHS)
    assert ["git", "rev-parse", "HEAD:requirements-paddle-server.txt"] in calls
    assert len(code["m2_tree_sha256"]) == 64


def test_only_m2_code_changes_count_as_dirty():
    """M2 的說明文件、測試、報告沒提交不算改方法；.py／門檻 .json 才算；其他模組完全不看。"""
    def fake(cmd, **options):
        if cmd[1] == "status":
            return (" M app/modules/evidence_ocr/README.md\n M app/modules/evidence_ocr/tests/test_x.py\n"
                    " M app/modules/evidence_ocr/improved.py\n M requirements.txt\n")
        return "t" * 40

    assert acceptance.code_fingerprint(fake)["dirty"] == ["M app/modules/evidence_ocr/improved.py", "M requirements.txt"]


def test_warm_up_versions_must_match_the_fixed_method(ready):
    other = lambda runners: {**fake_warm_up(runners), "method_versions": {**VERSIONS, "improved_paddle": "other"}}
    with pytest.raises(acceptance.RunRefused, match="improved_paddle"):
        run(ready, warm_up=other)


def test_failed_preflight_can_be_retried_before_any_photo_started(ready):
    changed = {**FINGERPRINTS, "environment": {"python": "3.12"}}
    with pytest.raises(acceptance.RunRefused):
        run(ready, collect=lambda: changed)
    assert not any(line["kind"] == "started" for line in journal(ready))
    summary = run(ready)
    assert summary["finished"] and summary["completed"] == 30 * len(acceptance.ORDER)
    kinds = [line["kind"] for line in journal(ready)]
    assert kinds.count("preflight") == 2 and kinds.index("started") > max(i for i, k in enumerate(kinds) if k == "preflight")


# ---------------------------------------------------------------------------
# 三、只跑一次、互斥、換名稱
# ---------------------------------------------------------------------------

def test_another_process_cannot_run_at_the_same_time(ready):
    path = acceptance.journal_path(*ready)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(acceptance.RunRefused, match="另一個"):
            run(ready)


def test_same_data_cannot_be_rerun_under_a_new_batch_name(ready):
    run(ready, batch="acc2-run1")
    with pytest.raises(acceptance.RunRefused, match="acc2-run1"):
        run(ready, batch="acc2-run2")


def test_a_finished_batch_does_not_run_anything_again(ready):
    run(ready)
    calls = []
    summary = run(ready, perfect_runners(calls))
    assert calls == [] and summary["finished"] and summary["already_done"] == 30 * len(acceptance.ORDER)


# ---------------------------------------------------------------------------
# 四、逐筆保存、失敗、中斷續跑
# ---------------------------------------------------------------------------

def test_each_item_saves_started_before_the_call_and_result_right_after(ready):
    seen_started = []

    def runner(pixels, row):
        seen_started.append(any(line["kind"] == "started" and line["image_id"] == row["image_id"]
                                and line["method"] == "baseline_tesseract" for line in journal(ready)))
        return output(row, model=VERSIONS["baseline_tesseract"])

    runners = {**perfect_runners(), "baseline_tesseract": runner}
    run(ready, runners)
    assert seen_started and all(seen_started), "呼叫方法之前 started 就已經寫進磁碟"
    lines = journal(ready)
    done = [line for line in lines if line["kind"] == "completed"]
    assert len(done) == 30 * len(acceptance.ORDER)
    first = done[0]
    saved = json.loads((acceptance.batch_dir(*ready) / first["result_file"]).read_text(encoding="utf-8"))
    assert saved["model_version"] == first["model_version"] == VERSIONS[first["method"]]
    assert saved["data"]["quality_status"] and saved["wall_ms"] == first["wall_ms"] and "processing_ms" in saved
    assert first["result_sha256"] == acceptance.sha256_file(acceptance.batch_dir(*ready) / first["result_file"])


def test_a_failed_item_is_recorded_and_the_run_goes_on(ready):
    def broken(pixels, row):
        if row["image_id"] == "ACC-03":
            raise RuntimeError("引擎掛了")
        return output(row, model=VERSIONS["improved_paddle"])

    summary = run(ready, {**perfect_runners(), "improved_paddle": broken})
    failed = [line for line in journal(ready) if line["kind"] == "failed"]
    assert summary["finished"] and len(failed) == 1
    assert failed[0]["image_id"] == "ACC-03" and "引擎掛了" in failed[0]["error"] and failed[0]["wall_ms"] is not None


def test_interrupted_item_is_kept_as_interrupted_and_not_rerun(ready):
    calls = []

    def crash_on_fifth(pixels, row):
        calls.append(row["image_id"])
        if len(calls) == 5:
            raise KeyboardInterrupt   # 模擬程式被中斷（不是一般例外）
        return output(row, model=VERSIONS["baseline_tesseract"])

    with pytest.raises(KeyboardInterrupt):
        run(ready, {**perfect_runners(), "baseline_tesseract": crash_on_fifth})
    assert sum(line["kind"] == "completed" for line in journal(ready)) == 4

    again = []
    summary = run(ready, perfect_runners(again))
    assert ("baseline_tesseract", "ACC-05") not in again, "開始了沒做完的不重跑"
    assert ("baseline_tesseract", "ACC-01") not in again, "做完的保留、不重跑"
    assert ("baseline_tesseract", "ACC-06") in again, "還沒開始的接著做"
    interrupted = [line for line in journal(ready) if line["kind"] == "interrupted"]
    assert [(line["method"], line["image_id"]) for line in interrupted] == [("baseline_tesseract", "ACC-05")]
    assert summary["finished"] and summary["interrupted"] == 1


def test_resume_rechecks_the_fingerprints(ready):
    def crash(pixels, row):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(ready, {**perfect_runners(), "baseline_tesseract": crash})
    changed = {**FINGERPRINTS, "model": {"tesseract": "tesseract 5.6.0"}}
    calls = []
    with pytest.raises(acceptance.RunRefused, match="model"):
        run(ready, perfect_runners(calls), collect=lambda: changed)
    assert calls == []


def test_result_files_are_never_overwritten(ready):
    run(ready)
    path = acceptance.batch_dir(*ready) / "results" / "improved_paddle" / "ACC-01.json"
    with pytest.raises(FileExistsError):
        acceptance.write_once(path, {"data": "改過"})


# ---------------------------------------------------------------------------
# 五、評分：分母、人工框選、耗時
# ---------------------------------------------------------------------------

def outcomes_for(rows, overrides=None):
    """每張都照答案輸出（完成），再套用 overrides：{image_id: outcome}。"""
    result = {row["image_id"]: {"state": "completed", "output": output(row), "wall_ms": 100.0} for row in rows}
    result.update(overrides or {})
    return result


def test_refusals_false_rejects_failures_and_interruptions_stay_in_the_denominators(tmp_path):
    rows = labels(make_dataset(tmp_path))
    by_id = {row["image_id"]: row for row in rows}
    metrics = acceptance.score(rows, outcomes_for(rows, {
        "ACC-01": {"state": "completed", "output": output(by_id["ACC-01"], correct=False), "wall_ms": 90.0},   # 拒答
        "ACC-02": {"state": "completed", "output": output(by_id["ACC-02"], quality="needs_recapture"), "wall_ms": 80.0},  # 誤拒
        "ACC-03": {"state": "failed", "output": None, "wall_ms": 70.0, "error": "引擎掛了"},
        "ACC-04": {"state": "interrupted", "output": None, "wall_ms": None},
        "ACC-21": {"state": "failed", "output": None, "wall_ms": 60.0, "error": "引擎掛了"},   # 負例出錯
    }))
    assert metrics["alarm_accuracy"]["total"] == 16 and metrics["alarm_accuracy"]["successes"] == 12
    assert metrics["reading_accuracy"]["total"] == 60 and metrics["reading_accuracy"]["successes"] == 48
    assert metrics["cer_whole"]["chars"] == sum(len(row["ground_truth"]["normalized_text"]) for row in rows[:20])
    assert metrics["unreadable_recall"] == {**metrics["unreadable_recall"], "successes": 9, "total": 10}
    assert metrics["unreadable_precision"]["total"] == 10, "失敗的負例沒有拒收，不算進拒收分母；誤拒那張算"
    assert metrics["unreadable_precision"]["successes"] == 9
    assert metrics["readable_false_reject_rate"]["successes"] == 1
    assert metrics["failures"] == {"failed": ["ACC-03", "ACC-21"], "interrupted": ["ACC-04"], "not_started": []}
    assert metrics["high_confidence_error_rate"]["total"] == 30


def test_zero_denominator_is_undetermined_not_a_pass(tmp_path):
    rows = labels(make_dataset(tmp_path))
    nothing_rejected = outcomes_for(rows, {row["image_id"]: {"state": "completed", "wall_ms": 50.0,
                                                             "output": output(row, quality="readable", correct=False)}
                                           for row in rows if row["kind"] == "negative"})
    metrics = acceptance.score(rows, nothing_rejected)
    assert metrics["unreadable_precision"]["total"] == 0 and metrics["unreadable_precision"]["rate"] is None
    decision = acceptance.decide(acceptance.score(rows, outcomes_for(rows)), metrics)
    assert decision["conditions"]["unreadable_precision"]["met"] is None
    assert decision["switch_to_paddle"] is False


def test_latency_counts_the_whole_call_and_is_undetermined_when_a_time_is_missing(tmp_path):
    rows = labels(make_dataset(tmp_path))
    complete = acceptance.score(rows, outcomes_for(rows, {"ACC-05": {"state": "completed", "output": output(rows[4]),
                                                                     "wall_ms": 6000.0}}))
    assert complete["latency_ms"]["complete"] is True and complete["latency_ms"]["p95"] == 100.0
    assert complete["latency_ms"]["max"] == 6000.0
    missing = acceptance.score(rows, outcomes_for(rows, {"ACC-05": {"state": "interrupted", "output": None,
                                                                    "wall_ms": None}}))
    assert missing["latency_ms"]["complete"] is False and missing["latency_ms"]["missing"] == ["ACC-05"]


def test_fallback_time_is_part_of_the_paddle_item(ready):
    ticks = iter([0.0, 0.0] + [float(i) for i in range(1, 10000)])

    def clock():
        return next(ticks)

    def paddle_with_fallback(pixels, row):
        for _ in range(3):   # Paddle 失敗、退回 Tesseract：時間都在這一次呼叫裡
            clock()
        return output(row, model=VERSIONS["improved_paddle"] + "+fallback")

    run(ready, {**perfect_runners(), "improved_paddle": paddle_with_fallback}, clock=clock)
    paddle = [line for line in journal(ready) if line["kind"] == "completed" and line["method"] == "improved_paddle"]
    assert all(line["wall_ms"] >= 3000 for line in paddle), "量的是整個呼叫（含退回 Tesseract），不是方法自己回報的時間"


def test_report_lists_manual_screen_separately_and_counts_paddle_fallbacks(ready):
    def manual_bad(pixels, row):
        return output(row, correct=False, model=VERSIONS["improved_paddle_manual"])

    def paddle_fallback(pixels, row):
        model = VERSIONS["improved_paddle"] + ("+fallback" if row["image_id"] == "ACC-02" else "")
        return output(row, model=model)

    run(ready, {**perfect_runners(), "improved_paddle_manual": manual_bad, "improved_paddle": paddle_fallback})
    report = acceptance.report("acc2-run1", dataset_dir=ready[0], out_dir=ready[1])
    assert set(report["scored"]) == set(acceptance.SCORED) and set(report["reference"]) == set(acceptance.REFERENCE)
    assert report["decision"]["switch_to_paddle"] is True, "人工框選那一欄再差也不影響切換判斷"
    assert report["scored"]["improved_paddle"]["paddle_fallbacks"] == ["ACC-02"]
    assert (acceptance.batch_dir(*ready) / "report.md").is_file()


def test_seal_refuses_photos_or_labels_changed_after_confirmation(tmp_path):
    from app.modules.evidence_ocr import labeling
    data = make_dataset(tmp_path / "data")
    rows = labels(data)
    for row in rows:
        row["manual_review"]["fingerprint"] = labeling.review_fingerprint(row, data)    # 確認時記下的版本
    write_labels(data, rows)
    cv2.imwrite(str(data / "images/phone_recapture/12.png"), np.full((240, 320, 3), 3, np.uint8))   # 確認後照片換了
    rows[2]["ground_truth"]["normalized_text"] += " X"                                           # 確認後答案改了
    write_labels(data, rows)
    acceptance.freeze_method("組長", dataset_dir=data, collect=lambda: FINGERPRINTS, warm_up=fake_warm_up,
                             runners=perfect_runners())
    with pytest.raises(acceptance.RunRefused) as error:
        acceptance.seal("組長", dataset_dir=data)
    assert "ACC-12" in str(error.value) and "ACC-03" in str(error.value) and "重新核對" in str(error.value)


def test_seal_lists_confirmations_without_a_version(ready):
    sealed = json.loads((ready[0] / acceptance.SEAL_NAME).read_text(encoding="utf-8"))
    assert len(sealed["approved_without_version"]) == 30, "合成資料的確認沒有版本紀錄：照實列出"


def test_seal_accepts_a_cropped_photo_without_full_corners(ready):
    sealed = json.loads((ready[0] / acceptance.SEAL_NAME).read_text(encoding="utf-8"))
    assert "images/negative/24.png" in sealed["files"], "截斷負例如實標「沒有完整四角」也能封存"


# ---------------------------------------------------------------------------
# 五之二、產生報告前核對封存與執行批次（組長 2026-10-17 審查 #107）
# ---------------------------------------------------------------------------

def report(ready) -> dict:
    return acceptance.report("acc2-run1", dataset_dir=ready[0], out_dir=ready[1])


def report_files(folder: Path) -> dict[str, bytes]:
    return {name: (folder / name).read_bytes() for name in ("report.json", "report.md") if (folder / name).is_file()}


def test_report_can_be_recomputed_and_records_what_it_checked(ready):
    run(ready)
    first = report(ready)
    before = report_files(acceptance.batch_dir(*ready))
    assert report(ready) == first and report_files(acceptance.batch_dir(*ready)) == before, "什麼都沒改，重算一模一樣"
    sealed = json.loads((ready[0] / acceptance.SEAL_NAME).read_text(encoding="utf-8"))
    assert (first["data_digest"], first["labels_sha256"], first["method_lock_sha256"]) == (
        sealed["digest"], sealed["labels_sha256"], sealed["method_lock_sha256"])
    assert first["journal_sha256"] == acceptance.sha256_file(acceptance.journal_path(*ready))


def _change_answers(data: Path) -> None:
    """只改答案（警報碼、完整文字），沒有重跑辨識：組長重現時成績從 16/16 變 0/16。"""
    rows = labels(data)
    for row in rows:
        truth = row["ground_truth"]
        if row["quality_status"] == "readable":
            truth["alarm_code"] = "E99" if truth["alarm_code"] else None
            truth["normalized_text"] = "CHANGED " + truth["normalized_text"]
    write_labels(data, rows)


CHANGES = {
    "answers": _change_answers,
    "photo": lambda data: cv2.imwrite(str(data / "images/phone_recapture/12.png"), np.full((240, 320, 3), 3, np.uint8)),
    "method_lock": lambda data: (data / acceptance.METHOD_LOCK_NAME).write_text(
        (data / acceptance.METHOD_LOCK_NAME).read_text(encoding="utf-8") + " ", encoding="utf-8"),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_report_refuses_after_sealed_data_changed_and_keeps_the_old_report(ready, change):
    run(ready)
    report(ready)
    folder = acceptance.batch_dir(*ready)
    before = report_files(folder)
    CHANGES[change](ready[0])
    with pytest.raises(acceptance.RunRefused, match="封存"):
        report(ready)
    assert report_files(folder) == before, "核對沒過就不寫，原本的報告一個 byte 都不變"


def test_report_is_not_written_at_all_when_the_check_fails(ready):
    run(ready)
    _change_answers(ready[0])
    with pytest.raises(acceptance.RunRefused, match="封存"):
        report(ready)
    assert report_files(acceptance.batch_dir(*ready)) == {}


@pytest.mark.parametrize("field, value", [("data_digest", "0" * 64), ("method_lock_sha256", "0" * 64),
                                          ("dataset_id", "draft-v001")])
def test_report_refuses_a_journal_that_does_not_belong_to_this_seal(ready, field, value):
    run(ready)
    report(ready)
    folder = acceptance.batch_dir(*ready)
    before = report_files(folder)
    path = acceptance.journal_path(*ready)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    lines[0][field] = value
    path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    with pytest.raises(acceptance.RunRefused, match="封存"):
        report(ready)
    assert report_files(folder) == before


def test_resealed_data_has_no_batch_and_the_old_report_stays(ready):
    run(ready)
    report(ready)
    old = acceptance.batch_dir(*ready)
    before = report_files(old)
    _change_answers(ready[0])
    (ready[0] / acceptance.SEAL_NAME).unlink()
    acceptance.seal("組長", dataset_dir=ready[0])
    with pytest.raises(acceptance.RunRefused, match="找不到"):
        report(ready)
    assert report_files(old) == before and not acceptance.batch_dir(*ready).exists()


def test_report_marks_photos_without_a_manual_frame(ready):
    run(ready)
    data = report(ready)
    unavailable = data["manual_frame_unavailable"]
    assert set(unavailable) == {"ACC-24", "ACC-29", "ACC-30"}
    assert "沒有完整" in unavailable["ACC-24"] and "沒有螢幕" in unavailable["ACC-29"]
    text = (acceptance.batch_dir(*ready) / "report.md").read_text(encoding="utf-8")
    assert "未使用人工框" in text and "ACC-24" in text


def test_manual_runner_notes_when_the_manual_frame_could_not_be_used(monkeypatch):
    monkeypatch.setattr(evaluation, "run_improved_manual_screen",
                        lambda pixels, row: MethodOutput({}, "success", 1, "screen-manual", []))
    runner = acceptance.method_runners()["improved_paddle_manual"]
    pixels = np.zeros((240, 320, 3), np.uint8)
    framed = {"ground_truth": {"screen_region": [[10, 10], [300, 10], [300, 230], [10, 230]]}}
    cropped = {"ground_truth": {"screen_region": None, "screen_region_status": "not_fully_visible"}}
    outside = {"ground_truth": {"screen_region": [[-50, 10], [300, 10], [300, 230], [-50, 230]]}}
    assert runner(pixels, framed).warnings == []
    assert any("未使用人工框" in warning and "沒有完整" in warning for warning in runner(pixels, cropped).warnings)
    assert any("未使用人工框" in warning for warning in runner(pixels, outside).warnings), "四角不合格時照常自動找，也要註明"


def test_score_matches_the_contract_evaluation_when_nothing_failed(tmp_path):
    rows = labels(make_dataset(tmp_path))
    by_id = {row["image_id"]: row for row in rows}
    mixed = {row["image_id"]: output(row, correct=row["image_id"] not in ("ACC-01", "ACC-12"),
                                     quality="needs_recapture" if row["image_id"] == "ACC-02" else None,
                                     text="UNIT RTU-03 ALRM" if row["image_id"] == "ACC-03" else None)
             for row in rows}
    ours = acceptance.score(rows, {key: {"state": "completed", "output": value, "wall_ms": float(value.processing_ms)}
                                   for key, value in mixed.items()})
    theirs = evaluation.compute_metrics(rows, mixed)
    for name in ("alarm_accuracy", "reading_accuracy", "unreadable_recall", "unreadable_precision",
                 "readable_false_reject_rate"):
        assert (ours[name]["successes"], ours[name]["total"]) == (theirs[name]["successes"], theirs[name]["total"]), name
    assert (ours["cer_whole"]["errors"], ours["cer_whole"]["chars"]) == (theirs["cer_whole"]["errors"], theirs["cer_whole"]["chars"])
    assert ours["high_confidence_error_rate"]["successes"] == theirs["high_confidence_error_rate"]["successes"]
    assert by_id  # 同一批資料


# ---------------------------------------------------------------------------
# 六、切換規則與契約門檻
# ---------------------------------------------------------------------------

def metrics(alarm=(16, 16), cer=(0, 1000), reading=(60, 60), recall=(10, 10), precision=(10, 10), hce=(0, 30),
            p95=900.0, complete=True):
    ratio = lambda pair: {"successes": pair[0], "total": pair[1]}
    return {"alarm_accuracy": ratio(alarm), "cer_whole": {"errors": cer[0], "chars": cer[1]},
            "reading_accuracy": ratio(reading), "unreadable_recall": ratio(recall),
            "unreadable_precision": ratio(precision), "high_confidence_error_rate": ratio(hce),
            "latency_ms": {"p95": p95, "complete": complete}}


def test_switch_when_all_five_conditions_hold():
    decision = acceptance.decide(metrics(), metrics())
    assert decision["switch_to_paddle"] is True
    assert all(item["met"] is True for item in decision["conditions"].values())


@pytest.mark.parametrize("paddle, failing", [
    (metrics(hce=(2, 30)), "high_confidence_error_rate"),        # 6.7% > 5%
    (metrics(recall=(8, 10)), "unreadable_recall"),              # 80% < 90%
    (metrics(precision=(7, 9)), "unreadable_precision"),         # 77.8% < 80%
    (metrics(p95=5000.1), "latency_p95"),
    (metrics(complete=False), "latency_p95"),
    (metrics(alarm=(15, 16)), "not_worse_than_tesseract"),
    (metrics(cer=(1, 1000)), "not_worse_than_tesseract"),
])
def test_any_failing_condition_keeps_tesseract(paddle, failing):
    decision = acceptance.decide(metrics(), paddle)
    assert decision["switch_to_paddle"] is False
    assert decision["conditions"][failing]["met"] in (False, None)


def test_boundaries_are_inclusive():
    decision = acceptance.decide(metrics(), metrics(hce=(1, 20), recall=(9, 10), precision=(4, 5), p95=5000.0))
    assert decision["switch_to_paddle"] is True


def test_comparison_uses_exact_fractions_not_rounded_rates():
    """85/100 和 84/99 四捨五入到兩位都是 0.85，但 84/99 比較差：要判成變差。"""
    tesseract, paddle = metrics(reading=(85, 100)), metrics(reading=(84, 99))
    assert round(85 / 100, 2) == round(84 / 99, 2)
    decision = acceptance.decide(tesseract, paddle)
    assert decision["conditions"]["not_worse_than_tesseract"]["met"] is False
    assert Fraction(84, 99) < Fraction(85, 100)


def test_contract_thresholds_are_reported_separately_from_the_switch():
    weak = metrics(alarm=(12, 16), cer=(150, 1000), reading=(50, 60))
    decision = acceptance.decide(weak, weak)
    assert decision["switch_to_paddle"] is True, "同批不比 Tesseract 差就可以切換"
    contract = acceptance.contract_marks(weak)
    assert contract["alarm_accuracy"]["met"] is False and contract["cer_whole"]["met"] is False
    assert contract["reading_accuracy"]["met"] is False and contract["unreadable_recall"]["met"] is True


# ---------------------------------------------------------------------------
# 七、真的方法：每個方法用對的讀字引擎，跑完環境變數還原
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("before", ["tesseract", "paddle", None])
def test_real_runners_switch_the_ocr_engine_per_method(monkeypatch, before):
    """
    不管外面設了什麼（含產品 10/17 起的預設：沒設＝Paddle），每個方法照樣用自己的引擎，跑完還原成原本的設定。
    acceptance 共用 evaluation 的方法，所以那些方法不能鎖死成 Tesseract（組長複查 #114）。
    """
    from app.modules.evidence_ocr import improved

    seen = []
    fake = lambda *args: seen.append(improved.ocr_engine_choice()) or MethodOutput({}, "success", 1, "x", [])
    monkeypatch.setattr(evaluation, "run_improved_method", fake)
    monkeypatch.setattr(evaluation, "run_improved_manual_screen", fake)
    monkeypatch.setattr(evaluation, "run_baseline_method", fake)
    if before is None:
        monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    else:
        monkeypatch.setenv(improved.OCR_ENGINE_ENV, before)
    runners = acceptance.method_runners()
    for method in acceptance.ORDER:
        runners[method](np.zeros((4, 4, 3), np.uint8), {"ground_truth": {}})
    assert seen == ["tesseract", "tesseract", "paddle", "tesseract", "paddle"]
    assert os.environ.get(improved.OCR_ENGINE_ENV) == before
