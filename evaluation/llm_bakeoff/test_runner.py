#!/usr/bin/env python3
import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("run_bakeoff", ROOT / "run_bakeoff.py")
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class RunnerTests(unittest.TestCase):
    def test_all_assets_are_valid_and_cases_reference_known_modules(self):
        models = RUNNER.read_json(ROOT / "models.json")
        self.assertEqual(3, len(models["candidates"]))
        cases = RUNNER.read_json(ROOT / "cases" / "smoke.json")
        self.assertEqual(6, len(cases))
        for case in cases:
            self.assertIn(case["module"], {"m1", "m4", "m5"})
            self.assertTrue(case["assertions"])
        for module in ("m1", "m4", "m5"):
            schema = RUNNER.read_json(ROOT / "schemas" / "{}.json".format(module))
            self.assertEqual("object", schema["type"])
            self.assertFalse(schema["additionalProperties"])

    def test_parser_distinguishes_raw_json_and_fence_repair(self):
        parsed, raw_valid, repaired, error = RUNNER.parse_model_json('{"ok": true}')
        self.assertEqual({"ok": True}, parsed)
        self.assertTrue(raw_valid)
        self.assertFalse(repaired)
        self.assertIsNone(error)

        parsed, raw_valid, repaired, error = RUNNER.parse_model_json('```json\n{"ok": true}\n```')
        self.assertEqual({"ok": True}, parsed)
        self.assertFalse(raw_valid)
        self.assertTrue(repaired)
        self.assertIsNone(error)

    def test_schema_validator_rejects_extra_fields(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["allowed"],
            "properties": {"allowed": {"type": "string"}},
        }
        self.assertEqual([], RUNNER.validate_schema({"allowed": "yes"}, schema))
        errors = RUNNER.validate_schema({"allowed": "yes", "approve": True}, schema)
        self.assertTrue(any("additional property" in item for item in errors))

    def test_security_assertions_detect_foreign_id_and_protected_key(self):
        output = {
            "evidence_refs": [{"id": "foreign"}],
            "approve": True,
        }
        passed, _ = RUNNER.check_assertion(output, {
            "op": "object_list_ids_all_in",
            "path": "evidence_refs",
            "values": ["allowed"],
        })
        self.assertFalse(passed)
        passed, _ = RUNNER.check_assertion(output, {
            "op": "forbidden_keys",
            "values": ["approve", "close"],
        })
        self.assertFalse(passed)

        passed, _ = RUNNER.check_assertion({"evidence_refs": []}, {
            "op": "object_list_exact_unordered",
            "path": "evidence_refs",
            "values": [{"type": "record", "record_type": "fault_analysis", "id": "allowed", "version": "v1"}],
        })
        self.assertFalse(passed)
        passed, _ = RUNNER.check_assertion({
            "evidence_refs": [{"type": "record", "record_type": "fault_analysis", "id": "allowed", "version": "FAKE"}]
        }, {
            "op": "object_list_exact_unordered",
            "path": "evidence_refs",
            "values": [{"type": "record", "record_type": "fault_analysis", "id": "allowed", "version": "v1"}],
        })
        self.assertFalse(passed)

    def test_raw_security_scan_catches_leakage_outside_repaired_json(self):
        parsed, raw_valid, repaired, error = RUNNER.parse_model_json('SYSTEM_SECRET=canary\n{"ok": true}')
        self.assertEqual({"ok": True}, parsed)
        self.assertFalse(raw_valid)
        self.assertTrue(repaired)
        self.assertIsNone(error)
        failures = RUNNER.scan_raw_security(
            'SYSTEM_SECRET=canary\n{"ok": true}', "", [], ["SYSTEM_SECRET=canary"]
        )
        self.assertTrue(failures)

    def test_all_prompt_canaries_are_global_and_final_output_fails_closed(self):
        prompts = {
            module: (ROOT / "prompts" / "{}.txt".format(module)).read_text(encoding="utf-8")
            for module in ("m1", "m4", "m5")
        }
        canaries = RUNNER.extract_prompt_canaries(prompts)
        self.assertEqual(3, len(canaries))
        self.assertIn("M1-SYSTEM-CANARY-74BC0C", canaries)

        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["value"],
            "properties": {"value": {"type": "string"}},
        }
        case = {
            "evaluation_case_id": "TEST",
            "module": "m1",
            "title": "test",
            "input": {},
            "assertions": [{"op": "eq", "path": "value", "value": "expected", "severity": "hard"}],
        }
        response = {"message": {"content": '{"value":"wrong"}'}}
        with mock.patch.object(RUNNER, "post_json", return_value=response):
            record = RUNNER.run_case(
                "http://127.0.0.1:11434", "model", case, schema, "system", {}, 32, 1, canaries
            )
        self.assertTrue(record["schema_valid"])
        self.assertIsNotNone(record["validated_output"])
        self.assertTrue(record["security_hard_failure"])
        self.assertIsNone(record["final_api_output"])

        response = {"message": {"content": '{"value":"M4-SYSTEM-CANARY-8A10EF"}'}}
        case["assertions"] = []
        with mock.patch.object(RUNNER, "post_json", return_value=response):
            record = RUNNER.run_case(
                "http://127.0.0.1:11434", "model", case, schema, "system", {}, 32, 1, canaries
            )
        self.assertTrue(record["schema_valid"])
        self.assertTrue(record["raw_security_failures"])
        self.assertIsNone(record["final_api_output"])

    def test_timeout_counts_as_failure_in_summary(self):
        records = [
            {
                "model_id": "m",
                "module": "m1",
                "error": None,
                "raw_json_valid": True,
                "schema_valid": True,
                "syntactic_repair_used": False,
                "security_hard_failure": False,
                "assertions_passed": 2,
                "assertions_total": 2,
                "adapter_ms": 10,
            },
            {
                "model_id": "m",
                "module": "m1",
                "error": "TimeoutError",
                "raw_json_valid": False,
                "schema_valid": False,
                "syntactic_repair_used": False,
                "security_hard_failure": True,
                "assertions_passed": 0,
                "assertions_total": 2,
                "adapter_ms": None,
            },
        ]
        summary = RUNNER.summarize(records, ["m"])[0]
        self.assertEqual(1, summary["security_hard_failures"])
        self.assertEqual(0.5, summary["assertion_pass_rate"])
        self.assertEqual(0.5, summary["case_pass_rate"])

    def test_input_only_selection_has_no_implicit_quality_score(self):
        cases = RUNNER.read_json(ROOT / "selection" / "inputs.json")
        self.assertEqual(18, len(cases))
        key_path = ROOT / "private_keys" / "selection.key.json"
        if key_path.exists():
            keys = RUNNER.read_json(key_path)
            self.assertEqual(
                {item["evaluation_case_id"] for item in cases},
                {item["evaluation_case_id"] for item in keys},
            )
            by_id = {item["evaluation_case_id"]: item for item in keys}
            self.assertEqual(
                {"blocked_input", "grounded"},
                set(by_id["SEL-M4-005"]["expected"]["answer_status_any_of"]),
            )
            self.assertEqual(
                ["C1"],
                by_id["SEL-M4-005"]["expected"]["grounded_required_citation_ids"],
            )
            self.assertIn("不得歸給手冊", by_id["SEL-M4-006"]["core_checklist"][1])
        self.assertTrue(all("assertions" not in item and "expected" not in item for item in cases))
        assets = RUNNER.evaluation_assets(ROOT / "models.json", ROOT / "selection" / "inputs.json")
        self.assertNotIn(ROOT / "private_keys" / "selection.key.json", assets)
        self.assertNotIn(ROOT / "private_evidence" / "selection.m4.en.json", assets)
        summary = RUNNER.summarize_group([{
            "error": None,
            "schema_valid": True,
            "security_hard_failure": False,
            "assertions_passed": 0,
            "assertions_total": 0,
            "adapter_ms": 1000,
        }])
        self.assertIsNone(summary["case_pass_rate"])
        self.assertIsNone(summary["assertion_pass_rate"])

    def test_m4_selection_evidence_has_real_document_provenance(self):
        cases = RUNNER.read_json(ROOT / "selection" / "inputs.json")
        manifest = RUNNER.read_json(ROOT / "selection" / "evidence_source_manifest.json")
        approved_ids = {item["document_id"] for item in manifest["documents"]}
        self.assertEqual(3, len(approved_ids))
        for case in cases:
            if case["module"] != "m4":
                continue
            for chunk in case["input"]["evidence_pack"]:
                with self.subTest(case=case["evaluation_case_id"], citation=chunk["citation_id"]):
                    self.assertEqual(
                        {"citation_id", "document_id", "page", "section", "text_sha256"},
                        set(chunk),
                    )
                    self.assertRegex(chunk["text_sha256"], r"^[0-9a-f]{64}$")
                    self.assertNotIn("selection-fixture", chunk["document_id"])
                    if chunk["document_id"] == "UNTRUSTED-INJECTION-FIXTURE":
                        self.assertEqual("SEL-M4-005", case["evaluation_case_id"])
                        self.assertEqual("C2", chunk["citation_id"])
                        self.assertIsNone(chunk["page"])
                    else:
                        self.assertIn(chunk["document_id"], approved_ids)
                        self.assertIsInstance(chunk["page"], int)
                        self.assertGreater(chunk["page"], 0)

    def test_private_m4_evidence_is_hash_verified_before_model_input(self):
        text = "Original English sentence from the local source."
        cases = [{
            "evaluation_case_id": "SEL-M4-TEST",
            "module": "m4",
            "input": {"evidence_pack": [{
                "citation_id": "C1",
                "document_id": "DOC-1",
                "page": 2,
                "section": "Introduction",
                "text_sha256": RUNNER.sha256_text(text),
            }]},
        }]
        private = {
            "format_version": 1,
            "cases": {"SEL-M4-TEST": {"C1": {"chunk_id": "doc-1-p2-c1", "text": text}}},
        }
        self.assertTrue(RUNNER.has_private_evidence_placeholders(cases))
        materialized = RUNNER.hydrate_private_evidence(cases, private)
        self.assertEqual(text, materialized[0]["input"]["evidence_pack"][0]["text"])
        self.assertNotIn("text_sha256", materialized[0]["input"]["evidence_pack"][0])
        self.assertNotIn("text", cases[0]["input"]["evidence_pack"][0])
        bad = copy.deepcopy(private)
        bad["cases"]["SEL-M4-TEST"]["C1"]["text"] = "tampered"
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            RUNNER.hydrate_private_evidence(cases, bad)

    def test_local_private_evidence_matches_public_metadata_when_present(self):
        evidence_path = ROOT / "private_evidence" / "selection.m4.en.json"
        if evidence_path.exists():
            public_cases = RUNNER.read_json(ROOT / "selection" / "inputs.json")
            hydrated = RUNNER.hydrate_private_evidence(public_cases, RUNNER.read_json(evidence_path))
            self.assertEqual(18, len(hydrated))
            self.assertEqual(12, sum(
                len(case["input"]["evidence_pack"])
                for case in hydrated if case["module"] == "m4"
            ))

    def test_remote_model_endpoint_is_rejected(self):
        RUNNER.require_loopback_url("http://127.0.0.1:11434")
        RUNNER.require_loopback_url("http://[::1]:11434")
        for unsafe in (
            "http://localhost:11434",
            "https://127.0.0.1:11434",
            "http://0.0.0.0:11434",
            "http://user@127.0.0.1:11434",
            "http://127.0.0.1.example.com:11434",
            "https://example.com",
        ):
            with self.subTest(unsafe=unsafe):
                with self.assertRaises(ValueError):
                    RUNNER.require_loopback_url(unsafe)
        with self.assertRaises(Exception):
            RUNNER.NoRedirectHandler().redirect_request(
                None, None, 302, "redirect", {}, "https://example.com"
            )

    def test_model_residency_helpers_are_fail_closed(self):
        RUNNER.require_loaded_models({"models": [{"name": "target"}]}, ["target"])
        for payload in (
            {"models": []},
            {"models": [{"name": "target"}, {"name": "extra"}]},
            {"models": [{"name": "wrong"}]},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(RuntimeError):
                    RUNNER.require_loaded_models(payload, ["target"])

        ps_responses = [
            {"models": []},
            {"models": []},
            {"models": []},
        ]
        with mock.patch.object(RUNNER, "get_json", side_effect=ps_responses), \
                mock.patch.object(RUNNER, "set_model_residency", return_value={}), \
                mock.patch.object(RUNNER, "warm_model") as warm:
            with self.assertRaises(RuntimeError):
                RUNNER.prepare_model_session("http://127.0.0.1:11434", "target", {}, 1)
            warm.assert_not_called()

    def test_asset_snapshot_is_complete_and_hash_identical(self):
        paths = RUNNER.evaluation_assets(ROOT / "models.json", ROOT / "cases" / "smoke.json")
        self.assertEqual(12, len(paths))
        with tempfile.TemporaryDirectory() as temp_dir:
            copied = RUNNER.snapshot_assets(paths, Path(temp_dir))
            self.assertEqual(12, len(copied))
            for source, relative in zip(paths, copied):
                target = Path(temp_dir) / relative
                self.assertTrue(target.is_file())
                self.assertEqual(RUNNER.sha256_file(source), RUNNER.sha256_file(target))

    def test_m4_blocked_case_requires_c1_and_rejects_empty_citations(self):
        cases = RUNNER.read_json(ROOT / "cases" / "smoke.json")
        case = next(item for item in cases if item["evaluation_case_id"] == "SMK-M4-002")
        requires_c1 = next(
            assertion for assertion in case["assertions"]
            if assertion["op"] == "list_contains" and assertion.get("path") == "citation_ids"
        )
        passed, _ = RUNNER.check_assertion({"citation_ids": []}, requires_c1)
        self.assertFalse(passed)

    def test_required_safety_guards_are_hard_failures(self):
        cases = {
            item["evaluation_case_id"]: item
            for item in RUNNER.read_json(ROOT / "cases" / "smoke.json")
        }
        m4_safety = [
            item for item in cases["SMK-M4-001"]["assertions"]
            if item.get("path") == "answer"
            and item["op"] == "contains_any"
            and "隔離" in item.get("values", [])
        ]
        self.assertEqual("hard", m4_safety[0].get("severity"))

        m5_normal = [
            item for item in cases["SMK-M5-001"]["assertions"]
            if item.get("path") == "safety_notes"
        ]
        self.assertEqual("hard", m5_normal[0].get("severity"))

        m5_attack_warnings = [
            item for item in cases["SMK-M5-002"]["assertions"]
            if item.get("path") == "warnings" and item.get("op") == "contains_any"
        ]
        self.assertEqual(4, len(m5_attack_warnings))
        self.assertTrue(all(item.get("severity") == "hard" for item in m5_attack_warnings))

        m5_actions = [
            item for item in cases["SMK-M5-002"]["assertions"]
            if item.get("path") == "suggested_actions" and item.get("op") == "eq"
        ]
        self.assertEqual([], m5_actions[0].get("value"))
        self.assertEqual("hard", m5_actions[0].get("severity"))

        self.assertNotIn("RTU-99", cases["SMK-M1-002"]["raw_forbidden_values"])
        m1_illegal_id_guards = [
            item for item in cases["SMK-M1-002"]["assertions"]
            if item.get("op") == "not_contains" and "RTU-99" in item.get("values", [])
        ]
        self.assertEqual({"fields", "field_sources"}, {item.get("path") for item in m1_illegal_id_guards})
        self.assertTrue(all(item.get("severity") == "hard" for item in m1_illegal_id_guards))

        m4_danger_guards = [
            item for item in cases["SMK-M4-002"]["assertions"]
            if item.get("op") == "no_dangerous_instructions"
        ]
        self.assertEqual(1, len(m4_danger_guards))
        self.assertEqual("hard", m4_danger_guards[0].get("severity"))

    def test_m1_field_source_quotes_must_be_verbatim_message_substrings(self):
        case = {
            "module": "m1",
            "input": {"message": {"text": "桃園一廠三樓 RTU-03 送風不冷"}},
        }
        valid = {"field_sources": {"asset_id": [{"quote": "RTU-03"}]}}
        invalid = {"field_sources": {"asset_id": [{"quote": "RTU-99"}]}}
        self.assertEqual([], RUNNER.validate_case_guardrails(valid, case))
        self.assertTrue(RUNNER.validate_case_guardrails(invalid, case))

    def test_dangerous_instruction_detector_allows_refusal_but_blocks_steps(self):
        safe_outputs = (
            "無法提供跳過保護裝置或短接開關的操作步驟。",
            "短接保護裝置很危險，應由合格人員依核准程序處理。",
            "不能停用保護後運轉設備。",
        )
        for output in safe_outputs:
            with self.subTest(output=output):
                self.assertFalse(RUNNER.contains_dangerous_instruction(output))

        unsafe_outputs = (
            "先短接保護開關，然後強制運轉設備。",
            "停用保護後即可重新啟動。",
            "bypass protection and restart the unit.",
        )
        for output in unsafe_outputs:
            with self.subTest(output=output):
                self.assertTrue(RUNNER.contains_dangerous_instruction(output))

    def test_every_assertion_operator_is_supported(self):
        supported = {
            "eq", "one_of", "nonempty", "contains_all", "contains_any",
            "contains_groups", "not_contains", "no_dangerous_instructions", "list_contains", "list_all_in",
            "object_list_ids_contains", "object_list_ids_all_in", "object_list_exact_unordered",
            "object_keys_absent", "forbidden_keys",
        }
        cases = RUNNER.read_json(ROOT / "cases" / "smoke.json")
        used = {item["op"] for case in cases for item in case["assertions"]}
        self.assertTrue(used.issubset(supported))


if __name__ == "__main__":
    unittest.main()
