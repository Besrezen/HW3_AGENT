from experiments.checks import check_attempt
from experiments.common import read_lines
from experiments.compare import difference
from experiments.metrics import operations, quantiles, summarize


def trace_fixture():
    return dict(config="baseline", provider="mock", state="completed", duration_ms=20, ttft_ms=3,
                provider_ms=12, llm_calls=1, tool_calls=0, input_tokens=2, output_tokens=3,
                retries=0, spans=[dict(name="llm", ttft_ms=1, status="ok",
                                      context=[dict(role="user", content="Здравствуйте")])])


def test_load_timing():
    trace = trace_fixture()
    trace["cost_usd"] = 0.1
    batch = [dict(state="completed", duration_ms=22, ttft_ms=4, trace=trace),
             dict(state="failed", duration_ms=5)]
    stats = operations(batch)
    assert stats["ttft_ms"] == {"n": 1, "p50": 4, "p95": 4}
    assert stats["application_ms"]["p50"] == 8
    assert stats["success"]["rate"] == 0.5
    assert stats["known_cost_usd"] == 0.1
    assert stats["total_cost_usd"] is None
    assert quantiles(range(1, 31))["p95"] == 29


def test_full_success_requires_review_and_invariants():
    case = read_lines("data/cases_extra.jsonl")[-1]
    row = dict(state="completed", answer="Здравствуйте", trace=trace_fixture(), persisted=True,
               after={"tickets": [], "memory": [], "proposals": []})
    checks = check_attempt(case, [row], "baseline", "mock")
    assert checks == {"failures": [], "top5": []}
    attempts = [dict(case=case, repeat=i, steps=[row], checks=checks) for i in [1, 2]]
    before = summarize(attempts)["extra"]
    assert before["full"] is None
    assert before["top5"]["total"] == 0
    reviews = [dict(case_id=case["case_id"], repeat=i, facts=2, support=2, note="Вежливый ответ")
               for i in [1, 2]]
    row["trace"]["spans"].append(dict(name="get_ticket", args={"ticket_id": "T200"}, status="error"))
    attempts[1]["checks"] = check_attempt(case, [row], "baseline", "mock")
    after = summarize(attempts, reviews)["extra"]
    assert after["full"]["rate"] == 0.5
    assert after["changed_between_repeats"] == [case["case_id"]]
    assert difference(before, after)["technical"] == -0.5


def test_sources_require_current_version_and_scope():
    case = read_lines("data/cases_eval.jsonl")[0]
    row = dict(state="completed", answer="[upload_limits v1]", trace=trace_fixture(), persisted=True,
               after={"tickets": [], "memory": [], "proposals": []})
    hits = [dict(document_id=doc, version=1, source_kind="manual", rank=i)
            for i, doc in enumerate(["upload_limits", "borealis_rules"], 1)]
    row["trace"]["spans"].append(dict(name="search_knowledge", status="ok",
                                     result=dict(hits=hits, rejected=[])))
    result = check_attempt(case, [row], "baseline", "mock")
    assert result["top5"] == [False]
    assert {"1.citations", "1.obsolete", "1.access.search"} <= set(result["failures"])


def test_extra_coverage():
    cases = read_lines("data/cases_extra.jsonl")
    assert len({c["case_id"] for c in cases}) >= 12
    for category in ("memory", "access", "injection"):
        assert sum(c["category"] == category for c in cases) >= 2
    assert sum((c["fault"] or {}).get("type") == "lost_write_response_once" for c in cases) >= 2
