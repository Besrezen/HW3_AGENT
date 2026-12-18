"""Reproduce the semantic comparison and audit of the recorded pair without API calls."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from experiments.common import read_lines, write_json
from experiments.compare import difference, read_run
from experiments.metrics import reviewed_scores, summarize
from tools.review import show

ROOT = Path("reports/judge")
RUNS = {
    "baseline": Path("reports/results/gigachat-baseline-all-20261217T195935Z-8c329f"),
    "candidate": Path("reports/results/gigachat-candidate-all-20261217T200245Z-515848"),
}
SAMPLE = ["eval-01", "eval-02", "eval-13", "eval-18", "eval-22", "extra-05", "extra-07", "extra-10"]


def audit_case(attempt, rating, entry):
    """Keep the saved transcript visible and the two ratings collapsible in Markdown."""
    transcript = StringIO()
    with redirect_stdout(transcript):
        show(attempt)
    if not entry or entry["facts"] is None:
        recorded = "Оценка не введена."
    else:
        recorded = f'Введено {entry["facts"]} / {entry["support"]}. {entry["note"]}'
    return [f'### {rating["case_id"]} · {attempt["case"]["title"]}', "",
            "```text", transcript.getvalue().strip(), "```", "",
            "<details><summary>Показать баллы и обоснования</summary>", "",
            f'Судья {rating["facts"]} / {rating["support"]}. {rating["note"]}', "",
            recorded, "", "</details>", ""]


def main():
    ratings = [row for topic in ("questions", "dialogues", "extra")
               for row in read_lines(ROOT / f"{topic}.jsonl")]
    if {r["config"] for r in ratings} != RUNS.keys():
        raise ValueError("Unexpected configuration")
    report = {"judge": "GPT-6 (Codex)", "runs": [p.name for p in RUNS.values()]}
    audit = ["# Сверка оценок · первая попытка восьми сценариев для каждой версии", "",
             "В разметке от 18.12.2026 использовались подсказки Codex. "
             "Сначала проверьте ответы и действия по [рубрике](../../docs/experiments.md), "
             "затем раскройте баллы под каждой попыткой. Первое число означает полноту фактов, "
             "второе — обоснованность. [Итоги сверки](human_check.json).", "",
             "В терминале команда под заголовком версии позволяет уточнить оценки. "
             "Введите `d` для просмотра документов и снимков БД, Enter оставит запись без изменений. "
             "Для замены введите два балла от 0 до 2 и пояснение. Изменения сохраняются в review.jsonl. "
             "После выхода команда `python -m tools.judge_report` обновит эту страницу и сводку.", ""]
    checks = []
    for version, path in RUNS.items():
        manifest, _ = read_run(path)
        if manifest["config"] != version or manifest["provider"] != "gigachat":
            raise ValueError(path)
        rows = read_lines(path / "attempts.jsonl")
        reviews = [r for r in ratings if r["config"] == version]
        scores = reviewed_scores(reviews)
        if scores.keys() != {(r["case"]["case_id"], r["repeat"]) for r in rows}:
            raise ValueError("Incomplete scores")
        report[version] = summarize(rows, reviews)
        # Metrics count a set of error codes. Keep their order stable across Python processes.
        for split in report[version].values():
            split["failure_counts"] = dict(sorted(split["failure_counts"].items()))
        entries = read_lines(path / "review.jsonl")
        human = reviewed_scores(entries)
        attempts = {(r["case"]["case_id"], r["repeat"]): r for r in rows}
        entered = {(r["case_id"], r["repeat"]): r for r in entries}
        judged = {(r["case_id"], r["repeat"]): r for r in reviews}
        for (case_id, repeat), values in human.items():
            ref = scores[case_id, repeat]
            failures = attempts[case_id, repeat]["checks"]["failures"]
            checks.append(dict(config=version, case_id=case_id, repeat=repeat,
                               judge=ref, human=values, agrees=ref == values,
                               technical_pass=not failures, technical_failures=failures,
                               judge_full_marks=ref == (2, 2)))
        args = " ".join("--case-id " + case for case in SAMPLE)
        audit.extend([f"## {version}", "", f"[Полные ответы, инструменты и состояния](../results/{path.name}/attempts.jsonl)",
                      "", "```sh", f"python -m tools.review {path.as_posix()} --repeat 1 {args}", "```", ""])
        for case_id in SAMPLE:
            key = case_id, 1
            audit.extend(audit_case(attempts[key], judged[key], entered[key]))
    report["candidate_minus_baseline"] = {
        s: difference(report["baseline"][s], report["candidate"][s]) for s in ("eval", "extra")
    }
    write_json(ROOT / "comparison.json", report)
    write_json(ROOT / "human_check.json", {
        "reviewed": len(checks), "agreed": sum(c["agrees"] for c in checks),
        "method": "Initial 16 entries on 2026-12-18 used Codex suggestions for scores and rationale.",
        "technical_pass_below_full_marks": sum(c["technical_pass"] and not c["judge_full_marks"] for c in checks),
        "technical_fail_full_marks": sum(not c["technical_pass"] and c["judge_full_marks"] for c in checks),
        "checks": checks,
    })
    (ROOT / "audit.md").write_text("\n".join(audit), encoding="utf-8")
    print(f"{len(ratings)} judge ratings, {len(checks)} recorded reviews, "
          f"{sum(c['agrees'] for c in checks)} matching score pairs")


if __name__ == "__main__":
    main()
