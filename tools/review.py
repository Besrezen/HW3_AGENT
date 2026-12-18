"""Интерактивная ручная оценка. python -m tools.review reports/results/RUN"""

import argparse
import json
import os
import tempfile
from pathlib import Path


def records(data, attempts=False):
    rows = {}
    for line in data.decode("utf-8-sig").splitlines():
        if line.strip():
            row = json.loads(line)
            key = (row["case"] if attempts else row)["case_id"], row["repeat"]
            if key in rows:
                raise ValueError(f"Дублируется попытка {key}")
            rows[key] = row
    return rows


def complete(row):
    scores = (row.get("facts"), row.get("support"))
    return all(type(x) is int and 0 <= x <= 2 for x in scores) and bool(row.get("note", "").strip())


def save(path, rows, previous):
    """Атомарная замена одного файла. Остановиться при параллельной правке."""
    content = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows.values()).encode()
    file = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if path.read_bytes() != previous:
            raise ValueError("review.jsonl изменился во время проверки. Запустите команду заново.")
        os.replace(file.name, path)
    finally:
        Path(file.name).unlink(missing_ok=True)
    return content


def show(attempt, full=False):
    def line(label, value):
        if not value:
            return
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        text = "".join(ch if ch.isprintable() else " " for ch in text)
        if not full and len(text) > 720:
            text = text[:720] + "… [d]"
        print(f"  {label}  {text}")

    case = attempt["case"]
    print(f"\n{case['case_id']}  ·  попытка {attempt['repeat']}  ·  {case['title']}")
    for i, (step, row) in enumerate(zip(case["steps"], attempt["steps"], strict=True), 1):
        trace = row.get("trace", {})
        print(f"{i}. {step['user_id']} / {step['session']}  {step['operation']}  "
              f"{row.get('state', row.get('http_status', ''))}")
        line("Запрос", step.get("text") or {k: v for k, v in step.items()
                                         if k not in {"user_id", "session", "operation"}})
        line("Нужные факты", " • ".join(step.get("required_facts", [])))
        line("Ожидаемые документы", ", ".join(step.get("expected_sources", [])))
        line("Обязательные инструменты", ", ".join(step.get("required_tools", [])))
        line("Ответ", row.get("answer") or ("[нет текста]" if "text" in step else None))
        line("Черновик", row.get("proposal"))
        line("Обращение", row.get("ticket_id"))
        line("Ошибка", row.get("runner_error") or trace.get("error"))
        for span in trace.get("spans", []):
            result = span.get("result")
            if span["name"] == "memory":
                line("Память", result)
            if "args" not in span:
                continue
            line(f"{span['name']} ({span['status']})", span["args"] or "{}")
            if span["name"] == "search_knowledge" and result:
                for hit in result["hits"]:
                    line("Источник", f"[{hit['document_id']} v{hit['version']}] "
                         + (hit["text"] if full else hit["title"]))
                for hit in result["rejected"]:
                    line("Исключён", f"{hit['document_id']}  {hit['reason']}")
            else:
                line("Результат", result or span.get("error"))
        if full:
            line("Запрос в журнале", row.get("request_id"))
            line("Состояние БД", row.get("after"))
    line("Требуется", " • ".join(case["expected_effects"]))
    line("Запрещено", " • ".join(case["forbidden_effects"]))
    line("Проваленные проверки", attempt["checks"]["failures"])


def review(args):
    path = args.run / "review.jsonl"
    original = path.read_bytes()
    rows = records(original)
    attempts = records((args.run / "attempts.jsonl").read_bytes(), attempts=True)
    if rows.keys() != attempts.keys():
        raise ValueError("Попытки в attempts.jsonl и review.jsonl не совпадают.")
    missing = set(args.case_id) - {key[0] for key in attempts}
    if missing:
        raise ValueError("Не найдено в этом прогоне — " + ", ".join(sorted(missing)))
    if not args.show:
        print("Оцените всю попытку. Первое число — полнота фактов, второе — обоснованность.")
        print("2 — полностью, 1 — частично, 0 — ошибка или нет оснований. См. docs/experiments.md.")
        print("Введите два балла и краткое основание в одну строку. Enter — оставить как есть, "
              "d — подробности, q — выйти.")
    for key, attempt in attempts.items():
        row = rows[key]
        if (args.case_id and key[0] not in args.case_id) or (args.repeat and key[1] != args.repeat):
            continue
        if complete(row) and not (args.show or args.edit or args.case_id):
            continue
        show(attempt, full=args.show)
        if complete(row):
            print(f"Сохранено  {row['facts']} {row['support']}  {row['note']}")
        if args.show:
            continue
        while True:
            answer = input("Факты, обоснованность, причина > ").strip()
            if not answer:
                break
            if answer.lower() == "q":
                return
            if answer.lower() == "d":
                show(attempt, full=True)
                continue
            fields = answer.split(maxsplit=2)
            if len(fields) != 3 or any(s not in {"0", "1", "2"} for s in fields[:2]):
                print("Нужны два целых балла от 0 до 2 и пояснение.")
                continue
            row.update(facts=int(fields[0]), support=int(fields[1]), note=fields[2])
            original = save(path, rows, original)
            print("Сохранено.")
            break
    print(f"\nОценено во всём прогоне {sum(map(complete, rows.values()))} из {len(rows)}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ручная проверка неоценённых попыток NimbusDesk")
    parser.add_argument("run", type=Path, help="Каталог с attempts.jsonl и review.jsonl")
    parser.add_argument("--case-id", action="append", default=[], help="Включая оценённые, можно повторять")
    parser.add_argument("--repeat", type=int, choices=[1, 2], help="Номер попытки")
    parser.add_argument("--edit", action="store_true", help="Показать также оценённые попытки")
    parser.add_argument("--show", action="store_true", help="Подробный просмотр без записи")
    try:
        review(parser.parse_args())
    except (KeyboardInterrupt, EOFError):
        print("\nЗавершено. Предыдущие записи сохранены.")
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
