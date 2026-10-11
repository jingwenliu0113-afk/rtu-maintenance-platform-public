"""
M3 Mac 驗收（docs/03 第 11 節）。在一個全新的 Python 程序裡執行：

    python -m app.modules.fault_analysis.pipeline.mac_smoke

量測並檢查：
  - 啟動時間（載入 app）、模型載入時間
  - Golden Case 完整流程連跑 10 次（分析 → 查最新 → 查單筆 → 覆核），不當機、狀態碼與輸出格式一致、結果一致
  - 熱啟動推論 p50／p95（契約：p95 ≤ 5 秒）
  - 記憶體峰值
  - 斷網需要的本機檔案（共用 Bootstrap、Chart.js、範例時窗、模型）都在，頁面沒有用 CDN
結果寫到 reports/mac_smoke/<電腦名稱>-<時間>.json；任何一項失敗 exit code 為 1。
不需要網路，也不需要 test 資料；需要資料庫在跑（docker compose up -d --wait）。
用的是另一個 _test 資料庫（跟 pytest 一樣），不會動到展示資料。
"""

import time

_process_start = time.perf_counter()

import json  # noqa: E402
import platform  # noqa: E402
import sys  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402
from uuid import uuid4  # noqa: E402

RUNS = 10
LATENCY_SAMPLES = 30
P95_LIMIT_SECONDS = 5.0


def peak_memory_mb() -> float | None:
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak / 1024 / 1024 if sys.platform == "darwin" else peak / 1024   # macOS 是 bytes，Linux 是 KB
    except ImportError:  # Windows
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return counters.PeakWorkingSetSize / 1024 / 1024
        return None


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q / 100 * (len(ordered) - 1))))
    return ordered[index]


def main() -> int:
    import_start = time.perf_counter()
    import os

    from fastapi.testclient import TestClient

    from app.common import db
    from app.common.schemas import SuccessEnvelope
    from app.main import app
    from app.modules.fault_analysis.model import MODEL_PATH, load_model
    from app.modules.fault_analysis.pages import SAMPLES_PATH, STATIC_DIR, STATIC_FILES
    app_import_s = time.perf_counter() - import_start

    checks: dict[str, bool] = {}
    notes: list[str] = []
    if db.status() != "ok":
        print("資料庫沒有啟動：先執行 docker compose up -d --wait，再重跑一次")
        return 1
    # 跟 pytest 一樣改用 _test 資料庫：驗收過程建立的案件和分析不會混進展示資料
    test_url = db.create_test_database()
    db.migrate(test_url)
    os.environ["DATABASE_URL"] = test_url

    def new_case() -> str:
        case_id = str(uuid4())
        with db.connect() as conn:
            conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, 'PENDING_ANALYSIS')", (case_id,))
        return case_id

    files = {"model": MODEL_PATH, "samples": SAMPLES_PATH, **{name: STATIC_DIR / name for name in STATIC_FILES}}
    for name, path in files.items():
        checks[f"file_exists:{name}"] = path.exists()

    model_start = time.perf_counter()
    try:
        bundle = load_model()
        model_version = bundle.version
        checks["model_loads"] = True
    except Exception as exc:  # noqa: BLE001 — 驗收報告要記錄任何載入失敗
        model_version = None
        checks["model_loads"] = False
        notes.append(f"模型載入失敗：{exc}")
    model_load_s = time.perf_counter() - model_start

    client = TestClient(app, raise_server_exceptions=False)
    checks["login_as_supervisor"] = client.post("/api/v1/demo/session",
                                                json={"account_id": "supervisor_a"}).status_code == 200
    golden = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))[0]
    body = {key: golden[key] for key in ("telemetry_dataset_id", "telemetry_window_id", "observations")}

    first_request_start = time.perf_counter()
    first = client.post(f"/api/v1/cases/{new_case()}/fault-analyses", json=body)
    first_request_s = time.perf_counter() - first_request_start
    startup_s = time.perf_counter() - _process_start

    run_results, labels, failures = [], set(), 0
    for run in range(1, RUNS + 1):
        case_id = new_case()
        steps = {}
        try:
            created = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=body,
                                  headers={"Idempotency-Key": str(uuid4())})
            steps["create"] = created.status_code
            envelope = SuccessEnvelope.model_validate(created.json())
            fault_analysis_id = envelope.data["fault_analysis_id"]
            labels.add(envelope.data["label"])
            steps["latest"] = client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest").status_code
            steps["single"] = client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").status_code
            steps["review"] = client.post(f"/api/v1/fault-analyses/{fault_analysis_id}/reviews", json={
                "review_label": envelope.data["label"], "review_note": f"smoke run {run}",
                "actor_id": "supervisor_a", "based_on_review_id": None}).status_code
            steps["page"] = client.get(f"/demo/fault-analysis?fault_analysis_id={fault_analysis_id}").status_code
            ok = steps == {"create": 201, "latest": 200, "single": 200, "review": 200, "page": 200}
        except Exception as exc:  # noqa: BLE001
            ok = False
            steps["error"] = type(exc).__name__
        failures += not ok
        run_results.append({"run": run, "ok": ok, **steps})
    checks[f"{RUNS}_runs_without_failure"] = failures == 0
    checks["consistent_label"] = len(labels) == 1
    checks["golden_is_oa_damper_stuck"] = labels == {"oa_damper_stuck"}

    latencies = []
    case_id = new_case()
    for _ in range(LATENCY_SAMPLES):
        start = time.perf_counter()
        client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=body)
        latencies.append(time.perf_counter() - start)
    p50, p95 = percentile(latencies, 50), percentile(latencies, 95)
    checks["p95_within_limit"] = p95 <= P95_LIMIT_SECONDS

    page = client.get(f"/demo/fault-analysis?case_id={case_id}")
    checks["page_renders"] = page.status_code == 200 and "seriesChart" in page.text
    checks["page_has_no_cdn"] = "cdn." not in page.text and "https://" not in page.text
    for name in STATIC_FILES:
        checks[f"static_served:{name}"] = client.get(f"/demo/fault-analysis/static/{name}").status_code == 200
    checks["shared_bootstrap_served"] = client.get("/static/vendor/bootstrap/bootstrap.min.css").status_code == 200

    report = {
        "machine": platform.node(),
        "platform": platform.platform(),
        "machine_arch": platform.machine(),
        "python": platform.python_version(),
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_version": model_version,
        "first_request_status": first.status_code,
        "timings_s": {
            "startup_until_first_result": round(startup_s, 3),
            "app_import": round(app_import_s, 3),
            "model_load": round(model_load_s, 3),
            "first_request": round(first_request_s, 3),
            "warm_p50": round(p50, 4),
            "warm_p95": round(p95, 4),
        },
        "peak_memory_mb": None if (mb := peak_memory_mb()) is None else round(mb, 1),
        "runs": run_results,
        "checks": checks,
        "passed": all(checks.values()),
        "notes": notes,
    }
    out_dir = Path(__file__).resolve().parents[1] / "reports" / "mac_smoke"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    out_path = out_dir / f"{platform.node() or 'machine'}-{stamp}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    print(json.dumps({k: report[k] for k in ("platform", "timings_s", "peak_memory_mb", "passed")}, ensure_ascii=False, indent=2))
    for name, ok in checks.items():
        if not ok:
            print(f"未通過：{name}")
    print(f"完整紀錄：{out_path}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
