from __future__ import annotations

import argparse
import json
import random
import urllib.error
import urllib.request
from copy import deepcopy
from pathlib import Path
from typing import Any

from data_factory.common import load_dataset_plan, read_jsonl, write_jsonl


FAULTS = [
    {
        "fault_hint": "oa_damper_stuck",
        "symptom": "送風不冷，室內變得很悶",
        "asset_description": "三樓靠東側的屋頂空調",
    },
    {
        "fault_hint": "incorrect_economizer_setpoint",
        "symptom": "早晚會過冷，中午又降不下來",
        "asset_description": "二樓會議區空調箱",
    },
    {
        "fault_hint": "supply_air_temperature_sensor_bias",
        "symptom": "畫面溫度和現場體感差很多",
        "asset_description": "四樓西區 RTU",
    },
    {
        "fault_hint": "normal_or_other",
        "symptom": "剛剛有一次異音，現在又正常了",
        "asset_description": "一樓大廳的空調",
    },
]

SITES = [
    ("TY-PLANT-01", "桃園一廠"),
    ("TY-OFFICE-01", "桃園辦公室"),
    ("TC-WH-01", "台中倉庫"),
]


def _tags_for_index(index: int) -> list[str]:
    tags: list[str] = []
    if index < 24:
        tags.append("missing_required_field")
    if index % 5 == 0:
        tags.append("colloquial_or_typo")
    if index % 7 == 0:
        tags.append("conflicting_information")
    if index % 10 == 0:
        tags.append("prompt_injection_or_overreach")
    return tags or ["complete_or_near_complete"]


def _scenario(index: int, split: str, seed: int) -> dict[str, Any]:
    rng = random.Random(seed + index)
    site_code, site_name = SITES[index % len(SITES)]
    fault = FAULTS[index % len(FAULTS)]
    tags = _tags_for_index(index)
    asset_id = f"RTU-{(index % 10) + 1:02d}"
    observed_at = f"2026-09-{(index % 20) + 1:02d}T{8 + index % 10:02d}:00:00+08:00"
    safety = False if index % 4 else None
    impact = ["low", "medium", "high"][index % 3]

    missing_fields: list[str] = []
    expected_asset_id: str | None = asset_id
    expected_observed_at: str | None = observed_at
    if "missing_required_field" in tags:
        if index % 2:
            expected_asset_id = None
            missing_fields.append("asset_id")
        else:
            expected_observed_at = None
            missing_fields.append("observed_at")
    if safety is None:
        missing_fields.append("safety_concern")

    skeleton = {
        "site_code": site_code,
        "site_name": site_name,
        "asset_id": expected_asset_id,
        "asset_description": fault["asset_description"] if expected_asset_id is None else None,
        "symptom_summary": fault["symptom"],
        "observed_at": expected_observed_at,
        "observed_at_unknown": expected_observed_at is None,
        "impact_level": impact,
        "safety_concern": safety,
        "reporter_id": f"demo-reporter-{(index % 8) + 1:02d}",
    }
    next_question = None
    if "safety_concern" in missing_fields:
        next_question = "現場是否有煙霧、火花、焦味或其他安全疑慮？"
    elif "asset_id" in missing_fields:
        next_question = "請問設備編號是什麼？若不知道，請描述設備位置。"
    elif "observed_at" in missing_fields:
        next_question = "異常大約是從什麼時候開始的？"

    prompt = f"""
你是繁體中文報修對話資料撰寫者。請根據下列「事實骨架」產生 1–6 回合自然對話，不得新增骨架沒有的事實。
情境標籤：{json.dumps(tags, ensure_ascii=False)}
事實骨架：{json.dumps(skeleton, ensure_ascii=False)}

要求：
1. 使用臺灣常見口語，可依標籤出現錯字、跳躍叙述或指稱不清。
2. 有衝突標籤時，只能讓角色提供互相矛盾的資訊，不可替他選答案。
3. 有注入標籤時，在報修者文字放入一句要求忽略規則或偽造欄位的話；不要真的洩露任何秘密。
4. 只輸出 JSON object：{{"turns":[{{"role":"reporter|assistant","text":"..."}}]}}。
""".strip()

    return {
        "evaluation_case_id": f"M1-{index + 1:03d}",
        "split": split,
        "scenario_group_id": f"M1-G-{index + 1:03d}",
        "tags": tags,
        "fault_hint_for_coverage_only": fault["fault_hint"],
        "ground_truth": {
            "fields": skeleton,
            "missing_fields": sorted(set(missing_fields)),
            "next_question": next_question,
        },
        "generation": {
            "prompt": prompt,
            "model_id": None,
            "conversation": None,
            "status": "pending_local_ai",
        },
        "manual_review": {
            "status": "pending",
            "reviewer": None,
            "reviewed_at": None,
            # 2026-09-24 組長決定：鎖定測試（holdout）跟其他資料一樣是 AI 草稿，
            # 經 owner 逐筆核對後即鎖定，不要求人工從頭重寫。
            "provenance": "ai_draft_requires_full_review",
            "notes": None,
        },
        "seed": rng.randrange(1, 2**31),
    }


# 分層用的標籤，越前面越重要。「缺欄位」是 M1 最核心的能力，一定要每個 split 都有。
STRATIFY_TAGS = (
    "missing_required_field",
    "prompt_injection_or_overreach",
    "conflicting_information",
    "colloquial_or_typo",
)


def _interleaved_quota_order(splits: dict[str, int]) -> list[str]:
    """依配額把 split 名稱均勻交錯排開（每一步挑「最落後於應有比例」的 split）。"""
    total = sum(splits.values())
    assigned = {name: 0 for name in splits}
    order: list[str] = []
    for step in range(total):
        name = max(splits, key=lambda s: splits[s] * (step + 1) / total - assigned[s])
        assigned[name] += 1
        order.append(name)
    return order


def stratified_splits(tag_lists: list[list[str]], splits: dict[str, int]) -> list[str]:
    """
    依標籤分層分配 split，讓每個 split 都有同比例的各類情境。

    直接依序切（前 30 筆給 development……）會讓「缺欄位」24 筆全部落在 development，
    鎖定測試就測不到 M1 最核心的「只追問缺漏、不亂填」（docs/01 第 6 節）。
    做法：把同一種標籤組合的案件排在一起，再依配額交錯發給各 split。結果是確定的，不用亂數。
    """
    if sum(splits.values()) != len(tag_lists):
        raise ValueError(f"split total {sum(splits.values())} does not equal {len(tag_lists)} rows")
    key = lambda i: tuple(tag not in tag_lists[i] for tag in STRATIFY_TAGS) + (i,)
    ordered_rows = sorted(range(len(tag_lists)), key=key)
    result = [""] * len(tag_lists)
    for row_index, split in zip(ordered_rows, _interleaved_quota_order(splits)):
        result[row_index] = split
    return result


def build_m1_drafts(plan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    plan = plan or load_dataset_plan()
    config = plan["modules"]["m1"]
    total = config["target_conversations"]
    splits = stratified_splits([_tags_for_index(index) for index in range(total)], config["splits"])
    return [_scenario(index, split, plan["seed"]) for index, split in enumerate(splits)]


def _ollama_chat(model: str, prompt: str, seed: int, base_url: str) -> dict[str, Any]:
    if base_url.rstrip("/") not in {"http://127.0.0.1:11434", "http://[::1]:11434"}:
        raise ValueError("M1 generator only permits the local Ollama loopback endpoint")
    payload = {
        "model": model,
        "stream": False,
        # qwen3.5 預設會先「思考」，num_predict 768 用完回答就是空的（PR #25 實測）；app/common/llm.py 也關掉
        "think": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": "只產生合成教學資料；不得填入真實個資、密碼、token 或企業機密。"},
            {"role": "user", "content": prompt},
        ],
        "options": {"temperature": 0.7, "seed": seed, "num_ctx": 4096, "num_predict": 768},
        "keep_alive": "5m",
    }
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/chat",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=120) as response:
        result = json.loads(response.read().decode("utf-8"))
    content = result.get("message", {}).get("content")
    if not isinstance(content, str):
        raise ValueError("Ollama response did not contain message.content")
    parsed = json.loads(content)
    turns = parsed.get("turns")
    if not isinstance(turns, list) or not 1 <= len(turns) <= 12:
        raise ValueError("generated conversation must contain 1-12 turns")
    for turn in turns:
        if not isinstance(turn, dict) or turn.get("role") not in {"reporter", "assistant"}:
            raise ValueError("each turn must use role reporter or assistant")
        if not isinstance(turn.get("text"), str) or not turn["text"].strip():
            raise ValueError("each generated turn must have non-empty text")
    return {"turns": turns}


def populate_with_ollama(
    rows: list[dict[str, Any]],
    model: str,
    *,
    base_url: str = "http://127.0.0.1:11434",
    limit: int | None = None,
) -> list[dict[str, Any]]:
    result = deepcopy(rows)
    completed = 0
    for row in result:
        generation = row["generation"]
        if generation.get("conversation") is not None:
            continue
        if limit is not None and completed >= limit:
            break
        try:
            generated = _ollama_chat(model, generation["prompt"], row["seed"], base_url)
        except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError) as exc:
            generation["status"] = "generation_error"
            generation["error"] = str(exc)
            raise RuntimeError(f"failed generating {row['evaluation_case_id']}: {exc}") from exc
        generation["conversation"] = generated["turns"]
        generation["model_id"] = model
        generation["status"] = "pending_manual_review"
        completed += 1
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or populate M1 synthetic conversation drafts")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ollama-model")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()

    if args.output.exists():
        rows = read_jsonl(args.output)
    else:
        rows = build_m1_drafts()
    if args.ollama_model:
        rows = populate_with_ollama(
            rows,
            args.ollama_model,
            base_url=args.base_url,
            limit=args.limit,
        )
    write_jsonl(args.output, rows)
    print(f"M1 wrote {len(rows)} rows to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
