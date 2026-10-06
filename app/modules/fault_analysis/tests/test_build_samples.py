"""build_samples：Golden Case 定稿後不可再重新產生（docs/06 第 9 節；組長 10/7）。"""

import json

import pytest


def test_build_samples_refuses_final_golden_case(tmp_path):
    """golden_case.json 定稿（status=final）後，build_samples 直接擋下（組長 10/7）。"""
    from app.modules.fault_analysis.pipeline import build_samples

    final = tmp_path / "golden_case.json"
    final.write_text(json.dumps({"status": "final"}), encoding="utf-8")
    with pytest.raises(SystemExit, match="已定稿"):
        build_samples.ensure_golden_case_not_final(final)
    final.write_text(json.dumps({"status": "draft"}), encoding="utf-8")
    build_samples.ensure_golden_case_not_final(final)            # 草稿可以照常產生
