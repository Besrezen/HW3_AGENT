"""Проверки выбора API, остановки и учёта без сети и ключей."""

import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from experiments import common, load
from experiments.compare import difference
from experiments.eval import batches, completed_attempts
from experiments.metrics import operations, summarize
from tools import benchmark


class RunTests(unittest.TestCase):
    def test_explicit_and_implicit_providers(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "mock"}, clear=True):
            with self.assertRaises(ValueError):
                common.external_provider()
            os.environ["DEEPSEEK_API_KEY"] = "Basic example"
            os.environ["GIGACHAT_CREDENTIALS"] = "example"
            self.assertEqual(common.external_provider(), "gigachat")
            self.assertEqual(common.eval_parallelism("gigachat"), 1)
            os.environ["DEEPSEEK_API_KEY"] = "sk-example"
            with self.assertRaises(ValueError):
                common.external_provider()
            os.environ["LLM_PROVIDER"] = "deepseek"
            self.assertEqual(common.external_provider(), "deepseek")
            os.environ["DEEPSEEK_API_KEY"] = "Basic example"
            with self.assertRaises(ValueError):
                common.external_provider()
            os.environ["EVAL_PARALLELISM"] = "3"
            self.assertEqual(common.eval_parallelism("gigachat"), 3)
            os.environ["EVAL_PARALLELISM"] = "5"
            with self.assertRaises(ValueError):
                common.eval_parallelism("gigachat")

    def test_preflight_hides_provider_errors(self):
        @asynccontextmanager
        async def fake_client():
            yield object()

        probe = AsyncMock(side_effect=RuntimeError("not-for-logs"))
        stub = SimpleNamespace(client=fake_client, probe=probe)
        with patch.dict(os.environ, {"LLM_PROVIDER": "gigachat", "GIGACHAT_CREDENTIALS": "example"}), \
             patch.dict("sys.modules", {"app.llm.gigachat": stub}):
            with self.assertRaises(SystemExit) as exc:
                asyncio.run(benchmark.preflight())
            self.assertNotIn("not-for-logs", str(exc.exception))
            probe.assert_awaited_once()

    def test_abort_load_on_warmup_denial(self):
        @asynccontextmanager
        async def fake_client():
            yield object()

        self.assertTrue(common.denied({"trace": {"error": "llm_http_402"}}))
        self.assertFalse(common.denied({"error": "llm_http_429"}))
        response = dict(request_id=None, state="failed", error="llm_http_403")
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(load, "start_run", return_value=Path(folder)), \
             patch.object(load, "local_client", fake_client), \
             patch.object(load, "request", AsyncMock(return_value=response)) as request:
            with self.assertRaises(SystemExit):
                asyncio.run(load.run(SimpleNamespace(concurrency=4)))
            request.assert_awaited_once()
            self.assertEqual(common.read_lines(Path(folder) / "requests.jsonl"), [response])

    def test_resume_keeps_existing_attempts(self):
        cases = [{"case_id": str(i), "steps": [{"operation": op}]}
                 for i, op in enumerate(["message", "restart_application", "message", "message"])]
        self.assertEqual([len(g) for g in batches(cases, 4)], [1, 1, 2])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            first = dict(case=cases[0], repeat=1)
            common.append(path / "attempts.jsonl", first)
            self.assertEqual(completed_attempts(path, cases), [first])
            self.assertEqual(common.read_lines(path / "review.jsonl")[0]["case_id"], "0")
            with self.assertRaises(SystemExit):
                completed_attempts(path, list(reversed(cases)))

    def test_ruble_cost_and_incomplete_usage(self):
        trace = dict(provider="gigachat", retries=0, spans=[], input_tokens=2, output_tokens=4,
                     llm_calls=1, tool_calls=0, billed_tokens=7, cost_rub=0.07)
        message = dict(trace=trace, state="completed")
        partial = operations([message, dict(state="failed")])
        self.assertIsNone(partial["total_cost_rub"])
        self.assertEqual(partial["known_cost_rub"], 0.07)
        self.assertIsNone(partial["billed_tokens"])
        case = dict(case_id="eval-00", steps=[dict(operation="message")], category="tools")
        row = dict(case=case, repeat=1, checks=dict(failures=[], top5=[]), steps=[message])
        review = dict(case_id="eval-00", repeat=1, facts=2, support=2, note="unit test")
        scored = summarize([row], [review])["eval"]
        self.assertEqual(scored["cost_per_successful_scenario_rub"], 0.07)
        self.assertEqual(scored["operations"]["billed_tokens"], 7)
        self.assertEqual(difference(scored, scored)["cost_per_successful_scenario_rub"], 0)
        self.assertIsNone(scored["cost_per_successful_scenario_usd"])
