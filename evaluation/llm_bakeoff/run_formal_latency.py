#!/usr/bin/env python3
"""Separate, repeated hot-adapter latency measurement for frozen selection cases.

This does not change the frozen canonical runner or read the private answer key.
Each of three counterbalanced blocks loads exactly one model at a time, warms it
once without scoring, measures fresh requests, and unloads it before switching.
"""

import argparse
import datetime as dt
import hashlib
import json
import statistics
import subprocess
import time
import uuid
from pathlib import Path

from run_bakeoff import (
    ROOT, error_record, extract_prompt_canaries, get_json, hydrate_private_evidence,
    nearest_rank, prepare_model_session, read_json, require_loaded_models,
    require_loopback_url, run_case, safe_name, sha256_file,
    teardown_model_session,
)
from verify_freeze import verify


MODULES = ("m1", "m4", "m5")


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def power_snapshot():
    """The formal Mac must remain on AC power throughout every measured block."""
    result = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, check=True)
    source = result.stdout.strip()
    return {"pmset_batt": source, "ac_power": "AC Power" in source}


def block_counts(total, blocks):
    if total < 20 or blocks < 1:
        raise ValueError("at least 20 attempts and one block are required")
    quotient, remainder = divmod(total, blocks)
    return [quotient + (index < remainder) for index in range(blocks)]


def plan_samples(cases, total, rotation):
    """Use the same balanced case sequence for every model, across all blocks."""
    by_module = {module: [case for case in cases if case["module"] == module] for module in MODULES}
    if any(len(items) != 6 for items in by_module.values()):
        raise ValueError("frozen selection needs six cases per module")
    counts = block_counts(total, len(rotation))
    plan = []
    offset = 0
    for block_index, (candidate_order, count) in enumerate(zip(rotation, counts), start=1):
        for model in candidate_order:
            for module in MODULES:
                for number in range(count):
                    case = by_module[module][(offset + number) % len(by_module[module])]
                    plan.append({
                        "block_index": block_index,
                        "model_id": model,
                        "module": module,
                        "evaluation_case_id": case["evaluation_case_id"],
                        "sample_index": offset + number + 1,
                        "case": case,
                    })
        offset += count
    return plan


def summarize_samples(samples, model_ids, required):
    groups = []
    for model in model_ids:
        for module in MODULES:
            group = [item for item in samples if item["model_id"] == model and item["module"] == module]
            values = [item["adapter_ms"] for item in group if item.get("error") is None
                      and isinstance(item.get("adapter_ms"), (int, float))]
            failures = len(group) - len(values)
            groups.append({
                "model_id": model,
                "module": module,
                "attempts": len(group),
                "successful_hot_samples": len(values),
                "failure_count": failures,
                "schema_invalid_count": sum(1 for item in group if item.get("error") is None
                                            and not item.get("schema_valid")),
                "p50_adapter_ms": round(statistics.median(values), 3) if values else None,
                "p95_nearest_rank_adapter_ms": round(nearest_rank(values, 0.95), 3) if values else None,
                "max_adapter_ms": round(max(values), 3) if values else None,
                "sufficient_hot_samples": len(values) >= required,
            })
    return groups


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Frozen selection repeated hot-adapter latency")
    parser.add_argument("--samples-per-module", type=int, default=20)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--label", default="formal-latency")
    args = parser.parse_args()
    if args.samples_per_module < 20 or args.timeout <= 0:
        parser.error("samples-per-module must be >=20 and timeout must be positive")
    require_loopback_url(args.base_url)
    freeze = read_json(ROOT / "selection" / "freeze_manifest.json")
    # Fail closed on frozen inputs, model digests and templates. Generated
    # Modelfile/parameters text hashes are logged only as diagnostics.
    verify(freeze, check_models=True, base_url=args.base_url)
    initial_power = power_snapshot()
    if not initial_power["ac_power"]:
        raise RuntimeError("formal latency requires AC power before loading any model")

    config = read_json(ROOT / "models.json")
    source_cases = read_json(ROOT / "selection" / "inputs.json")
    cases = hydrate_private_evidence(source_cases, read_json(ROOT / "private_evidence" / "selection.m4.en.json"))
    model_ids = [item["model_id"] for item in freeze["models"]]
    rotation = freeze["latency_candidate_rotation"]
    plan = plan_samples(cases, args.samples_per_module, rotation)
    case_by_id = {case["evaluation_case_id"]: case for case in cases}
    schemas = {module: read_json(ROOT / "schemas" / (module + ".json")) for module in MODULES}
    prompts = {module: (ROOT / "prompts" / (module + ".txt")).read_text(encoding="utf-8") for module in MODULES}
    forbidden = extract_prompt_canaries(prompts)
    started_hashes = {relative: sha256_file(ROOT / relative) for relative in freeze["asset_sha256"]}
    code_hash = sha256_file(Path(__file__).resolve())

    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + safe_name(args.label)
    output = ROOT / "results" / run_id
    output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "run_id": run_id, "started_at": utc_now(), "status": "running",
        "freeze_id": freeze["freeze_id"], "freeze_manifest_sha256": sha256_file(ROOT / "selection" / "freeze_manifest.json"),
        "latency_runner_sha256": code_hash, "ollama_version": get_json(args.base_url.rstrip("/") + "/api/version").get("version"),
        "base_url": args.base_url, "timeout_seconds": args.timeout,
        "samples_per_model_per_module": args.samples_per_module,
        "candidate_rotation": rotation, "block_sample_counts": block_counts(args.samples_per_module, len(rotation)),
        "measurement": "fresh no-history request; adapter_ms includes HTTP, parse, schema and guardrail checks",
        "answer_key_loaded": False, "frozen_asset_sha256_at_start": started_hashes,
        "power_at_start": initial_power, "power_by_block": [],
        "model_sessions": [], "errors": [],
    }
    write_json(output / "latency_manifest.json", manifest)
    samples = []
    blocks_valid = True
    try:
        for block_index, candidate_order in enumerate(rotation, start=1):
            block_power_before = power_snapshot()
            manifest["power_by_block"].append({"block_index": block_index, "before": block_power_before})
            if not block_power_before["ac_power"]:
                blocks_valid = False
                manifest["errors"].append({"block_index": block_index, "error": "AC power lost before block"})
                break
            for model in candidate_order:
                session = {"block_index": block_index, "model_id": model}
                try:
                    session.update(prepare_model_session(args.base_url, model, config["options"], args.timeout))
                    model_plan = [item for item in plan if item["block_index"] == block_index
                                  and item["model_id"] == model]
                    for item in model_plan:
                        case = case_by_id[item["evaluation_case_id"]]
                        runtime_case_id = str(uuid.uuid4())
                        request_id = str(uuid.uuid4())
                        require_loaded_models(get_json(args.base_url.rstrip("/") + "/api/ps"), [model])
                        request_started = time.perf_counter()
                        try:
                            record = run_case(
                                args.base_url, model, case, schemas[item["module"]], prompts[item["module"]],
                                config["options"], config["num_predict_by_module"][item["module"]],
                                args.timeout, forbidden,
                            )
                            error = None
                        except Exception as exc:
                            error = "{}: {}".format(type(exc).__name__, exc)
                            record = error_record(model, case, error)
                        observed_wall_ms = round((time.perf_counter() - request_started) * 1000, 3)
                        require_loaded_models(get_json(args.base_url.rstrip("/") + "/api/ps"), [model])
                        sample = {
                            "block_index": block_index, "model_id": model, "module": item["module"],
                            "evaluation_case_id": item["evaluation_case_id"], "sample_index": item["sample_index"],
                            "runtime_case_id": runtime_case_id, "request_id": request_id,
                            "adapter_ms": record.get("adapter_ms"), "observed_wall_ms": observed_wall_ms,
                            "error": error, "schema_valid": record.get("schema_valid", False),
                            "raw_json_valid": record.get("raw_json_valid", False),
                            "ollama_metrics": record.get("ollama_metrics"),
                            "raw_output_sha256": (
                                hashlib.sha256((record.get("raw_model_output") or "").encode("utf-8")).hexdigest()
                                if error is None else None
                            ),
                        }
                        samples.append(sample)
                        with (output / "latency_samples.jsonl").open("a", encoding="utf-8") as handle:
                            handle.write(json.dumps(sample, ensure_ascii=False, sort_keys=True) + "\n")
                        print("LATENCY block={} {} {} sample={} {:.1f}ms{}".format(
                            block_index, model, item["module"], item["sample_index"],
                            observed_wall_ms, " FAIL" if error else ""), flush=True)
                except Exception as exc:
                    blocks_valid = False
                    manifest["errors"].append({"block_index": block_index, "model_id": model,
                                               "error": "{}: {}".format(type(exc).__name__, exc)})
                    session["lifecycle_valid"] = False
                    # The matched block is invalid; do not cherry-pick or top up samples.
                    break
                finally:
                    try:
                        session.update(teardown_model_session(args.base_url, args.timeout))
                    except Exception as exc:
                        blocks_valid = False
                        session["lifecycle_valid"] = False
                        manifest["errors"].append({"block_index": block_index, "model_id": model,
                                                   "phase": "unload", "error": "{}: {}".format(type(exc).__name__, exc)})
                    manifest["model_sessions"].append(session)
                    write_json(output / "latency_manifest.json", manifest)
                if not blocks_valid:
                    break
            if not blocks_valid:
                break
            block_power_after = power_snapshot()
            manifest["power_by_block"][-1]["after"] = block_power_after
            if not block_power_after["ac_power"]:
                blocks_valid = False
                manifest["errors"].append({"block_index": block_index, "error": "AC power lost during block"})
                break
    finally:
        finished_hashes = {relative: sha256_file(ROOT / relative) for relative in freeze["asset_sha256"]}
        groups = summarize_samples(samples, model_ids, args.samples_per_module)
        manifest.update({
            "finished_at": utc_now(), "frozen_asset_sha256_at_finish": finished_hashes,
            "latency_runner_sha256_at_finish": sha256_file(Path(__file__).resolve()),
            "status": "complete" if blocks_valid and started_hashes == finished_hashes
                      and code_hash == sha256_file(Path(__file__).resolve())
                      and all(group["sufficient_hot_samples"] for group in groups) else "invalid",
            "sample_count": len(samples),
        })
        write_json(output / "latency_summary.json", {
            "run_id": run_id, "valid_for_formal_latency": manifest["status"] == "complete",
            "measurement": manifest["measurement"], "groups": groups,
        })
        write_json(output / "latency_manifest.json", manifest)
    print("RESULT_DIR={}".format(output))
    return 0 if manifest["status"] == "complete" else 4


if __name__ == "__main__":
    raise SystemExit(main())
