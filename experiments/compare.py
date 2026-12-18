"""Парное сравнение двух завершённых прогонов, включая ручные оценки."""

import argparse
import json
from pathlib import Path

from .common import read_lines, write_json
from .metrics import summarize


def read_run(path):
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    rows = read_lines(path / "attempts.jsonl")
    reviews = read_lines(path / "review.jsonl")
    keys = [(c, i) for i in range(1, manifest["repetitions"] + 1) for c in manifest["cases"]]
    if [(r["case"]["case_id"], r["repeat"]) for r in rows] != keys:
        raise ValueError(f"{path} содержит неполный прогон")
    if sorted((r["case_id"], r["repeat"]) for r in reviews) != sorted(keys):
        raise ValueError(f"{path} содержит неверную разметку")
    if any("config" in s for r in rows for s in r["checks"]["failures"]):
        raise ValueError(f"{path} содержит запросы без подтверждённой версии")
    versions = {(t["provider"], t["model"]) for r in rows for s in r["steps"]
                if (t := s.get("trace")) and t.get("llm_calls")}
    if len(versions) != 1 or next(iter(versions))[0] != manifest["provider"]:
        raise ValueError(f"{path} содержит несовместимые версии моделей")
    manifest["model"] = next(iter(versions))[1]
    return manifest, summarize(rows, reviews)


def difference(left, right):
    delta = {}
    for key in ("technical", "full", "top5", "facts", "support", "tools", "memory_full", "actions_full"):
        a, b = left[key], right[key]
        delta[key] = b["rate"] - a["rate"] if a and b and a["total"] == b["total"] and a["total"] else None
    for key in ("duration_ms", "ttft_ms"):
        a = left["operations"][key]["p95"]
        b = right["operations"][key]["p95"]
        delta["p95_" + key] = b - a if None not in [a, b] else None
    for currency in ("usd", "rub"):
        key = "cost_per_successful_scenario_" + currency
        if key in left or key in right:
            a, b = left.get(key), right.get(key)
            delta[key] = b - a if None not in [a, b] else None
    delta["changed_attempts"] = [
        [case_id, repeat] for case_id, pair in left["attempts"].items()
        for repeat, score in pair.items() if score != right["attempts"][case_id][repeat]
    ]
    return delta


def compare(baseline, candidate, out):
    left, first = read_run(baseline)
    right, second = read_run(candidate)
    if (left["config"], right["config"]) != ("baseline", "candidate"):
        raise ValueError("Укажите каталоги в порядке baseline, candidate")
    for field in ("provider", "model", "sha256", "suite", "repetitions", "cases", "parallelism"):
        if left[field] != right[field]:
            raise ValueError(f"Несопоставимые прогоны, отличается {field}")
    delta = {s: difference(first[s], second[s]) for s in first}
    write_json(out, {"provider": left["provider"], "model": left["model"],
                     "runs": [baseline.name, candidate.name], "baseline": first, "candidate": second,
                     "candidate_minus_baseline": delta})
    print(out, json.dumps(delta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    compare(args.baseline, args.candidate, args.out or args.candidate / "comparison.json")
