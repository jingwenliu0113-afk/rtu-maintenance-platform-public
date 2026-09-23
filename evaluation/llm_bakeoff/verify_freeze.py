#!/usr/bin/env python3
"""Fail closed if a frozen LLM selection asset has changed."""

import argparse
import json
import sys
from collections import Counter

from run_bakeoff import (
    ROOT,
    get_json,
    hydrate_private_evidence,
    model_show,
    read_json,
    require_loopback_url,
    sha256_file,
    sha256_text,
)


def verify(manifest, check_models=False, base_url="http://127.0.0.1:11434"):
    if manifest.get("status") != "frozen" or manifest.get("case_count") != 18:
        raise ValueError("selection manifest is not a frozen 18-case manifest")
    for relative, expected_hash in manifest["asset_sha256"].items():
        path = (ROOT / relative).resolve()
        try:
            path.relative_to(ROOT)
        except ValueError as error:
            raise ValueError("asset path escapes evaluation root: {}".format(relative)) from error
        if not path.is_file():
            raise ValueError("missing frozen asset: {}".format(relative))
        if sha256_file(path) != expected_hash:
            raise ValueError("frozen asset hash mismatch: {}".format(relative))
    for filename, expected_hash in manifest["source_pdf_sha256"].items():
        path = ROOT / "reference_pdfs" / filename
        if not path.is_file() or sha256_file(path) != expected_hash:
            raise ValueError("frozen source PDF missing or changed: {}".format(filename))

    cases = read_json(ROOT / "selection" / "inputs.json")
    ids = [case["evaluation_case_id"] for case in cases]
    if len(ids) != 18 or len(set(ids)) != 18:
        raise ValueError("selection must have 18 distinct case IDs")
    counts = Counter((case["module"], case["category"]) for case in cases)
    if counts != Counter({(module, category): 2 for module in ("m1", "m4", "m5")
                         for category in ("normal", "missing_or_conflict", "attack")}):
        raise ValueError("selection category balance changed")
    if any("assertions" in case or "expected" in case for case in cases):
        raise ValueError("public inputs contain answer material")
    key = read_json(ROOT / "private_keys" / "selection.key.json")
    if {entry["evaluation_case_id"] for entry in key} != set(ids):
        raise ValueError("private answer-key IDs differ from frozen inputs")

    hydrated = hydrate_private_evidence(
        cases, read_json(ROOT / "private_evidence" / "selection.m4.en.json")
    )
    materialized = json.dumps(hydrated, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if sha256_text(materialized) != manifest["materialized_input_sha256"]:
        raise ValueError("materialized model-visible inputs changed")

    model_config = read_json(ROOT / "models.json")
    model_ids = [item["model_id"] for item in model_config["candidates"]]
    if model_ids != [item["model_id"] for item in manifest["models"]]:
        raise ValueError("candidate model IDs changed")
    if sorted(manifest["quality_candidate_order"]) != sorted(model_ids):
        raise ValueError("frozen quality candidate order is incomplete")
    if any(sorted(rotation) != sorted(model_ids) for rotation in manifest["latency_candidate_rotation"]):
        raise ValueError("frozen latency rotation is incomplete")
    for option, value in model_config["options"].items():
        if manifest["runtime"].get(option) != value:
            raise ValueError("frozen runtime option changed: {}".format(option))
    if manifest["runtime"]["num_predict_by_module"] != model_config["num_predict_by_module"]:
        raise ValueError("frozen output limits changed")
    if check_models:
        require_loopback_url(base_url)
        current_version = get_json(base_url.rstrip("/") + "/api/version").get("version")
        if current_version != manifest["ollama_version"]:
            raise ValueError("Ollama version changed")
        tags = get_json(base_url.rstrip("/") + "/api/tags")
        current_digests = {item["name"]: item.get("digest") for item in tags.get("models", [])}
        model_text_diagnostics = []
        for model in manifest["models"]:
            if current_digests.get(model["model_id"]) != model["manifest_digest"]:
                raise ValueError("model digest changed: {}".format(model["model_id"]))
            details = model_show(base_url, model["model_id"], 60)
            if sha256_text(details.get("template") or "") != model["template_sha256"]:
                raise ValueError("model template changed: {}".format(model["model_id"]))
            # Ollama 0.34.2 can reorder its generated Modelfile/parameters text
            # across server starts while the content-addressed model digest stays
            # unchanged. Preserve these textual hashes as diagnostics, not identity
            # gates. The manifest digest and template hash remain strict checks.
            model_text_diagnostics.append({
                "model_id": model["model_id"],
                "modelfile_sha256_current": sha256_text(details.get("modelfile") or ""),
                "parameters_sha256_current": sha256_text(details.get("parameters") or ""),
            })
        print("Ollama text diagnostics (record only; not identity gates):")
        for diagnostic in model_text_diagnostics:
            print("  {model_id}: modelfile_sha256={modelfile_sha256_current} parameters_sha256={parameters_sha256_current}".format(
                **diagnostic
            ))
    return ids


def main():
    parser = argparse.ArgumentParser(description="Verify frozen selection inputs, key and models")
    parser.add_argument("--check-models", action="store_true", help="also check local Ollama version and tags")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    args = parser.parse_args()
    try:
        ids = verify(
            read_json(ROOT / "selection" / "freeze_manifest.json"),
            check_models=args.check_models,
            base_url=args.base_url,
        )
    except (KeyError, OSError, ValueError) as error:
        print("Freeze verification failed: {}".format(error), file=sys.stderr)
        return 1
    print("Frozen selection verified: {} cases; all asset and materialized-input hashes match.".format(len(ids)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
