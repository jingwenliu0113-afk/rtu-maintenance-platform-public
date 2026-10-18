"""
Release manifest（docs/06 第 10 節；docs/08 G4、G5；共用，組長）

每個可展示的版本寫一份 releases/<release_id>/manifest.yaml：這一版是哪個 commit、用了哪些資料和模型、
在哪台電腦上跑，之後才找得回來、重建得出來。

    python -m app.common.release_manifest draft-20261006                  # 草稿：draft- 開頭，可以重新產生
    python -m app.common.release_manifest v1.0-demo --created-by 組長      # 正式版本：寫好就不能覆蓋

- 能自動算的由程式算：Git、檔案的 SHA-256、資料集、模型、這台電腦和工具的版本
- 產生時沒裝或沒開的工具（Docker、Ollama…）寫「待補（…）」，在正式 Mac 開好後重新產生
- 要人判斷的寫「待填」：已知限制、P1／P2、rollback 對應的版本、測試報告位置、CI 的實際執行連結（受測版本）
- 正式版本記「預定 tag」：git.commit 是產生清單時的來源版本，tag 在清單合併到 main 之後建在合併的 commit 上
- 不放任何密鑰：不讀 .env 的值
- LLM 放行（docs/09）：exact tag、digest、量化、有沒有換模，和 M4、M5 送給模型的提示詞與 JSON Schema 雜湊
- 模組的模型、索引定好之後，在 _models()、_rag() 補上（要先跟組長說）
"""

import argparse
import ast
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import yaml

from app.common import llm

ROOT = Path(__file__).resolve().parents[2]
RELEASES_DIR = ROOT / "releases"
DATA_RELEASE = ROOT / "data_factory" / "releases" / "draft-v001"
M3_ARTIFACTS = ROOT / "app" / "modules" / "fault_analysis" / "artifacts"
M2_DIR = "app/modules/evidence_ocr"
M1_EXPERIMENTS = ROOT / "app" / "modules" / "intake" / "experiments"
PADDLE_LOCK = "requirements-paddle-server.txt"   # M2 Paddle 伺服器環境的完整版本清單（組長 10/16）
M4_RAG = "app/modules/knowledge/rag.py"
M5_AGENT = "app/modules/work_order/agent.py"
LLM_SELECTION = "docs/11_本機LLM比較與選型.md"   # 第 8.1 節：選型定案的唯一 active model 和 digest
TODO = "待填"
TAIPEI = ZoneInfo("Asia/Taipei")
_RELEASE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
HEADER = ("# Release manifest（docs/06 第 10 節），由 python -m app.common.release_manifest 產生；算出來的雜湊不要手改。\n"
          "# 「待填」由組長填（已知限制、P1／P2、rollback、測試報告位置、CI 執行連結）；"
          "「待補」是產生時這台電腦沒裝或沒開的工具，在正式 Mac 開好後重新產生。\n"
          "# 不放任何密鑰。\n")

Run = Callable[..., str | None]


def run_command(cmd: list[str], ok_codes: tuple[int, ...] = (0,), timeout: float = 15) -> str | None:
    """跑外部指令（只讀），回傳輸出；沒裝、逾時、失敗或沒有輸出都回 None。"""
    try:
        done = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode not in ok_codes:
        return None
    return (done.stdout.strip() or done.stderr.strip()) or None


def check_release_id(release_id: str) -> str:
    """release ID 會變成資料夾名稱：只能用小寫英文、數字和 . _ -，開頭是英文或數字，最多 64 個字。"""
    if not _RELEASE_ID.fullmatch(release_id or ""):
        raise ValueError("release ID 只能用小寫英文、數字和 . _ -，開頭要是英文或數字，最多 64 個字"
                         "（例：draft-20261006、v1.0-demo）")
    return release_id


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rel(path: Path, root: Path = ROOT) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def file_entry(path: Path) -> dict[str, str]:
    return {"path": _rel(path), "sha256": _sha256(path)}


def tree_sha256(paths: list[Path], root: Path) -> str:
    """一組檔案合起來的雜湊：每個檔案的「相對路徑＋SHA-256」排好順序再算一次；任何一個檔案改內容或改名都會變。"""
    lines = sorted(f"{_rel(path, root)}\t{_sha256(path)}" for path in paths)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _tracked(directory: Path, run: Run) -> list[Path]:
    """資料夾裡進 git 的檔案（乾淨 clone 就拿得到的）；下載的大檔看各模組自己的清冊。"""
    output = run(["git", "ls-files", "-z", "--", _rel(directory)])
    names = [name for name in (output or "").split("\0") if name]
    return [ROOT / name for name in names if (ROOT / name).is_file()]


def _constant(relpath: str, name: str) -> str | int | float | None:
    """讀程式檔裡的字串、整數或小數常數（例如版本號、版面模式、縮放比例），不用 import 那個模組。"""
    tree = ast.parse((ROOT / relpath).read_text(encoding="utf-8"))
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, (str, int, float))
                and not isinstance(node.value.value, bool)):
            return node.value.value
    return None


class _NotLiteral(Exception):
    pass


def _top_level(relpath: str) -> tuple[ast.Module, dict[str, ast.expr], dict[str, str]]:
    """程式檔最上層的名稱（名稱 → 運算式），和 `from 套件 import 模組` 進來的模組（名稱 → 檔案路徑）。"""
    tree = ast.parse((ROOT / relpath).read_text(encoding="utf-8"))
    values: dict[str, ast.expr] = {}
    modules: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            values.update((target.id, node.value) for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            values[node.target.id] = node.value
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                path = f"{node.module.replace('.', '/')}/{alias.name}.py"
                if (ROOT / path).is_file():
                    modules[alias.asname or alias.name] = path
    return tree, values, modules


def _evaluate(relpath: str, name: str, seen: frozenset[tuple[str, str]] = frozenset()) -> Any:
    _, values, modules = _top_level(relpath)
    if name not in values or (relpath, name) in seen:
        raise _NotLiteral
    seen = seen | {(relpath, name)}

    def value(node: ast.expr) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            items = [value(item) for item in node.elts]
            return items if isinstance(node, ast.List) else tuple(items)
        if isinstance(node, ast.Dict) and None not in node.keys:
            return {value(key): value(item) for key, item in zip(node.keys, node.values)}
        if isinstance(node, ast.Name):
            return _evaluate(relpath, node.id, seen)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules:
            return _evaluate(modules[node.value.id], node.attr, seen)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("list", "tuple")
                and len(node.args) == 1 and not node.keywords):
            return (list if node.func.id == "list" else tuple)(value(node.args[0]))
        raise _NotLiteral

    return value(values[name])


def _literal(relpath: str, name: str) -> Any:
    """
    讀程式檔裡用字面值寫的常數（字串、數字、list、dict……，例如 JSON Schema、提示詞規則），不用 import 那個模組：
    裡面用到同一個檔案的其他常數、import 進來的 `模組.常數`、list()／tuple() 也照讀。不是字面值、找不到就回 None。
    """
    try:
        return _evaluate(relpath, name)
    except _NotLiteral:
        return None


def _dataclass_fields(relpath: str, name: str) -> dict[str, Any] | None:
    """
    程式檔裡 `名稱 = 某個 dataclass(欄位=值, …)` 的全部欄位，沒寫的用類別裡的預設值（跟 dataclasses.asdict 一樣），
    不用 import 那個模組。不是這種寫法就回 None。
    """
    tree, values, _ = _top_level(relpath)
    call = values.get(name)
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.args:
        return None
    cls = next((node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == call.func.id), None)
    if cls is None:
        return None
    fields = [node for node in cls.body if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)]
    given = {keyword.arg: keyword.value for keyword in call.keywords}
    if None in given or set(given) - {field.target.id for field in fields}:
        return None
    try:
        return {field.target.id: ast.literal_eval(given.get(field.target.id, field.value)) for field in fields}
    except ValueError:   # 沒有預設值又沒給、或不是字面值
        return None


def _text_sha256(value: Any) -> str:
    """提示詞、schema 的雜湊：跟 M5 比較／驗收開始時封存方法設定的算法一樣（work_order/real_compare._text_sha256），可以直接對照。"""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _version_line(output: str | None) -> str | None:
    """工具印出的版本：有寫 version 的那一行，沒有就第一行；前面的 Warning: 拿掉（Ollama 沒開時會這樣印）。"""
    if not output:
        return None
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    line = next((line for line in lines if "version" in line.lower()), lines[0])
    return re.sub(r"^warning:\s*", "", line, flags=re.IGNORECASE)


def _git(run: Run) -> dict[str, Any]:
    return {
        "commit": run(["git", "rev-parse", "HEAD"]) or "待補（不是 git 專案）",
        "tag": run(["git", "describe", "--tags", "--exact-match", "HEAD"]),
        "uncommitted_changes": bool(run(["git", "status", "--porcelain"])),
    }


def _database(run: Run) -> dict[str, Any]:
    migrations = sorted((ROOT / "db" / "migrations").glob("*.sql"))
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    image = compose["services"]["db"]["image"]
    digest = run(["docker", "image", "inspect", image, "--format", "{{index .RepoDigests 0}}"])
    return {
        "migration_revision": migrations[-1].name,
        "migrations": [file_entry(path) for path in migrations],
        "seed": file_entry(ROOT / "db" / "seed.sql"),
        "image": image,
        "image_digest": digest or "待補（Docker 沒開，或還沒下載這個映像）",
    }


def _datasets(run: Run) -> dict[str, Any]:
    release = json.loads((DATA_RELEASE / "release_manifest.json").read_text(encoding="utf-8"))
    modules = {}
    for module in ("m1", "m2", "m3", "m4", "m5"):
        files = _tracked(DATA_RELEASE / module, run)
        modules[module] = {"path": _rel(DATA_RELEASE / module), "files": len(files),
                           "sha256": tree_sha256(files, ROOT) if files else "待補（找不到進 git 的檔案）"}
    sources = [ROOT / "data_factory" / "configs" / "dataset_plan.json",
               *sorted((ROOT / "data_factory" / "sources").glob("*.json")),
               DATA_RELEASE / "m3" / "source_request.json", DATA_RELEASE / "m4" / "document_manifest.csv"]
    return {
        "release": {"release_id": release.get("release_id"), "status": release.get("status"),
                    **file_entry(DATA_RELEASE / "release_manifest.json")},
        "modules": modules,
        "sources_and_licenses": [file_entry(path) for path in sources if path.is_file()],
        "downloaded_data": "M3 的 LBNL CSV、M4 的手冊 PDF 不進 git，各檔雜湊記在 m3/data_manifest.jsonl、m4/document_manifest.csv",
        "golden_case": file_entry(ROOT / "fixtures" / "golden_case_001" / "golden_case.json"),
    }


def _tesseract_engine(output: str | None) -> str | None:
    """
    M2 寫進 model_version 的引擎版本，例如 tesseract-5.5.3。M2 執行時用 pytesseract 讀（ocr_engine.tesseract_version()：
    tesseract --version 第一行的版本號），這裡照同樣的讀法，不 import M2。沒裝 Tesseract 回 None。
    """
    match = re.search(r"\d+(?:\.\d+)*", output.splitlines()[0]) if output else None
    return f"tesseract-{match.group(0)}" if match else None


def ocr_engine_choice(explicit: str | None = None) -> str:
    """
    M2 用哪個讀字引擎：沒指定就跟 M2 一樣看環境變數 RTU_OCR_ENGINE（improved.ocr_engine_choice）。
    組長 2026-10-17 定案預設 Paddle：只有明確寫 tesseract 才是 Tesseract。
    """
    value = explicit if explicit is not None else os.environ.get("RTU_OCR_ENGINE", "")
    return "tesseract" if value.strip().lower() == "tesseract" else "paddle"


def _package_version(name: str) -> str | None:
    """已安裝套件的版本（只讀安裝資訊，不 import 套件）；沒裝回 None。"""
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _m2_tesseract(run: Run, engine_suffix: str = "") -> dict[str, Any]:
    """
    M2 Tesseract 管線的版本（組長 2026-10-11 選方案 A）：照 M2 組 model_version 的同一批版本常數自己組，不 import M2
    （improved.build_model_version、baseline.build_model_version；tests/common/test_release_manifest.py 核對兩邊一樣）。
    記的是管線設定：照片沒有用到點陣重辨識時，API 回的 model_version 那一段會是 reread-none。
    沒裝 Tesseract 就不知道引擎版本，寫「待補」，不猜。engine_suffix：Paddle 出錯退回這條管線時，引擎那一段多 "+fallback"。
    """
    thresholds_path = ROOT / M2_DIR / "improved_thresholds.json"
    thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
    method = _constant(f"{M2_DIR}/router.py", "OCR_METHOD")
    engine = _tesseract_engine(run(["tesseract", "--version"]))
    engine = engine + engine_suffix if engine else None
    engine_entry = engine or "待補（沒裝 Tesseract，在正式 Mac 重新產生）"
    text, parser = _constant(f"{M2_DIR}/parsing.py", "TEXT_VERSION"), _constant(f"{M2_DIR}/parsing.py", "PARSER_VERSION")
    if method == "baseline":
        name = _constant(f"{M2_DIR}/baseline.py", "BASELINE_NAME")
        psm = _constant(f"{M2_DIR}/ocr_engine.py", "OCR_PAGE_SEGMENTATION_MODE")
        components = {"ocr_engine": engine_entry, "page_segmentation_mode": f"psm{psm}", "text": text, "parser": parser}
        recipe = [name, engine, text, parser]
    else:
        name = _constant(f"{M2_DIR}/improved.py", "IMPROVED_NAME")
        psm = _constant(f"{M2_DIR}/ocr_engine.py", "IMPROVED_PAGE_SEGMENTATION_MODE")
        components = {
            "screen": _constant(f"{M2_DIR}/screen.py", "SCREEN_VERSION"),
            "quality": _constant(f"{M2_DIR}/quality.py", "QUALITY_VERSION"),
            "preprocess": _constant(f"{M2_DIR}/preprocess.py", "PREPROCESS_VERSION"),
            "ocr_engine": engine_entry,
            "page_segmentation_mode": f"psm{psm}",
            "reread": _constant(f"{M2_DIR}/dot_matrix.py", "DOT_MATRIX_VERSION"),
            "text": text, "parser": parser,
            "gate": _constant(f"{M2_DIR}/improved.py", "GATE_VERSION"),
            "thresholds": {"version": thresholds.get("version"), "selected_on": thresholds.get("selected_on"),
                           "file": file_entry(thresholds_path)},
        }
        recipe = [name, components["screen"], components["quality"], components["preprocess"], engine,
                  components["page_segmentation_mode"], components["reread"], text, parser, components["gate"],
                  thresholds.get("version")]
    if method not in ("improved", "baseline"):
        version = f"待補（不認得 router.py 的 OCR_METHOD：{method!r}）"
    elif engine is None:
        version = "待補（沒裝 Tesseract，不知道引擎版本；在正式 Mac 重新產生）"
    elif psm is None or None in recipe:
        version = "待補（M2 的版本常數找不到，可能改名了；對照 improved.build_model_version 更新這裡）"
    else:
        version = "+".join(str(part) for part in recipe)
    return {"ocr_method": method, "model_version": version, "components": components}


def _paddle_model(name: str | None, folder: Path | None) -> dict[str, Any] | str:
    """Paddle 的一個模型資料夾：名稱、位置、所有檔案合起來的雜湊（模型檔第一次讀字時自動下載，不進 git）。"""
    if not name or folder is None or not folder.is_dir() or not any(path.is_file() for path in folder.rglob("*")):
        return f"待補（找不到模型資料夾 {folder}；在 Paddle 伺服器環境讀過一次字、模型下載後重新產生）"
    files = [path for path in folder.rglob("*") if path.is_file()]
    home = Path.home()
    shown = f"~/{folder.relative_to(home).as_posix()}" if folder.is_relative_to(home) else str(folder)   # 不寫死使用者名稱
    return {"name": name, "folder": shown, "files": len(files), "sha256": tree_sha256(files, folder)}


def _m2_paddle(run: Run) -> dict[str, Any]:
    """
    M2 選 PaddleOCR（預設，組長 2026-10-17 定案；RTU_OCR_ENGINE=tesseract 時不用）：照 M2 Paddle 模式組 model_version 的同一批常數自己組
    （improved.build_model_version＋paddle_engine.configured_version；測試核對兩邊一樣），另外記套件版本、
    找字／認字模型檔的雜湊、門檻檔、伺服器環境清單，以及 Paddle 出錯時退回的 Tesseract 管線（備援）。
    這個 Python 環境沒裝 Paddle（不是 Paddle 伺服器環境）就寫「待補」，不猜版本。
    """
    engine_file, improved_file = f"{M2_DIR}/paddle_engine.py", f"{M2_DIR}/improved.py"
    thresholds_path = ROOT / M2_DIR / "improved_thresholds_paddle.json"
    thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
    packages = {name: _package_version(name) for name in ("paddlepaddle", "paddleocr", "paddlex")}
    detection, recognition = _constant(engine_file, "DETECTION_MODEL"), _constant(engine_file, "RECOGNITION_MODEL")
    scale, field_fix = _constant(engine_file, "READ_SCALE"), _constant(engine_file, "FIELD_FIX_VERSION")
    rec_dir = os.environ.get("RTU_PADDLE_REC_MODEL_DIR")
    # 模型放哪裡：跟 paddle_engine._create_paddle 一樣（PADDLE_PDX_CACHE_HOME，沒設就 RTU_PADDLE_MODEL_DIR，再沒有就 ~/.paddlex）
    cache = Path(os.environ.get("PADDLE_PDX_CACHE_HOME") or os.environ.get("RTU_PADDLE_MODEL_DIR") or Path.home() / ".paddlex")
    engine = None
    if packages["paddleocr"] and None not in (detection, recognition, scale, field_fix):
        engine = (f"paddleocr-{packages['paddleocr']}+{detection}+{recognition}"
                  + (f"+rec:{os.path.basename(os.path.normpath(rec_dir))}" if rec_dir else "")
                  + f"+scale{scale:g}+wordbox+{field_fix}")
    components = {
        "screen": _constant(f"{M2_DIR}/screen.py", "SCREEN_VERSION"),
        "screen_fallback": _constant(improved_file, "TEXT_SCREEN_VERSION"),
        "quality": _constant(improved_file, "PADDLE_QUALITY_VERSION"),
        "preprocess": _constant(f"{M2_DIR}/preprocess.py", "PREPROCESS_VERSION"),
        "ocr_engine": engine or "待補（這個 Python 環境沒裝 paddleocr；在 Paddle 伺服器環境重新產生）",
        "reread": _constant(improved_file, "NO_REREAD"),
        "text": _constant(f"{M2_DIR}/parsing.py", "TEXT_VERSION"),
        "parser": _constant(f"{M2_DIR}/parsing.py", "PARSER_VERSION"),
        "gate": _constant(improved_file, "GATE_VERSION"),
        "thresholds": {"version": thresholds.get("version"), "selected_on": thresholds.get("selected_on"),
                       "file": file_entry(thresholds_path)},
    }
    recipe = [_constant(improved_file, "IMPROVED_NAME"), components["screen"], components["quality"],
              components["preprocess"], engine, components["reread"], components["text"], components["parser"],
              components["gate"], thresholds.get("version")]
    method = _constant(f"{M2_DIR}/router.py", "OCR_METHOD")
    if method != "improved":
        version = f"待補（router.py 的 OCR_METHOD 是 {method!r}，不是 improved，不會用到 Paddle）"
    elif engine is None:
        version = "待補（這個 Python 環境沒裝 paddleocr，不知道引擎版本；在 Paddle 伺服器環境重新產生）"
    elif None in recipe:
        version = "待補（M2 的版本常數找不到，可能改名了；對照 improved.build_model_version 更新這裡）"
    else:
        version = "+".join(str(part) for part in recipe)
    fallback = _m2_tesseract(run, engine_suffix="+fallback")
    return {"ocr_method": method, "model_version": version, "components": components,
            "paddle": {"packages": packages,
                       "models": {"detection": _paddle_model(detection, cache / "official_models" / str(detection)),
                                  "recognition": _paddle_model(recognition, Path(rec_dir) if rec_dir
                                                               else cache / "official_models" / str(recognition))},
                       "warmup": "伺服器啟動時兩個讀字器各讀兩次（paddle_engine.warm_up），結果在 /api/v1/health 的 data.ocr",
                       "environment_lock": file_entry(ROOT / PADDLE_LOCK)},
            "fallback": {"when": "Paddle 出任何錯：整張照片改走 Tesseract 完整管線（點陣重辨識、Tesseract 的門檻）",
                         "model_version": fallback["model_version"],
                         "thresholds": fallback["components"].get("thresholds")}}


def _m2(run: Run, engine_choice: str | None = None) -> dict[str, Any]:
    """M2 的版本：實際選的讀字引擎（Tesseract 或 Paddle）那一條管線；Paddle 另外記備援。"""
    selected = ocr_engine_choice(engine_choice)
    entry = _m2_paddle(run) if selected == "paddle" else _m2_tesseract(run)
    mock = _constant(f"{M2_DIR}/router.py", "MOCK_MODEL_VERSION")
    return {"ocr_method": entry.pop("ocr_method"), "ocr_engine_selected": selected, **entry,
            "mock_model_version": f"{mock}（只給 Golden Case 固定假資料用，不是辨識流程的版本）"}


def _m4_system_prompt(settings: dict[str, Any]) -> str | None:
    """
    M4 送給模型的系統提示詞：照 rag.system_prompt 的組法，用 rag.py 的規則常數自己組，不 import M4
    （跟 M2 方案 A 一樣；tests/common/test_release_manifest.py 核對兩邊一樣）。不認得的提示詞版本回 None，不猜。
    """
    names = ("_RULES_V1", "_RULE4_V2", "_RULE_ZH_V2", "_RULE_NAMES_V3", "_RULES_V4")
    rules_v1, rule4_v2, rule_zh, rule_names, rules_v4 = (_literal(M4_RAG, name) for name in names)
    version = settings.get("prompt")
    if version not in ("v1", "v2", "v3", "v4") or None in (rules_v1, rule4_v2, rule_zh, rule_names, rules_v4):
        return None
    rules = list(rules_v1)
    if version in ("v2", "v3", "v4"):
        rules[3] = rule4_v2
        rules.append(rule_zh)
    if version in ("v3", "v4"):
        rules.append(rule_names)
    if version == "v4":
        rules += rules_v4
    if settings.get("max_answer_chars"):
        rules.append(f"答案要精簡：answer 最多 {settings['max_answer_chars']} 個字（不含引用標記），"
                     "只寫回答問題需要的重點與必要的安全前置條件，不要重述問題。")
    numbered = "\n".join(f"{number}. {rule}" for number, rule in enumerate(rules, start=1))
    return f"你是企業內部維修知識查證模組，只能根據本次 evidence pack 中的核准文件片段回答。\n\n規則：\n{numbered}"


def _m4_output_schema(settings: dict[str, Any]) -> dict[str, Any] | None:
    """M4 送給模型的 JSON Schema：照 rag.answer_schema 的組法（ANSWER_SCHEMA 加上長度上限、寫成一段），不 import M4。"""
    schema, pattern = _literal(M4_RAG, "ANSWER_SCHEMA"), _constant(M4_RAG, "SINGLE_PARAGRAPH_PATTERN")
    if not isinstance(schema, dict) or not isinstance(pattern, str):
        return None
    answer, limit = schema["properties"]["answer"], settings.get("answer_max_length")
    if limit:
        answer["maxLength"] = limit
    if settings.get("single_paragraph"):
        if settings.get("length_in_pattern") and limit:
            pattern = pattern.removesuffix("*$") + f"{{0,{limit}}}$"
        answer["pattern"] = pattern
    return schema


def _m4_llm() -> dict[str, Any]:
    """M4 交給模型的方式：正式設定 rag.DEFAULT_LLM_SETTINGS，和照這個設定送出的提示詞、JSON Schema 的雜湊。"""
    settings = _dataclass_fields(M4_RAG, "DEFAULT_LLM_SETTINGS")
    prompt = _m4_system_prompt(settings) if settings else None
    schema = _m4_output_schema(settings) if settings else None
    missing = "待補（rag.py 的{}讀不到，可能改名或改了組法；對照 rag.{} 更新這裡）"
    return {"prompt_version": settings.get("prompt") if settings else missing.format("正式設定", "DEFAULT_LLM_SETTINGS"),
            "prompt_sha256": _text_sha256(prompt) if prompt else missing.format("提示詞", "system_prompt"),
            "output_schema_sha256": _text_sha256(schema) if schema else missing.format(" JSON Schema ", "answer_schema"),
            "llm_settings": settings or missing.format("正式設定", "DEFAULT_LLM_SETTINGS")}


def _quantization(model: str) -> str | None:
    """exact tag 裡的量化（gemma4:12b-it-q4_K_M → Q4_K_M），寫成 ollama show 顯示的樣子；看不出來回 None。"""
    match = re.search(r"[:-](q\d+(?:_[0-9a-z]+)*|fp16|bf16|f16|fp32|f32)$", model, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _switch_log() -> dict[str, Any]:
    """
    有沒有換模（docs/09「LLM 放行」的 switch log）：llm.py 的模型和 digest 跟 docs/11 第 8.1 節選型定案的一樣就是沒換模、
    沒有 switch log；不一樣（或讀不到選型紀錄）就要人填換模紀錄。
    """
    text = (ROOT / LLM_SELECTION).read_text(encoding="utf-8")
    match = re.search(r"\*\*唯一 active model\*\*\s*\|\s*`([^`]+)`，digest `([0-9a-f]{64})`", text)
    selection = f"{LLM_SELECTION} 第 8.1 節"
    if match and match.groups() == (llm.ACTIVE_MODEL, llm.ACTIVE_DIGEST):
        return {"switched": False, "selection": selection,
                "log": "沒有換模：llm.py 的模型和 digest 跟選型定案的一樣，所以沒有 switch log"}
    return {"switched": True if match else None, "selection": selection, "log": TODO}


def _models(run: Run, ocr_engine: str | None = None) -> dict[str, Any]:
    m3 = json.loads((M3_ARTIFACTS / "model_manifest.json").read_text(encoding="utf-8"))
    prompt = _constant(M5_AGENT, "SYSTEM_PROMPT")
    schema = _literal(M5_AGENT, "OUTPUT_SCHEMA")
    return {
        "m1": {"method": "規則（M1 不用 LLM，docs/11 第 8 節）",
               "rule_version": _constant("app/modules/intake/draft.py", "RULE_VERSION"),
               "baseline_version": _constant("app/modules/intake/baseline.py", "BASELINE_VERSION"),
               "line_rules_version": _constant("app/modules/intake/router.py", "LINE_VERSION"),
               # 獨立展示頁（#121）：規則版與 Gemma 並排，不寫入正式資料；提示詞、輸出格式的雜湊頁面會再核對
               "ai_demo_page": {"path": "/demo/intake/ai-demo",
                                "note": "展示用，不是正式報修流程；用下面 llm 的同一個模型（module=m1_demo）",
                                "prompts": {"v1": file_entry(ROOT / "evaluation/llm_bakeoff/prompts/m1.txt"),
                                            "v2": file_entry(M1_EXPERIMENTS / "prompts" / "m1_v2.txt")},
                                "schema": file_entry(ROOT / "evaluation/llm_bakeoff/schemas/m1.json")}},
        "m2": _m2(run, ocr_engine),
        "m3": {"model_version": m3.get("model_version"), "model": file_entry(M3_ARTIFACTS / "rf_model.pkl"),
               "rules": file_entry(M3_ARTIFACTS / "baseline_rules.json"),
               "model_manifest": file_entry(M3_ARTIFACTS / "model_manifest.json")},
        "m4": {"baseline_version": _constant("app/modules/knowledge/router.py", "BASELINE_VERSION"),
               "chunker_version": _constant("app/modules/knowledge/ingest/chunker.py", "CHUNKER_VERSION"),
               "glossary_version": _constant("app/modules/knowledge/glossary.py", "GLOSSARY_VERSION"),
               "retrieval": "看 rag 這一節",
               **_m4_llm()},
        "m5": {"rules_version": _constant("app/modules/work_order/baseline.py", "RULES_VERSION"),
               "state_machine_version": _constant("app/modules/work_order/router.py", "RULES_VERSION"),
               "prompt_version": _constant(M5_AGENT, "PROMPT_VERSION"),
               "wording_guard_version": _constant(M5_AGENT, "WORDING_GUARD_VERSION"),
               "prompt_sha256": _text_sha256(prompt) if prompt else "待補",
               "output_schema_sha256": _text_sha256(schema) if schema else "待補（agent.py 的 OUTPUT_SCHEMA 讀不到，可能改名或不是字面值）"},
        "llm": {"model": llm.ACTIVE_MODEL, "digest": llm.ACTIVE_DIGEST,   # model 是 exact tag
                "quantization": _quantization(llm.ACTIVE_MODEL) or "待補（exact tag 看不出量化，用 ollama show 查）",
                "used_by": list(llm.NUM_PREDICT),   # 共用介面准用模型的地方
                "runtime": "Ollama（版本看 environment.runtimes.ollama）",
                "switch_log": _switch_log(),
                "prompt_schema_hashes": "M4、M5 的 prompt_sha256、output_schema_sha256 跟 M5 比較／驗收封存的方法設定同一套算法"
                                        "（work_order/real_compare.method_settings），可以直接對照"},
    }


def _rag() -> dict[str, Any]:
    path = DATA_RELEASE / "m4" / "rag_manifest.yaml"
    rag = yaml.safe_load(path.read_text(encoding="utf-8"))
    extractor = rag.get("extractor") or {}
    return {
        "rag_manifest": file_entry(path),
        "corpus": file_entry(DATA_RELEASE / "m4" / "document_manifest.csv"),
        "documents": [document["document_id"] for document in rag.get("documents", [])],
        "index_version": rag.get("index_version"),
        "chunk_set_sha256": rag.get("chunk_set_sha256"),
        "extractor": f"{extractor.get('tool')} {extractor.get('version')}",
        "embedding": rag.get("embedding") or "待補（rag_manifest.yaml 還沒有 embedding）",
        "reranker": rag.get("reranker") or "待補（rag_manifest.yaml 還沒有 reranker）",
    }


def _environment(run: Run) -> dict[str, Any]:
    release = platform.mac_ver()[0] or platform.release()
    return {
        "python": platform.python_version(),
        "platform": f"{platform.system()} {release} {platform.machine()}",
        "mac_model": run(["sysctl", "-n", "hw.model"]) or "待補（不是 Mac，或查不到型號）",
        "requirements": file_entry(ROOT / "requirements.txt"),
        "constraints": file_entry(ROOT / "constraints.txt"),
        "runtimes": {
            "docker": run(["docker", "version", "--format", "{{.Server.Version}}"]) or "待補（Docker 沒開）",
            "ollama": _version_line(run(["ollama", "--version"])) or "待補（沒裝 Ollama）",
            "tesseract": _version_line(run(["tesseract", "--version"])) or "待補（沒裝 Tesseract）",
            "pdftotext": _version_line(run(["pdftotext", "-v"], ok_codes=(0, 99))) or "待補（沒裝 poppler）",
        },
    }


def build(release_id: str, created_by: str, run: Run = run_command, now: datetime | None = None,
          ocr_engine: str | None = None) -> dict[str, Any]:
    """ocr_engine：M2 用哪個讀字引擎（tesseract／paddle）；沒給就看環境變數 RTU_OCR_ENGINE（跟伺服器啟動時一樣）。"""
    check_release_id(release_id)
    git = _git(run)
    if not release_id.startswith("draft-"):
        git = {**git, "planned_tag": release_id,
               "tag_note": f"{str(git['commit'])[:7]} 是產生清單時的來源版本；tag {release_id} 在這份清單合併到 main 之後，"
                           f"建在合併的 commit 上（還沒建之前 tag 是 null）"}
    return {
        "release": {"release_id": release_id, "status": "draft" if release_id.startswith("draft-") else "release",
                    "created_at": (now or datetime.now(TAIPEI)).isoformat(timespec="seconds"),
                    "created_by": created_by},
        "git": git,
        "api": {"openapi": file_entry(ROOT / "docs" / "openapi.json")},
        "database": _database(run),
        "datasets": _datasets(run),
        "models": _models(run, ocr_engine),
        "rag": _rag(),
        "environment": _environment(run),
        # 產生清單的 commit 不一定跑過 GitHub 檢查：填實際的執行連結和受測版本（組長複查 #127）
        "tests": {"ci": TODO,
                  "reports": {"golden_case": TODO, "contract": TODO, "integration": TODO, "e2e": TODO}},
        "known_limitations": TODO,
        "p1_p2": TODO,
        "rollback_release": TODO,
    }


def to_yaml(manifest: dict[str, Any]) -> str:
    return HEADER + yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False, default_flow_style=False, width=1000)


def write(manifest: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_yaml(manifest), encoding="utf-8", newline="\n")


def _count(value: Any, test: Callable[[str], bool]) -> int:
    if isinstance(value, dict):
        return sum(_count(item, test) for item in value.values())
    if isinstance(value, list):
        return sum(_count(item, test) for item in value)
    return int(isinstance(value, str) and test(value))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="產生 release manifest（docs/06 第 10 節）")
    parser.add_argument("release_id", help="draft- 開頭是草稿（可重新產生）；其他是正式版本（寫好就不能覆蓋），例如 v1.0-demo")
    parser.add_argument("--created-by", default="組長", help="建立者（預設：組長）")
    parser.add_argument("--ocr-engine", choices=("tesseract", "paddle"),
                        help="M2 讀字引擎（預設看環境變數 RTU_OCR_ENGINE；選 paddle 要在 Paddle 伺服器環境執行）")
    args = parser.parse_args(argv)
    try:
        release_id = check_release_id(args.release_id)
    except ValueError as error:
        print(error)
        return 1
    path = RELEASES_DIR / release_id / "manifest.yaml"
    if path.exists() and not release_id.startswith("draft-"):
        print(f"{path} 已經存在：正式版本的清單寫好就不能覆蓋，要改請用新的 release ID")
        return 1
    manifest = build(release_id, args.created_by, run=run_command, ocr_engine=args.ocr_engine)
    write(manifest, path)
    pending = _count(manifest, lambda text: text.startswith("待補"))
    todo = _count(manifest, lambda text: text == TODO)
    print(f"已寫入 {path}（待補 {pending} 項、待填 {todo} 項）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
