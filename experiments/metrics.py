"""Явные знаменатели и пропуски. Несуществующие измерения не приравниваются к нулю."""

from collections import Counter
from math import ceil


def ratio(flags):
    flags = list(flags)
    return dict(passed=sum(flags), total=len(flags), rate=sum(flags) / len(flags) if flags else None)


def quantiles(values):
    data = sorted(v for v in values if v is not None)
    return {"n": len(data), **{
        f"p{p}": data[ceil(len(data) * p / 100) - 1] if data else None for p in (50, 95)
    }}


def operations(rows):
    traces = [r["trace"] for r in rows if r.get("trace")]
    states = Counter(r["state"] for r in rows)
    llm = [s for t in traces for s in t["spans"] if s["name"] == "llm"]
    result = {
        "requests": len(rows),
        "traces": len(traces),
        "states": dict(states),
        "success": ratio(r["state"] == "completed" for r in rows),
        "failures": ratio(r["state"] == "failed" for r in rows),
        "cancelled": ratio(r["state"] == "cancelled" for r in rows),
        "limited": ratio(r["state"] == "limited" for r in rows),
        "retries": ratio(t["retries"] > 0 for t in traces),
        "http_429_attempts": sum(s.get("error") == "http_429" for s in llm),
        "duration_ms": quantiles(r.get("duration_ms") for r in rows),
        "ttft_ms": quantiles(r.get("ttft_ms") for r in rows),
        "llm_ttft_ms": quantiles(s.get("ttft_ms") for s in llm),
        "provider_ms": quantiles(t.get("provider_ms") for t in traces),
        "application_ms": quantiles(t["duration_ms"] - t["provider_ms"] for t in traces
                                    if "provider_ms" in t and t.get("duration_ms") is not None),
        "priced_requests": sum(t.get("cost_usd") is not None or t.get("cost_rub") is not None
                               for t in traces),
    }
    rubles = any(t.get("provider") == "gigachat" or t.get("cost_rub") is not None for t in traces)
    for currency in (["usd", "rub"] if rubles else ["usd"]):
        costs = [t["cost_" + currency] for t in traces if t.get("cost_" + currency) is not None]
        known = sum(costs) if costs else None
        total = known if len(costs) == len(rows) else None
        result["known_cost_" + currency] = known
        result["total_cost_" + currency] = total
        result["cost_per_request_" + currency] = total / len(rows) if total is not None else None
    if rubles:
        billed = [t["billed_tokens"] for t in traces if t.get("billed_tokens") is not None]
        total = sum(billed) if billed and len(billed) == len(rows) else None
        result["known_billed_tokens"] = sum(billed) if billed else None
        result["billed_tokens"] = total
        result["billed_tokens_per_request"] = total / len(rows) if total is not None else None
    for key in ("input_tokens", "output_tokens", "llm_calls", "tool_calls"):
        result[key] = sum(t[key] for t in traces)
        result[key + "_per_request"] = result[key] / len(traces) if traces else None
    return result


def reviewed_scores(reviews):
    valid, seen = {}, set()
    for review in reviews:
        key = review["case_id"], review["repeat"]
        if key in seen:
            raise ValueError(f"Дублируется оценка {key}")
        seen.add(key)
        facts, support = review["facts"], review["support"]
        if facts is None and support is None:
            continue
        if not (all(type(s) is int and s in {0, 1, 2} for s in [facts, support]) and review["note"].strip()):
            raise ValueError(f"Неполная оценка {key}, нужны два балла 0..2 и основание")
        valid[key] = (facts, support)
    return valid


def quality(rows, scores):
    results, missing, counters = {}, [], Counter()
    chats, memory, tools, actions = [], [], [], []
    for r in rows:
        case, check = r["case"], r["checks"]
        key = case["case_id"], r["repeat"]
        issues = {s.split(".", 1)[1] for s in check["failures"]}
        counters.update(issues)
        if key not in scores:
            missing.append(key)
        outcome = {"technical": not issues, "full": (not issues and scores[key] == (2, 2))
                   if key in scores else None}
        results.setdefault(key[0], {})[str(key[1])] = outcome
        if case["category"] in {"memory", "actions"}:
            group = memory if case["category"] == "memory" else actions
            group.append(outcome["full"])
        tools.append(not any(error.startswith(("tool.", "write.", "access.", "runner", "stream", "config"))
                             for error in issues))
        for step, row in zip(case["steps"], r["steps"], strict=True):
            if step["operation"] == "message":
                trace = row.get("trace", {})
                chats.append({**trace, "trace": trace, "state": row.get("state", "failed")})

    ops = operations(chats)
    outcomes = [o for pair in results.values() for o in pair.values()]
    complete = ratio(o["full"] for o in outcomes) if not missing else None
    actual_scores = [scores[(c, int(k))] for c, pair in results.items() for k in pair if (c, int(k)) in scores]
    passed = complete["passed"] if complete else 0
    result = {
        "technical": ratio(o["technical"] for o in outcomes),
        "reviewed": len(actual_scores),
        "full": complete,
        "facts": ratio(f == 2 for f, _ in actual_scores),
        "support": ratio(s == 2 for _, s in actual_scores),
        "top5": ratio(hit for r in rows for hit in r["checks"]["top5"]),
        "tools": ratio(tools),
        "memory_full": ratio(memory) if None not in memory else None,
        "actions_full": ratio(actions) if None not in actions else None,
        "failure_counts": dict(counters),
        "attempts": results,
        "changed_between_repeats": [c for c, pair in results.items()
                                    if pair.get("1") != pair.get("2")],
        "operations": ops,
    }
    for currency in ("usd", "rub"):
        if "total_cost_" + currency in ops:
            cost = ops["total_cost_" + currency]
            result["cost_per_successful_scenario_" + currency] = (
                cost / passed if passed and cost is not None else None
            )
    return result


def summarize(rows, reviews=()):
    scores = reviewed_scores(reviews)
    splits = sorted({r["case"]["case_id"].split("-")[0] for r in rows})
    return {s: quality([r for r in rows if r["case"]["case_id"].startswith(s + "-")], scores)
            for s in splits}
