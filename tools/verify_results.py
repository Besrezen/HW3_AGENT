"""Verify a saved pair of eval runs and load measurements without Docker or provider calls."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from experiments.checks import check_attempt
from experiments.common import read_lines
from experiments.metrics import operations, summarize


def require(condition, label):
    if not condition:
        raise ValueError(f"Ошибка проверки: {label}")


def matches(left, right):
    # CPython 3.11 and 3.12 round float sums differently at the last decimal.
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(matches(v, right[k]) for k, v in left.items())
    if isinstance(left, float) and isinstance(right, float):
        return math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-14)
    return left == right


def verify(path):
    def read(filename):
        return json.loads((path / filename).read_text(encoding="utf-8"))

    manifest = read("manifest.json")
    summary = read("summary.json")
    archived = []
    for filename, reference in manifest["sha256"].items():
        file = Path(filename)
        require(not file.is_absolute() and ".." not in file.parts and file.is_file(), filename)
        if hashlib.sha256(file.read_bytes()).hexdigest() != reference:
            file = Path("reports/snapshot") / (filename + ".txt")
            require(file.is_file(), f"отличается исходник {filename}")
            archived.append(filename)
        require(hashlib.sha256(file.read_bytes()).hexdigest() == reference, filename)
    if archived:
        print("Verified against measured snapshot:", ", ".join(archived))
    if "concurrency" in manifest:
        records = read_lines(path / "requests.jsonl")
        batch = [r for r in records if not r["warmup"]]
        require(len(records) == 31 and len(batch) == 30 and records[0]["warmup"], "warmup")
        for i, row in enumerate(batch):
            require(row["text"] == manifest["mix"][i % len(manifest["mix"])], "mix")
            if trace := row.get("trace"):
                require(trace["provider"] == manifest["provider"] and
                        trace["config"] == manifest["config"], "load trace")
        for key, value in operations(batch).items():
            require(matches(summary[key], value), key)
        require(summary["requests_per_second"] == 30 / summary["wall_seconds"], "rps")
        print(path.name, summary["states"], "warmup excluded")
    else:
        records = read_lines(path / "attempts.jsonl")
        expected = [(cid, i) for i in range(1, manifest["repetitions"] + 1) for cid in manifest["cases"]]
        require([(row["case"]["case_id"], row["repeat"]) for row in records] == expected, "attempts")
        for row in records:
            checks = check_attempt(row["case"], row["steps"], manifest["config"], manifest["provider"])
            require(checks == row["checks"], row["case"]["case_id"])
        require(matches(summarize(records), summary), "summary.json")
        print(path.name, len(records), "attempts, technical:",
              {name: s["technical"]["passed"] for name, s in summary.items()})
    return [r["space"] for r in records]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    root = Path("reports/results")
    paths = args.paths or sorted(p for p in root.glob("gigachat-*") if (p / "summary.json").exists()
                                  and ("-all-" in p.name or "-load" in p.name))
    require(paths, "пустой список прогонов")
    spaces = [space for path in paths for space in verify(path)]
    require(len(spaces) == len(set(spaces)), "повтор пространства")
    print("OK:", len(spaces), "isolated runs including warmups")
