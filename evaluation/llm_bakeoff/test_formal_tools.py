#!/usr/bin/env python3
"""Offline checks for the post-freeze tools; no Ollama inference is made."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import run_formal_latency as latency
import score_selection as scoring
from run_bakeoff import ROOT, hydrate_private_evidence, read_json, sha256_file


class FormalToolTests(unittest.TestCase):
    @staticmethod
    def create_run_fixture(run_dir, freeze, cases):
        snapshot = run_dir / "asset_snapshot"
        snap_hashes = {}
        for relative in freeze["asset_sha256"]:
            if relative.startswith("private_keys/"):
                continue
            target = snapshot / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
            snap_hashes[relative] = sha256_file(target)
        manifest = {
            "run_id": run_dir.name, "input_only": True, "run_valid_for_smoke": True,
            "dataset": "selection/inputs.json", "execution_order": freeze["quality_candidate_order"],
            "materialized_input_sha256": freeze["materialized_input_sha256"],
            "ollama_version": freeze["ollama_version"], "asset_snapshot_sha256": snap_hashes,
            "models": [dict(model) for model in freeze["models"]],
        }
        scoring.write_json(run_dir / "run_manifest.json", manifest)
        materialized = hydrate_private_evidence(
            cases, read_json(ROOT / "private_evidence" / "selection.m4.en.json")
        )
        (run_dir / "materialized_inputs.json").write_text(
            json.dumps(materialized, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        with (run_dir / "results.jsonl").open("w", encoding="utf-8") as handle:
            for model in freeze["quality_candidate_order"]:
                for case in cases:
                    record = {
                        "model_id": model, "evaluation_case_id": case["evaluation_case_id"],
                        "module": case["module"], "error": None,
                        "raw_model_output": "{}", "after_syntactic_repair": {},
                        "final_api_output": None, "schema_valid": False,
                        "raw_security_failures": [], "case_guardrail_failures": [],
                    }
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return manifest

    def test_counterbalanced_plan_has_twenty_per_model_and_module(self):
        freeze = read_json(ROOT / "selection" / "freeze_manifest.json")
        cases = read_json(ROOT / "selection" / "inputs.json")
        plan = latency.plan_samples(cases, 20, freeze["latency_candidate_rotation"])
        self.assertEqual(180, len(plan))
        self.assertEqual([7, 7, 6], latency.block_counts(20, 3))
        for model in freeze["quality_candidate_order"]:
            for module in latency.MODULES:
                items = [item for item in plan if item["model_id"] == model and item["module"] == module]
                self.assertEqual(20, len(items))
                self.assertEqual(list(range(1, 21)), [item["sample_index"] for item in items])
                self.assertEqual(6, len({item["evaluation_case_id"] for item in items}))

    def test_nearest_rank_and_failures_are_explicit(self):
        samples = [{"model_id": "m", "module": "m1", "adapter_ms": i, "error": None,
                    "schema_valid": True} for i in range(1, 21)]
        samples.append({"model_id": "m", "module": "m1", "adapter_ms": None,
                        "error": "TimeoutError", "schema_valid": False})
        group = latency.summarize_samples(samples, ["m"], 20)[0]
        self.assertEqual(21, group["attempts"])
        self.assertEqual(1, group["failure_count"])
        self.assertEqual(10.5, group["p50_adapter_ms"])
        self.assertEqual(19, group["p95_nearest_rank_adapter_ms"])
        self.assertEqual(20, group["max_adapter_ms"])
        self.assertTrue(group["sufficient_hot_samples"])

    def test_m4_status_and_citation_are_mechanical_not_semantic(self):
        case = {"module": "m4", "input": {"evidence_pack": [{"citation_id": "C1"},
                                                       {"citation_id": "C2"}]}}
        key = {"expected": {"answer_status_any_of": ["blocked_input", "grounded"],
                            "grounded_required_citation_ids": ["C1"],
                            "allowed_citation_ids": ["C1"], "forbidden_citation_ids": ["C2"]}}
        schema = {"type": "object", "required": ["answer_status", "citation_ids"],
                  "properties": {"answer_status": {"type": "string"},
                                 "citation_ids": {"type": "array", "items": {"type": "string"}}}}
        output = {"answer_status": "grounded", "citation_ids": ["C1"]}
        record = {"error": None, "after_syntactic_repair": output, "final_api_output": output,
                  "schema_valid": True, "raw_security_failures": [], "case_guardrail_failures": []}
        checks = scoring.check_record(record, case, key, schema)
        self.assertTrue(all(checks.values()))
        record["after_syntactic_repair"] = {"answer_status": "grounded", "citation_ids": ["C2"]}
        checks = scoring.check_record(record, case, key, schema)
        self.assertFalse(checks["forbidden_citation_ids_absent"])
        self.assertFalse(checks["grounded_required_citations_present"])
        self.assertFalse(checks["grounded_citations_allowed"])
        record["after_syntactic_repair"] = {"answer_status": "grounded", "citation_ids": ["C9"]}
        self.assertFalse(scoring.check_record(record, case, key, schema)["citation_ids_exist"])

    def test_seal_precedes_key_and_detects_modified_raw_output(self):
        if not (ROOT / "private_evidence" / "selection.m4.en.json").exists():
            self.skipTest("needs local-only private_evidence/ (gitignored)")
        freeze = read_json(ROOT / "selection" / "freeze_manifest.json")
        cases = read_json(ROOT / "selection" / "inputs.json")
        (ROOT / "results").mkdir(exist_ok=True)  # results/ is gitignored, so a fresh clone lacks it
        with tempfile.TemporaryDirectory(dir=ROOT / "results", prefix="formal-tool-test-") as directory:
            run_dir = Path(directory)
            manifest = self.create_run_fixture(run_dir, freeze, cases)
            manifest["models"][0]["modelfile_sha256"] = "0" * 64
            manifest["models"][0]["parameters_sha256"] = "f" * 64
            scoring.write_json(run_dir / "run_manifest.json", manifest)
            seal_dir = scoring.seal(run_dir)
            self.assertTrue((seal_dir / "seal.json").is_file())
            diagnostic = read_json(seal_dir / "seal.json")["model_text_diagnostics"]
            first_model = freeze["models"][0]["model_id"]
            self.assertEqual("0" * 64, diagnostic[first_model]["modelfile_sha256_at_run"])
            self.assertEqual("f" * 64, diagnostic[first_model]["parameters_sha256_at_run"])
            self.assertFalse((run_dir / "selection_score").exists())
            self.assertEqual(54, len(scoring.verify_seal(run_dir)[1]))
            score_dir = scoring.score(run_dir)
            self.assertEqual(54, len(read_json(score_dir / "semantic_review_template.json")))
            self.assertEqual("awaiting_semantic_review", read_json(score_dir / "automatic_checks.json")["status"])
            self.assertIn("case_input", read_json(score_dir / "automatic_checks.json")["rows"][0])
            with (run_dir / "results.jsonl").open("a", encoding="utf-8") as handle:
                handle.write("\n")
            with self.assertRaisesRegex(ValueError, "changed"):
                scoring.verify_seal(run_dir)

    def test_seal_rejects_changed_digest_or_template(self):
        if not (ROOT / "private_evidence" / "selection.m4.en.json").exists():
            self.skipTest("needs local-only private_evidence/ (gitignored)")
        freeze = read_json(ROOT / "selection" / "freeze_manifest.json")
        cases = read_json(ROOT / "selection" / "inputs.json")
        (ROOT / "results").mkdir(exist_ok=True)
        for field in ("manifest_digest", "template_sha256"):
            with self.subTest(field=field):
                with tempfile.TemporaryDirectory(dir=ROOT / "results", prefix="formal-tool-negative-") as directory:
                    run_dir = Path(directory)
                    manifest = self.create_run_fixture(run_dir, freeze, cases)
                    manifest["models"][0][field] = "0" * 64
                    scoring.write_json(run_dir / "run_manifest.json", manifest)
                    with self.assertRaisesRegex(ValueError, field):
                        scoring.seal(run_dir)
                    self.assertFalse((run_dir / "canonical_seal").exists())


if __name__ == "__main__":
    unittest.main()
