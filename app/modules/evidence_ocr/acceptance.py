"""
M2 第二次獨立驗收（acceptance-v002）的執行工具（組長 2026-10-16 定案方案：ACCEPTANCE_V002.md）

在正式 Mac、Paddle 伺服器環境（requirements-paddle-server.txt）的專案根目錄，照順序執行：

    python -m app.modules.evidence_ocr.acceptance freeze-method --by 組長   ① 拍照前固定方法：程式、模型、門檻、環境、各方法實際版本
    python -m app.modules.evidence_ocr.acceptance seal --by 組長            ② 照片、標註齊全且核對過後封存：每個檔案的 SHA-256
    python -m app.modules.evidence_ocr.acceptance run --batch <名稱>        ③ 正式驗收（只跑一次；中斷了用同一個名稱再執行就接著做）
    python -m app.modules.evidence_ocr.acceptance report --batch <名稱>     ④ 算指標、照五條切換規則判斷、寫報告

規矩（定案方案第 2～5 節）：
- 固定方法時不讀任何正式照片；暖機用固定的合成圖（warm_up_image），Paddle 兩個讀字器另外用 paddle_engine.warm_up() 暖機。
  照片已經先拍好的話（10/17 這批），只算 SHA-256 照實記下（data_present_at_freeze），不解碼、不辨識；固定時間是實際時間，不倒填。
- 封存：照片、標註都核對確認，而且確認對應目前的版本（照片＋標註改過要重新核對）；沒有版本紀錄的確認、固定後換過的照片照實列出。
- 正式開始前核對：資料（照片、標註）跟封存時一樣、程式／模型／環境跟固定方法時一樣、暖機時各方法的實際版本跟固定時一樣；
  不符就停。還沒有任何照片開始前，預檢沒過可以修好再來；開始之後不符就停，不能混不同版本。
- 同一批資料只能有一個批次名稱；同時只能一個程序在跑（檔案鎖）。
- 每個「方法 × 照片」：呼叫前寫 started（落盤），做完馬上存原始結果檔（不能覆寫）、版本、耗時，再寫 completed；
  出錯寫 failed 和原因。中斷後再執行：completed／failed 保留；started 沒有結束的記 interrupted（算失敗、不重跑）；只做還沒開始的。
- 評分（score）：拒答、可讀照片誤拒、失敗、中斷都留在原本適用的分母，按沒答對算；失敗、中斷不算拒收。分母是 0 回 null（無法判定）。
  耗時是工具量的整個呼叫（含重讀、Paddle 失敗後退回 Tesseract），有任何一張沒有耗時就標「無法完整判定」。
- 切換（decide）：五條全部成立才改 Paddle；比較用精確分數（Fraction），不用四捨五入後的比例。契約門檻（contract_marks）另外照實列。
- 人工框選（*_manual）是參考欄：用標註的螢幕四角，不混進全自動成績、不用來判斷切換。
  沒有完整四角的照片（截斷負例標 not_fully_visible、非設備畫面）或四角不能當人工框的，照常自動找螢幕，報告註明「未使用人工框」。
- 報告（report）寫檔前再核對：照片、標註、方法固定紀錄跟封存一樣，執行紀錄是這次封存的批次；不符就停，原本的報告不動、不重跑辨識。

批次的紀錄在 runtime/m2_acceptance/<資料指紋>/（journal.jsonl、results/、report.json、report.md），只留本機；
跑完、報告確認後再另外提交彙總。
"""

import argparse
import dataclasses
import fcntl
import hashlib
import json
import os
import platform
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from fractions import Fraction
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

import numpy as np

from app.common import release_manifest
from app.modules.evidence_ocr import evaluation, improved, screen
from app.modules.evidence_ocr.evaluation import (MethodOutput, alarm_of, edit_distance, normalize,
                                                 percentile_nearest_rank, reading_outcomes)
from app.modules.evidence_ocr.image_files import check_image
from app.modules.evidence_ocr.labeling import NOT_FULLY_VISIBLE, allows_missing_corners, review_is_stale

ROOT = Path(__file__).resolve().parents[3]
DATASET_ID = "acceptance-v002"
DATASET_DIR = ROOT / "data_factory" / "releases" / DATASET_ID / "m2"
OUTPUT_DIR = ROOT / "runtime" / "m2_acceptance"
METHOD_LOCK_NAME = "METHOD_LOCK.json"
SEAL_NAME = "SEALED.json"
TAIPEI = ZoneInfo("Asia/Taipei")

# 三種固定方法（預設切換只比後兩者，baseline 留作對照）＋兩欄人工框選參考
SCORED = ("baseline_tesseract", "improved_tesseract", "improved_paddle")
REFERENCE = ("improved_tesseract_manual", "improved_paddle_manual")
ORDER = SCORED + REFERENCE
METHOD_LABELS = {"baseline_tesseract": "baseline（原圖 Tesseract）", "improved_tesseract": "Tesseract 改良版",
                 "improved_paddle": "Paddle 改良版", "improved_tesseract_manual": "Tesseract 改良版（人工框選，參考）",
                 "improved_paddle_manual": "Paddle 改良版（人工框選，參考）"}
PLAN = {"clean_generated": 10, "phone_recapture": 10, "negative": 10}
MIN_ALARM_IMAGES = 15
# 定案方案第 4 節的五條（分數寫成字串，JSON 存得下，比的時候轉成 Fraction）
SWITCH_RULES = {"high_confidence_error_rate_max": "1/20", "unreadable_recall_min": "9/10",
                "unreadable_precision_min": "4/5", "latency_p95_ms_max": 5000,
                "not_worse_than_tesseract": ["alarm_accuracy", "cer_whole", "reading_accuracy"]}
# 契約第 9 節的七項門檻（照實列達標／未達標，跟切換分開）
CONTRACT_TARGETS = {"alarm_accuracy_min": "9/10", "cer_whole_max": "3/25", "reading_accuracy_min": "17/20",
                    "unreadable_recall_min": "9/10", "unreadable_precision_min": "4/5",
                    "high_confidence_error_rate_max": "1/20", "latency_p95_ms_max": 5000}
# 會影響 M2 辨識結果的程式：M2 自己的 .py／.json（不含測試、報告、說明文件；見 m2_tree_sha256），以及下面這些
# （M2 管線只依賴自己的程式；release_manifest 是算指紋用的）。其他模組合併新程式不影響這次驗收。
CODE_PATHS = ("app/common/release_manifest.py", "requirements.txt", "constraints.txt", "requirements-paddle-server.txt",
              "data_factory/generators")
M2_CODE_DIR = "app/modules/evidence_ocr"


class RunRefused(Exception):
    """不能開始或不能接續（原因寫在訊息裡）。"""


# ===========================================================================
# 小工具
# ===========================================================================

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _now() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True, default=str) + "\n"


def write_once(path: Path, value: Any) -> None:
    """寫一個新檔（已經存在就丟 FileExistsError，不覆寫），寫完落盤。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        file.write(_json_text(value))
        file.flush()
        os.fsync(file.fileno())


def _append(journal, line: dict[str, Any]) -> None:
    journal.write(json.dumps({**line, "at": _now()}, ensure_ascii=False, default=str) + "\n")
    journal.flush()
    os.fsync(journal.fileno())


def load_rows(dataset_dir: Path = DATASET_DIR) -> list[dict[str, Any]]:
    path = dataset_dir / "labels.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_image(dataset_dir: Path, row: dict[str, Any]) -> np.ndarray:
    """讀一張正式照片（跟上傳時一樣用 check_image，會依 EXIF 轉正）。只在正式驗收時呼叫。"""
    return check_image((dataset_dir / row["file_path"]).read_bytes()).pixels


def _differences(saved: Any, current: Any, where: str) -> list[str]:
    if isinstance(saved, dict) and isinstance(current, dict):
        problems = []
        for key in sorted(set(saved) | set(current)):
            problems += _differences(saved.get(key), current.get(key), f"{where}.{key}")
        return problems
    return [] if saved == current else [f"{where}：固定時 {saved!r}，現在 {current!r}"]


# ===========================================================================
# 指紋：程式、模型、環境（固定方法時記，正式開始和接續時再算一次比對）
# ===========================================================================

def _is_m2_code(path: Path) -> bool:
    """M2 資料夾裡會影響辨識的檔案：.py、.json（門檻檔），不含 tests/、reports/、__pycache__。"""
    parts = path.parts
    return path.suffix in (".py", ".json") and not ({"tests", "reports", "__pycache__"} & set(parts))


def code_fingerprint(run: Callable = release_manifest.run_command) -> dict[str, Any]:
    """
    程式的指紋：程式資料夾在 HEAD 的 Git 樹雜湊（trees）、還沒提交的修改（dirty）、M2 程式檔的雜湊。
    git_commit 只記下來追溯、不拿來比：固定方法後還要提交 METHOD_LOCK、照片、標註、SEALED，commit 一定會變，
    但只要程式資料夾的樹沒變，方法就沒變。
    """
    status = run(["git", "status", "--porcelain", "--", *CODE_PATHS, M2_CODE_DIR]) or ""
    dirty = [line.strip() for line in status.splitlines()
             if line.strip() and (not line[3:].startswith(M2_CODE_DIR) or _is_m2_code(Path(line[3:].strip())))]
    m2_files = sorted(path for path in (ROOT / M2_CODE_DIR).rglob("*") if path.is_file() and _is_m2_code(path))
    return {"git_commit": (run(["git", "rev-parse", "HEAD"]) or "").strip(),
            "trees": {path: (run(["git", "rev-parse", f"HEAD:{path}"]) or "").strip() for path in CODE_PATHS},
            "dirty": dirty,
            "m2_tree_sha256": release_manifest.tree_sha256(m2_files, ROOT)}


def model_fingerprint(run: Callable = release_manifest.run_command) -> dict[str, Any]:
    """兩條改良版管線的版本、門檻檔、Paddle 套件與模型檔雜湊（照 release manifest 的同一套算法）。"""
    return {"tesseract": release_manifest._m2(run, "tesseract"), "paddle": release_manifest._m2(run, "paddle"),
            "tesseract_version": release_manifest._version_line(run(["tesseract", "--version"]))}


def environment_fingerprint(run: Callable = release_manifest.run_command) -> dict[str, Any]:
    import cv2

    freeze = sorted(f"{dist.metadata['Name']}=={dist.version}".lower() for dist in metadata.distributions())
    lock = ROOT / release_manifest.PADDLE_LOCK
    return {"python": platform.python_version(), "platform": f"{platform.system()} {platform.machine()}",
            "machine": run(["sysctl", "-n", "hw.model"]), "cv2": cv2.__version__, "numpy": np.__version__,
            "pip_freeze_sha256": hashlib.sha256("\n".join(freeze).encode("utf-8")).hexdigest(),
            "paddle_lock_sha256": sha256_file(lock) if lock.is_file() else None}


def collect_fingerprints() -> dict[str, Any]:
    return {"code": code_fingerprint(), "model": model_fingerprint(), "environment": environment_fingerprint()}


# ===========================================================================
# 方法（每個方法用自己的讀字引擎；跑完把 RTU_OCR_ENGINE 還原）
# ===========================================================================

@contextmanager
def _engine(name: str) -> Iterator[None]:
    before = os.environ.get(improved.OCR_ENGINE_ENV)
    os.environ[improved.OCR_ENGINE_ENV] = name
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(improved.OCR_ENGINE_ENV, None)
        else:
            os.environ[improved.OCR_ENGINE_ENV] = before


MANUAL_FRAME_NOTE = "未使用人工框："


def manual_frame_problem(row: dict[str, Any], width: int, height: int) -> str | None:
    """
    人工框選能不能用這一張標註的螢幕四角：能用回 None，不能用回原因。
    跟 evaluation.run_improved_manual_screen 同一套判斷（沒有四角、或 API 會擋下的四角，就照常自動找螢幕）。
    """
    truth = row.get("ground_truth") or {}
    region = truth.get("screen_region")
    if not region:
        if truth.get("screen_region_status") == NOT_FULLY_VISIBLE:
            return "螢幕沒有完整拍進照片，沒有完整四角，無法框選"
        return "標註沒有螢幕四角（非設備畫面沒有螢幕），無法框選"
    try:
        screen.check_manual_region(region, width, height)
    except screen.ManualRegionError as error:
        return f"標註的四角不能當人工框（{error.message}）"
    return None


def method_runners() -> dict[str, Callable[[np.ndarray, dict[str, Any]], MethodOutput]]:
    """五個方法；人工框選用標註的螢幕四角（evaluation.run_improved_manual_screen，用到答案，只能當參考）。"""
    def with_engine(engine: str, call: Callable) -> Callable:
        def runner(pixels: np.ndarray, row: dict[str, Any]) -> MethodOutput:
            with _engine(engine):
                return call(pixels, row)
        return runner

    def manual(engine: str) -> Callable:
        """人工框選：用不到人工框的照片，在結果的 warnings 註明「未使用人工框」，不當成人工框選成功。"""
        call = with_engine(engine, evaluation.run_improved_manual_screen)

        def runner(pixels: np.ndarray, row: dict[str, Any]) -> MethodOutput:
            result = call(pixels, row)
            problem = manual_frame_problem(row, pixels.shape[1], pixels.shape[0])
            if problem:
                result = dataclasses.replace(result, warnings=[*result.warnings, f"{MANUAL_FRAME_NOTE}{problem}，照常自動找螢幕"])
            return result
        return runner

    return {
        "baseline_tesseract": with_engine("tesseract", lambda pixels, row: evaluation.run_baseline_method(pixels)),
        "improved_tesseract": with_engine("tesseract", lambda pixels, row: evaluation.run_improved_method(pixels)),
        "improved_paddle": with_engine("paddle", lambda pixels, row: evaluation.run_improved_method(pixels)),
        "improved_tesseract_manual": manual("tesseract"),
        "improved_paddle_manual": manual("paddle"),
    }


def warm_up_image() -> tuple[np.ndarray, dict[str, Any]]:
    """固定的合成暖機圖（不是正式照片）：generate_m2 的畫法、這批沒有用的內容。回傳 (BGR 圖, 假的標註列)。"""
    import cv2
    from data_factory.generators.generate_m2 import BACKGROUNDS, Canvas, _draw_panel

    canvas = Canvas(color=BACKGROUNDS[0])
    values = {"asset_id": "RTU-00", "alarm_code": "E00", "status": "FAULT",
              "readings": [{"name": "SAT", "value": 10.0, "unit": "C"}, {"name": "RAT", "value": 20.0, "unit": "C"},
                           {"name": "OAD", "value": 50, "unit": "%"}]}
    annotation = _draw_panel(canvas, values, "A", 0)
    rgb = np.frombuffer(bytes(canvas.pixels), np.uint8).reshape(canvas.height, canvas.width, 3)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), {"image_id": "(warm-up)", "ground_truth": annotation}


def default_warm_up(runners: dict[str, Callable]) -> dict[str, Any]:
    """先暖 Paddle 兩個讀字器，再用暖機圖把每個方法各跑一次，記下實際版本（暖機結果不算成績）。"""
    from app.modules.evidence_ocr import paddle_engine

    with _engine("paddle"):
        paddle = paddle_engine.warm_up()
    pixels, row = warm_up_image()
    versions = {}
    for method in ORDER:
        started = time.perf_counter()
        versions[method] = runners[method](pixels, row).model_version
        paddle.setdefault("method_ms", {})[method] = round((time.perf_counter() - started) * 1000, 1)
    return {"method_versions": versions, "paddle": paddle,
            "image_sha256": hashlib.sha256(pixels.tobytes()).hexdigest()}


# ===========================================================================
# ① 固定方法 ② 封存
# ===========================================================================

def _data_present(dataset_dir: Path) -> dict[str, Any] | None:
    """
    固定方法時資料夾裡已經有的照片（組長 10/17 同意保留提前拍好的這批、如實揭露）：只算 SHA-256，不解碼、不辨識。
    封存時拿來比對固定之後有沒有換過照片。還沒有照片就回 None。
    """
    if not (dataset_dir / "labels.jsonl").is_file():
        return None
    rows = load_rows(dataset_dir)
    found = data_fingerprint(rows, dataset_dir)
    photos = [row for row in rows if row["kind"] != "clean_generated" and row["file_path"] in found["files"]]
    if not photos:
        return None
    return {"note": "照片早於方法固定（拍攝時間早於這份紀錄的 locked_at）；固定時只算 SHA-256，沒有解碼或辨識",
            "photo_count": len(photos), "files": found["files"], "labels_sha256": found["labels_sha256"]}


def freeze_method(locked_by: str, *, dataset_dir: Path = DATASET_DIR, collect: Callable = collect_fingerprints,
                  warm_up: Callable = default_warm_up, runners: dict | None = None) -> dict[str, Any]:
    """拍照前固定方法（不讀任何正式照片）。寫 METHOD_LOCK.json，寫過就不能再寫。"""
    path = dataset_dir / METHOD_LOCK_NAME
    if path.exists():
        raise RunRefused(f"方法已經固定（{path}），不能重新固定；要換方法須組長另外決定新批次")
    fingerprints = collect()
    if fingerprints["code"].get("dirty"):
        raise RunRefused(f"程式還沒提交，不能固定方法：{fingerprints['code']['dirty']}")
    warmed = warm_up(runners or method_runners())
    if (warmed.get("paddle") or {}).get("status") != "ok":
        raise RunRefused(f"Paddle 暖機沒有成功，不能固定方法：{warmed.get('paddle')}")
    lock = {"dataset_id": DATASET_ID, "locked_by": locked_by, "locked_at": _now(), "fingerprints": fingerprints,
            "method_versions": warmed["method_versions"], "warm_up": warmed,
            "thresholds": {"switch": SWITCH_RULES, "contract": CONTRACT_TARGETS},
            "data_present_at_freeze": _data_present(dataset_dir)}
    write_once(path, lock)
    return json.loads(path.read_text(encoding="utf-8"))


def seal_problems(rows: list[dict[str, Any]], dataset_dir: Path) -> list[str]:
    """封存前檢查：張數與組成、照片都在、標註都核對過、可讀照片有螢幕四角、警報碼張數、沒有重複的照片。"""
    problems = []
    counts = {kind: sum(row["kind"] == kind for row in rows) for kind in PLAN}
    if counts != PLAN or len(rows) != sum(PLAN.values()):
        problems.append(f"張數跟方案不一樣：{counts}（要 {PLAN}）")
    readable = [row for row in rows if row["quality_status"] == "readable"]
    alarms = sum(alarm_of(row["ground_truth"].get("alarm_code")) is not None for row in readable)
    if alarms < MIN_ALARM_IMAGES:
        problems.append(f"可讀照片裡有警報碼的只有 {alarms} 張（至少 {MIN_ALARM_IMAGES} 張）")
    hashes: dict[str, str] = {}
    for row in rows:
        name = row["image_id"]
        if row.get("split") != DATASET_ID:
            problems.append(f"{name}：split 不是 {DATASET_ID}")
        path = dataset_dir / row["file_path"]
        if row.get("file_status") != "ready" or not path.is_file():
            problems.append(f"{name}：照片還沒拍或還沒放進來（{row['file_path']}）")
            continue
        if (row.get("manual_review") or {}).get("status") != "approved":
            problems.append(f"{name}：標註還沒核對確認")
        elif review_is_stale(row, dataset_dir):
            problems.append(f"{name}：核對確認後照片或標註又改過，要用新轉出的核對表重新核對")
        truth = row["ground_truth"]
        if row["quality_status"] == "readable" and (not truth.get("screen_region") or truth.get("bbox_pending_human_label")):
            problems.append(f"{name}：可讀照片還沒標螢幕四角")
        if truth.get("screen_region_status") == NOT_FULLY_VISIBLE and not allows_missing_corners(row):
            problems.append(f"{name}：只有截斷的負例可以標「沒有完整四角」")
        elif (row["kind"] == "negative" and row.get("negative_kind") != "unrelated" and not truth.get("screen_region")
              and truth.get("screen_region_status") != NOT_FULLY_VISIBLE):
            problems.append(f"{name}：拍到螢幕的負例還沒標螢幕四角（截斷、沒有完整四角的要在標註頁勾「沒有完整四角」）")
        digest = sha256_file(path)
        if digest in hashes:
            problems.append(f"{name}：跟 {hashes[digest]} 是同一張圖")
        hashes[digest] = name
    return problems


def data_fingerprint(rows: list[dict[str, Any]], dataset_dir: Path) -> dict[str, Any]:
    files = {row["file_path"]: sha256_file(dataset_dir / row["file_path"]) for row in rows
             if (dataset_dir / row["file_path"]).is_file()}
    labels_sha = sha256_file(dataset_dir / "labels.jsonl")
    lines = [f"labels.jsonl\t{labels_sha}"] + [f"{name}\t{digest}" for name, digest in sorted(files.items())]
    return {"labels_sha256": labels_sha, "files": files,
            "digest": hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()}


def seal(sealed_by: str, *, dataset_dir: Path = DATASET_DIR) -> dict[str, Any]:
    """照片、標註齊全且核對過後封存：記每個檔案的 SHA-256。要先固定方法；封存過就不能再封存。"""
    lock_path, path = dataset_dir / METHOD_LOCK_NAME, dataset_dir / SEAL_NAME
    if not lock_path.is_file():
        raise RunRefused("要先固定方法（freeze-method），才能封存照片")
    if path.exists():
        raise RunRefused(f"這批資料已經封存（{path}），不能重新封存")
    rows = load_rows(dataset_dir)
    problems = seal_problems(rows, dataset_dir)
    if problems:
        raise RunRefused("還不能封存：\n" + "\n".join(f"- {problem}" for problem in problems))
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    current = data_fingerprint(rows, dataset_dir)["files"]
    before = (lock.get("data_present_at_freeze") or {}).get("files") or {}
    record = {"dataset_id": DATASET_ID, "sealed_by": sealed_by, "sealed_at": _now(),
              "method_lock_sha256": sha256_file(lock_path),
              # 固定方法時已經在的照片，固定之後換過或不見的：照實列出
              "photos_changed_since_freeze": sorted(name for name, digest in before.items() if current.get(name) != digest),
              "counts": {kind: sum(row["kind"] == kind for row in rows) for kind in PLAN},
              # 版本功能之前確認、沒有記版本的（沒改過就保留確認）：照實列出
              "approved_without_version": sorted(row["image_id"] for row in rows
                                                 if not (row.get("manual_review") or {}).get("fingerprint")),
              **data_fingerprint(rows, dataset_dir)}
    write_once(path, record)
    return record


# ===========================================================================
# ③ 正式驗收（只跑一次、可以接續）
# ===========================================================================

def _sealed(dataset_dir: Path) -> dict[str, Any]:
    path = dataset_dir / SEAL_NAME
    if not path.is_file():
        raise RunRefused("這批照片還沒封存（seal），不能開始正式驗收")
    return json.loads(path.read_text(encoding="utf-8"))


def batch_dir(dataset_dir: Path = DATASET_DIR, out_dir: Path = OUTPUT_DIR) -> Path:
    """這批資料的紀錄資料夾：用封存時的資料指紋命名（同一批資料只有一個資料夾，換名稱也是同一個）。"""
    return out_dir / f"{DATASET_ID}-{_sealed(dataset_dir)['digest'][:16]}"


def journal_path(dataset_dir: Path = DATASET_DIR, out_dir: Path = OUTPUT_DIR) -> Path:
    return batch_dir(dataset_dir, out_dir) / "journal.jsonl"


def _states(lines: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    states: dict[tuple[str, str], str] = {}
    for line in lines:
        if line["kind"] in ("started", "completed", "failed", "interrupted"):
            key = (line["method"], line["image_id"])
            if line["kind"] == "started":
                states.setdefault(key, "started")
            else:
                states[key] = line["kind"]
    return states


def _sealed_data_problems(sealed: dict[str, Any], rows: list[dict[str, Any]], dataset_dir: Path) -> list[str]:
    """照片、標註、方法固定紀錄跟封存時記的一不一樣（正式驗收開始前、產生報告前都核對）。"""
    problems = []
    lock_path = dataset_dir / METHOD_LOCK_NAME
    if not lock_path.is_file() or sealed["method_lock_sha256"] != sha256_file(lock_path):
        problems.append("資料：方法固定紀錄跟封存時記的不一樣")
    current = data_fingerprint(rows, dataset_dir)
    if current["digest"] != sealed["digest"]:
        changed = [name for name, digest in current["files"].items() if sealed["files"].get(name) != digest]
        missing = [name for name in sealed["files"] if name not in current["files"]]
        problems.append(f"資料：照片或標註跟封存時不一樣（改過：{changed or '無'}；不見：{missing or '無'}；"
                        f"標註 {'一樣' if current['labels_sha256'] == sealed['labels_sha256'] else '不一樣'}）")
    return problems


def _preflight(dataset_dir: Path, collect: Callable) -> tuple[list[str], dict[str, Any], dict[str, Any], list]:
    """核對資料、封存、方法固定紀錄、程式、模型、環境。回傳 (問題, 方法固定紀錄, 現在的指紋, 照片標註)。"""
    sealed = _sealed(dataset_dir)
    lock_path = dataset_dir / METHOD_LOCK_NAME
    if not lock_path.is_file():
        raise RunRefused("方法還沒固定（freeze-method），不能開始正式驗收")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    rows = load_rows(dataset_dir)
    problems = _sealed_data_problems(sealed, rows, dataset_dir)
    fingerprints = collect()
    for part in ("code", "model", "environment"):
        saved, now = dict(lock["fingerprints"].get(part) or {}), dict(fingerprints.get(part) or {})
        if part == "code":   # commit 只追溯、不比（見 code_fingerprint）
            saved.pop("git_commit", None)
            now.pop("git_commit", None)
        problems += [f"{part}：{text}" for text in _differences(saved, now, part)]
    if fingerprints["code"].get("dirty"):
        problems.append(f"code：有還沒提交的修改 {fingerprints['code']['dirty']}")
    return problems, lock, fingerprints, rows


def run(batch: str, *, dataset_dir: Path = DATASET_DIR, out_dir: Path = OUTPUT_DIR, runners: dict | None = None,
        collect: Callable = collect_fingerprints, warm_up: Callable = default_warm_up,
        clock: Callable[[], float] = time.perf_counter) -> dict[str, Any]:
    """正式驗收；中斷了用同一個批次名稱再執行就接著做。回傳這次執行的摘要。"""
    runners = runners or method_runners()
    problems, lock, fingerprints, rows = _preflight(dataset_dir, collect)
    folder = batch_dir(dataset_dir, out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "journal.jsonl").open("a+", encoding="utf-8") as journal:
        try:
            fcntl.flock(journal, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunRefused("另一個程序正在跑這批正式驗收，不能同時執行") from None
        journal.seek(0)
        previous = [json.loads(line) for line in journal.read().splitlines() if line.strip()]
        header = next((line for line in previous if line["kind"] == "batch"), None)
        if header and header["name"] != batch:
            raise RunRefused(f"這批資料已經有正式批次「{header['name']}」，不能換名稱重跑；中斷了請用同一個名稱接續")
        if header is None:
            _append(journal, {"kind": "batch", "name": batch, "dataset_id": DATASET_ID,
                              "data_digest": _sealed(dataset_dir)["digest"], "order": list(ORDER),
                              "method_lock_sha256": sha256_file(dataset_dir / METHOD_LOCK_NAME)})
        states = _states(previous)
        items = [(method, row) for method in ORDER for row in rows]
        if all(states.get((method, row["image_id"])) in ("completed", "failed", "interrupted") for method, row in items):
            return {"batch": batch, "finished": True, "already_done": len(items), "completed": 0, "failed": 0,
                    "interrupted": sum(state == "interrupted" for state in states.values())}
        warmed = None
        if not problems:
            warmed = warm_up(runners)
            if (warmed.get("paddle") or {}).get("status") != "ok":
                problems.append(f"model：Paddle 暖機沒有成功 {warmed.get('paddle')}")
            for method in ORDER:
                if warmed["method_versions"].get(method) != lock["method_versions"].get(method):
                    problems.append(f"model：{method} 的實際版本 {warmed['method_versions'].get(method)!r} "
                                    f"跟固定時 {lock['method_versions'].get(method)!r} 不一樣")
        _append(journal, {"kind": "preflight", "ok": not problems, "problems": problems, "fingerprints": fingerprints,
                          "warm_up": warmed})
        if problems:
            started = any(state == "started" or state in ("completed", "failed") for state in states.values())
            note = "已經有照片開始，不能混用不同版本，請照固定時的環境修好再接續" if started else "還沒有照片開始，修好後可以再執行"
            raise RunRefused("正式驗收前的核對沒過（" + note + "）：\n" + "\n".join(f"- {p}" for p in problems))

        summary = {"batch": batch, "finished": False, "already_done": 0, "completed": 0, "failed": 0, "interrupted": 0}
        for method, row in items:
            key = (method, row["image_id"])
            state = states.get(key)
            if state in ("completed", "failed", "interrupted"):
                summary["already_done"] += 1
                summary["interrupted"] += state == "interrupted"
                continue
            if state == "started":   # 上次開始了沒做完：記中斷，不重跑
                _append(journal, {"kind": "interrupted", "method": method, "image_id": row["image_id"]})
                summary["interrupted"] += 1
                continue
            _append(journal, {"kind": "started", "method": method, "image_id": row["image_id"]})
            started = clock()
            try:
                result = runners[method](load_image(dataset_dir, row), row)
            except Exception as error:   # 這一張出錯：記下來，接著做下一張（KeyboardInterrupt 不接，留給中斷處理）
                _append(journal, {"kind": "failed", "method": method, "image_id": row["image_id"],
                                  "error": f"{type(error).__name__}: {error}",
                                  "wall_ms": round((clock() - started) * 1000, 1)})
                summary["failed"] += 1
                continue
            wall_ms = round((clock() - started) * 1000, 1)
            relative = Path("results") / method / f"{row['image_id']}.json"
            write_once(folder / relative, {"method": method, "image_id": row["image_id"],
                                           "model_version": result.model_version, "status": result.status,
                                           "processing_ms": result.processing_ms, "wall_ms": wall_ms,
                                           "warnings": result.warnings, "data": result.data})
            _append(journal, {"kind": "completed", "method": method, "image_id": row["image_id"],
                              "result_file": relative.as_posix(), "result_sha256": sha256_file(folder / relative),
                              "model_version": result.model_version, "wall_ms": wall_ms,
                              "processing_ms": result.processing_ms})
            summary["completed"] += 1
        _append(journal, {"kind": "finished"})
        summary["finished"] = True
        return summary


# ===========================================================================
# ④ 評分、切換判斷、報告
# ===========================================================================

def _ratio(successes: int, total: int) -> dict[str, Any]:
    return {"successes": successes, "total": total, "exact": f"{successes}/{total}",
            "rate": round(successes / total, 4) if total else None}


def score(rows: list[dict[str, Any]], outcomes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """
    一個方法的指標（定義跟 evaluation.compute_metrics、契約第 9 節一樣），另外處理失敗與中斷：
    outcomes：{image_id: {"state": completed／failed／interrupted／not_started, "output": MethodOutput 或 None, "wall_ms": …}}
    沒有有效輸出（失敗、中斷、沒做）的照片照樣在分母，按沒答對算；它們沒有判斷品質，所以不算拒收、負例也不算擋下。
    """
    def valid(row: dict[str, Any]) -> MethodOutput | None:
        item = outcomes.get(row["image_id"]) or {}
        return item.get("output") if item.get("state") == "completed" else None

    readable = [row for row in rows if row["quality_status"] == "readable"]
    unreadable = [row for row in rows if row["quality_status"] != "readable"]
    with_alarm = [row for row in readable if alarm_of(row["ground_truth"].get("alarm_code"))]

    def alarm_wrong(row: dict[str, Any]) -> bool:
        out = valid(row)
        code = alarm_of(out.data.get("alarm_code")) if out else None
        return code is not None and code != alarm_of(row["ground_truth"].get("alarm_code"))

    alarm_correct = sum(1 for row in with_alarm if valid(row) is not None
                        and alarm_of(valid(row).data.get("alarm_code")) == alarm_of(row["ground_truth"]["alarm_code"]))
    whole_errors = whole_chars = 0
    readings: dict[str, int] = {"correct": 0, "wrong": 0, "missed": 0}
    for row in readable:
        out = valid(row)
        reference = normalize(row["ground_truth"]["normalized_text"])
        whole_errors += edit_distance(reference, normalize(out.data.get("recognized_text") if out else ""))
        whole_chars += len(reference)
        for result in reading_outcomes(row["ground_truth"]["readings"], (out.data.get("readings") or []) if out else []):
            readings[result] += 1
    rejected = [row for row in rows if valid(row) is not None and valid(row).data.get("quality_status") != "readable"]
    caught = sum(1 for row in unreadable if row in rejected)
    unflagged = [row["image_id"] for row in rows if alarm_wrong(row) and valid(row).status == "success"]
    state_of = {row["image_id"]: (outcomes.get(row["image_id"]) or {}).get("state", "not_started") for row in rows}
    times = {row["image_id"]: (outcomes.get(row["image_id"]) or {}).get("wall_ms") for row in rows}
    measured = [value for value in times.values() if value is not None]
    missing = [name for name, value in times.items() if value is None]
    return {
        "images": len(rows), "readable_images": len(readable), "unreadable_images": len(unreadable),
        "alarm_accuracy": _ratio(alarm_correct, len(with_alarm)),
        "cer_whole": {"errors": whole_errors, "chars": whole_chars, "exact": f"{whole_errors}/{whole_chars}",
                      "rate": round(whole_errors / whole_chars, 4) if whole_chars else None},
        "reading_accuracy": _ratio(readings["correct"], sum(readings.values())),
        "reading_outcomes": readings,
        "unreadable_recall": _ratio(caught, len(unreadable)),
        "unreadable_precision": _ratio(sum(1 for row in rejected if row["quality_status"] != "readable"), len(rejected)),
        "high_confidence_error_rate": {**_ratio(len(unflagged), len(rows)), "image_ids": unflagged},
        "readable_false_reject_rate": _ratio(sum(1 for row in readable if row in rejected), len(readable)),
        "alarm_wrong_outputs": sum(alarm_wrong(row) for row in rows),
        "valid_outputs": sum(state == "completed" for state in state_of.values()),
        "failures": {state: sorted(name for name, value in state_of.items() if value == state)
                     for state in ("failed", "interrupted", "not_started")},
        "paddle_fallbacks": sorted(row["image_id"] for row in rows
                                   if valid(row) is not None and "+fallback" in (valid(row).model_version or "")),
        "latency_ms": {"p95": percentile_nearest_rank(measured, 95), "max": max(measured) if measured else None,
                       "median": sorted(measured)[len(measured) // 2] if measured else None,
                       "complete": not missing, "missing": missing,
                       "definition": "工具量的整個方法呼叫（含重讀、Paddle 失敗後退回 Tesseract），暖機後；nearest-rank"},
    }


def _fraction(item: dict[str, Any], top: str = "successes", bottom: str = "total") -> Fraction | None:
    return Fraction(item[top], item[bottom]) if item.get(bottom) else None


def _at_most(value: Fraction | None, limit: str) -> bool | None:
    return None if value is None else value <= Fraction(limit)


def _at_least(value: Fraction | None, limit: str) -> bool | None:
    return None if value is None else value >= Fraction(limit)


def _p95_ok(metrics: dict[str, Any], limit: float) -> bool | None:
    latency = metrics["latency_ms"]
    if not latency.get("complete") or latency.get("p95") is None:
        return None
    return latency["p95"] <= limit


def decide(tesseract: dict[str, Any], paddle: dict[str, Any]) -> dict[str, Any]:
    """定案方案第 4 節：五條全部成立才改 Paddle 預設；任何一條不成立或無法判定（None）就維持 Tesseract。"""
    def not_worse() -> bool | None:
        pairs = [(_fraction(paddle["alarm_accuracy"]), _fraction(tesseract["alarm_accuracy"]), "higher"),
                 (_fraction(paddle["cer_whole"], "errors", "chars"), _fraction(tesseract["cer_whole"], "errors", "chars"), "lower"),
                 (_fraction(paddle["reading_accuracy"]), _fraction(tesseract["reading_accuracy"]), "higher")]
        if any(ours is None or theirs is None for ours, theirs, _ in pairs):
            return None
        return all(ours >= theirs if better == "higher" else ours <= theirs for ours, theirs, better in pairs)

    conditions = {
        "high_confidence_error_rate": {"rule": "高信心錯誤率 ≤ 5%", "met": _at_most(
            _fraction(paddle["high_confidence_error_rate"]), SWITCH_RULES["high_confidence_error_rate_max"])},
        "unreadable_recall": {"rule": "不可讀照片召回率 ≥ 90%", "met": _at_least(
            _fraction(paddle["unreadable_recall"]), SWITCH_RULES["unreadable_recall_min"])},
        "unreadable_precision": {"rule": "不可讀／拒收精確率 ≥ 80%", "met": _at_least(
            _fraction(paddle["unreadable_precision"]), SWITCH_RULES["unreadable_precision_min"])},
        "latency_p95": {"rule": "正式 Mac 暖機後單張 p95 ≤ 5 秒", "met": _p95_ok(paddle, SWITCH_RULES["latency_p95_ms_max"])},
        "not_worse_than_tesseract": {"rule": "警報碼正確率、完整文字 CER、數值＋單位正確率都不比同批 Tesseract 改良版差",
                                     "met": not_worse()},
    }
    switch = all(item["met"] is True for item in conditions.values())
    reasons = [item["rule"] + ("：無法判定" if item["met"] is None else "：不成立")
               for item in conditions.values() if item["met"] is not True]
    return {"switch_to_paddle": switch, "conditions": conditions,
            "result": "預設改 Paddle（Tesseract 留作故障備援）" if switch else "維持 Tesseract 預設、Paddle 選用",
            "reasons": reasons}


def contract_marks(metrics: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """契約第 9 節七項門檻，照實列達標（True）／未達標（False）／無法判定（None）。跟切換判斷分開。"""
    return {
        "alarm_accuracy": {"target": "≥ 90%", "met": _at_least(_fraction(metrics["alarm_accuracy"]), CONTRACT_TARGETS["alarm_accuracy_min"])},
        "cer_whole": {"target": "≤ 12%", "met": _at_most(_fraction(metrics["cer_whole"], "errors", "chars"), CONTRACT_TARGETS["cer_whole_max"])},
        "reading_accuracy": {"target": "≥ 85%", "met": _at_least(_fraction(metrics["reading_accuracy"]), CONTRACT_TARGETS["reading_accuracy_min"])},
        "unreadable_recall": {"target": "≥ 90%", "met": _at_least(_fraction(metrics["unreadable_recall"]), CONTRACT_TARGETS["unreadable_recall_min"])},
        "unreadable_precision": {"target": "≥ 80%", "met": _at_least(_fraction(metrics["unreadable_precision"]), CONTRACT_TARGETS["unreadable_precision_min"])},
        "high_confidence_error_rate": {"target": "≤ 5%", "met": _at_most(_fraction(metrics["high_confidence_error_rate"]), CONTRACT_TARGETS["high_confidence_error_rate_max"])},
        "latency_p95": {"target": "≤ 5 秒", "met": _p95_ok(metrics, CONTRACT_TARGETS["latency_p95_ms_max"])},
    }


def outcomes_from_journal(folder: Path, rows: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    """從執行紀錄和結果檔組出每個方法每張照片的結果（結果檔雜湊跟紀錄不一樣就停）。"""
    lines = [json.loads(line) for line in (folder / "journal.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    states = _states(lines)
    ends = {(line["method"], line["image_id"]): line for line in lines if line["kind"] in ("completed", "failed")}
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for method in ORDER:
        result[method] = {}
        for row in rows:
            key = (method, row["image_id"])
            state = states.get(key, "not_started")
            if state == "started":
                state = "interrupted"   # 開始了沒有結束：照中斷算（還沒寫進紀錄也一樣）
            item: dict[str, Any] = {"state": state, "output": None, "wall_ms": None}
            end = ends.get(key)
            if state == "completed":
                path = folder / end["result_file"]
                if sha256_file(path) != end["result_sha256"]:
                    raise RunRefused(f"{path} 跟執行紀錄記的雜湊不一樣（結果檔被改過）")
                saved = json.loads(path.read_text(encoding="utf-8"))
                item.update(output=MethodOutput(saved["data"], saved["status"], saved["processing_ms"],
                                                saved["model_version"], saved["warnings"]), wall_ms=end["wall_ms"])
            elif state == "failed":
                item.update(wall_ms=end.get("wall_ms"), error=end.get("error"))
            result[method][row["image_id"]] = item
    return result


def manual_frame_unavailable(rows: list[dict[str, Any]], outcomes: dict[str, dict[str, dict[str, Any]]]) -> dict[str, str]:
    """人工框選欄裡沒用到人工框的照片：{image_id: 原因}。沒有四角的看標註；有四角但不能用的看結果裡的註明。"""
    found: dict[str, str] = {}
    for row in rows:
        if not row["ground_truth"].get("screen_region"):
            found[row["image_id"]] = manual_frame_problem(row, 0, 0) or ""
            continue
        for method in REFERENCE:
            output = (outcomes[method].get(row["image_id"]) or {}).get("output")
            note = next((warning for warning in (output.warnings if output else []) if warning.startswith(MANUAL_FRAME_NOTE)), None)
            if note:
                found[row["image_id"]] = note.removeprefix(MANUAL_FRAME_NOTE)
                break
    return found


def _report_problems(sealed: dict[str, Any], header: dict[str, Any], rows: list[dict[str, Any]],
                     dataset_dir: Path) -> list[str]:
    """產生報告前：資料要跟封存一樣，執行紀錄的批次要是這次封存的資料和方法固定紀錄。"""
    problems = _sealed_data_problems(sealed, rows, dataset_dir)
    expected = {"dataset_id": DATASET_ID, "data_digest": sealed["digest"], "method_lock_sha256": sealed["method_lock_sha256"]}
    for field, value in expected.items():
        if header.get(field) != value:
            problems.append(f"批次：執行紀錄的 {field} 跟這次封存的不一樣（紀錄 {header.get(field)!r}，封存 {value!r}）")
    return problems


def _replace_files(texts: dict[Path, str]) -> None:
    """全部先寫到暫存檔、落盤，再一次換上：寫到一半出錯，原本的檔案還在。"""
    temporary = {}
    for path, text in texts.items():
        temp = path.with_name(path.name + ".tmp")
        with temp.open("w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        temporary[path] = temp
    for path, temp in temporary.items():
        os.replace(temp, path)


def _cell(item: dict[str, Any]) -> str:
    if "errors" in item:
        return f"{item['rate']:.2%}（{item['errors']}/{item['chars']} 字）" if item.get("rate") is not None else "無法判定"
    return f"{item['rate']:.2%}（{item['successes']}/{item['total']}）" if item.get("rate") is not None else "無法判定（分母 0）"


def markdown(report_data: dict[str, Any]) -> str:
    lines = [f"# M2 第二次獨立驗收報告（{DATASET_ID}，批次 {report_data['batch']}）", "",
             "- 方案：app/modules/evidence_ocr/ACCEPTANCE_V002.md；原 2026-10-13 holdout 正式結果另外保留。",
             f"- 判斷：**{report_data['decision']['result']}**", ""]
    names = [("alarm_accuracy", "警報碼正確率"), ("cer_whole", "完整文字 CER"), ("reading_accuracy", "數值＋單位正確率"),
             ("unreadable_recall", "不可讀照片召回率"), ("unreadable_precision", "不可讀／拒收精確率"),
             ("high_confidence_error_rate", "高信心錯誤率"), ("readable_false_reject_rate", "可讀照片誤拒比例")]
    for title, group in (("三種方法（全自動）", "scored"), ("人工框選（參考，用了標註的螢幕四角，不用來判斷切換）", "reference")):
        methods = list(report_data[group])
        lines += [f"## {title}", "", "| 指標 | " + " | ".join(METHOD_LABELS[m] for m in methods) + " |",
                  "|---|" + "---|" * len(methods)]
        for key, label in names:
            lines.append(f"| {label} | " + " | ".join(_cell(report_data[group][m][key]) for m in methods) + " |")
        lines.append("| 暖機後 p95（毫秒） | " + " | ".join(
            (f"{report_data[group][m]['latency_ms']['p95']}" if report_data[group][m]["latency_ms"]["complete"]
             else "無法完整判定") for m in methods) + " |")
        lines.append("| 失敗／中斷／沒做 | " + " | ".join(
            "／".join(str(len(report_data[group][m]["failures"][s])) for s in ("failed", "interrupted", "not_started"))
            for m in methods) + " |")
        lines.append("")
        if group == "reference":
            unavailable = report_data["manual_frame_unavailable"]
            lines.append(f"- 未使用人工框（無法框選，照常自動找螢幕；不算人工框選成功）：{len(unavailable)} 張"
                         + ("".join(f"\n  - {name}：{reason}" for name, reason in sorted(unavailable.items())) or ""))
            lines.append("")
    lines += ["## 切換條件（五條全部成立才改 Paddle）", ""]
    lines += [f"- {item['rule']}：{ {True: '成立', False: '不成立', None: '無法判定'}[item['met']] }"
              for item in report_data["decision"]["conditions"].values()]
    lines += ["", "## 契約第 9 節門檻（照實列，跟切換分開）", ""]
    for method in SCORED[1:]:
        marks = report_data["contract"][method]
        lines.append(f"- {METHOD_LABELS[method]}：" + "、".join(
            f"{key} {item['target']} {({True: '達標', False: '未達標', None: '無法判定'})[item['met']]}" for key, item in marks.items()))
    lines += ["", f"- Paddle 退回 Tesseract：{report_data['scored']['improved_paddle']['paddle_fallbacks'] or '沒有'}", ""]
    return "\n".join(lines)


def report(batch: str, *, dataset_dir: Path = DATASET_DIR, out_dir: Path = OUTPUT_DIR) -> dict[str, Any]:
    """
    算指標、判斷切換、寫 report.json 和 report.md（由執行紀錄重算，沒改任何東西就可以重新產生、內容一樣）。
    寫檔前先核對：照片、標註、方法固定紀錄跟封存一樣，執行紀錄是這次封存的批次；不符就停，原本的報告不動、不重跑辨識。
    """
    sealed = _sealed(dataset_dir)
    folder = batch_dir(dataset_dir, out_dir)
    journal_file = folder / "journal.jsonl"
    if not journal_file.is_file():
        raise RunRefused(f"找不到批次「{batch}」的執行紀錄（{folder} 沒有 journal.jsonl；照片或標註重新封存過也會這樣）")
    lines = [json.loads(line) for line in journal_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    header = next((line for line in lines if line["kind"] == "batch"), None)
    if header is None or header["name"] != batch:
        raise RunRefused(f"找不到批次「{batch}」的執行紀錄")
    rows = load_rows(dataset_dir)
    problems = _report_problems(sealed, header, rows, dataset_dir)
    if problems:
        raise RunRefused("產生報告前的核對沒過（跟封存時不一樣），不產生報告、原本的報告保留：\n"
                         + "\n".join(f"- {problem}" for problem in problems))
    outcomes = outcomes_from_journal(folder, rows)
    metrics = {method: score(rows, outcomes[method]) for method in ORDER}
    report_data = {"batch": batch, "dataset_id": DATASET_ID, "data_digest": header["data_digest"],
                   "labels_sha256": sealed["labels_sha256"], "method_lock_sha256": sealed["method_lock_sha256"],
                   "journal_sha256": sha256_file(journal_file),
                   "finished": any(line["kind"] == "finished" for line in lines),
                   "scored": {method: metrics[method] for method in SCORED},
                   "reference": {method: metrics[method] for method in REFERENCE},
                   "manual_frame_unavailable": manual_frame_unavailable(rows, outcomes),
                   "decision": decide(metrics["improved_tesseract"], metrics["improved_paddle"]),
                   "contract": {method: contract_marks(metrics[method]) for method in SCORED}}
    _replace_files({folder / "report.json": _json_text(report_data), folder / "report.md": markdown(report_data)})
    return report_data


# ===========================================================================
# 指令
# ===========================================================================

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M2 第二次獨立驗收（acceptance-v002）")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("freeze-method", help="拍照前固定方法（不讀照片）").add_argument("--by", required=True)
    sub.add_parser("seal", help="照片、標註齊全後封存").add_argument("--by", required=True)
    for name in ("run", "report"):
        sub.add_parser(name).add_argument("--batch", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze-method":
            lock = freeze_method(args.by)
            print(json.dumps({"git_commit": lock["fingerprints"]["code"]["git_commit"], "locked_at": lock["locked_at"],
                              "method_versions": lock["method_versions"],
                              "photos_present_at_freeze": (lock["data_present_at_freeze"] or {}).get("photo_count", 0)},
                             ensure_ascii=False, indent=1))
        elif args.command == "seal":
            sealed = seal(args.by)
            print(f"已封存 {len(sealed['files'])} 個檔案，資料指紋 {sealed['digest']}")
            if sealed["approved_without_version"]:
                print(f"其中 {len(sealed['approved_without_version'])} 張的確認沒有版本紀錄（版本功能之前確認的），已記在 SEALED.json")
        elif args.command == "run":
            print(json.dumps(run(args.batch), ensure_ascii=False))
        else:
            print(markdown(report(args.batch)))
    except RunRefused as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
