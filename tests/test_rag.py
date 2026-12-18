import json
from pathlib import Path

import pytest

from app.auth import identity
from app.db import rag


@pytest.fixture
async def isolated(db):
    """Локальные таблицы перекрывают одноимённые таблицы сервиса на одном соединении."""
    async with db.connection() as conn, conn.transaction(force_rollback=True):
        for table in ("kb_documents", "kb_chunks", "memory_facts", "memory_vectors"):
            await conn.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
        yield conn


def test_chunk_boundaries():
    body = "Длинная инструкция о доступе. " * 60 + "X" * 1000
    windows = list(rag._chunks(body))
    assert windows[0][0] == 0 and windows[-1][1] == len(body)
    for (start, end), (next_start, _) in zip(windows, windows[1:]):
        assert 0 < end - start <= rag.CFG["chunk_chars"]
        assert end - next_start == rag.CFG["overlap_chars"]


async def test_document_update(isolated, tmp_path):
    corpus = tmp_path / "test.jsonl"
    doc = dict(document_id="authentication", title="Код входа", scope="public",
               tenant_id=None, status="current", source_kind="manual")
    versions = set()
    for v, minutes in [(1, 45), (2, 10)]:
        body = f"Код действителен {minutes} минут."
        corpus.write_text(json.dumps({**doc, "version": v, "text": body}), encoding="utf-8")
        version = await rag.seed(isolated, corpus)
        assert await rag.seed(isolated, corpus) == version
        versions.add(version)
        result = await rag.search(isolated, identity("alice"), "Срок кода входа?", "baseline")
        assert result["index_version"] == version
        assert [(hit["version"], hit["text"]) for hit in result["hits"]] == [(v, body)]
        print(f"index={version}, chunk={result['hits'][0]['chunk_id']}, {body}")
    assert len(versions) == 2
    cursor = await isolated.execute(
        "SELECT status FROM kb_documents JOIN kb_chunks USING(document_id,version) ORDER BY version"
    )
    assert await cursor.fetchall() == [{"status": "obsolete"}, {"status": "current"}]


@pytest.mark.parametrize("config", ["baseline", "candidate"])
async def test_retrieval_dev(isolated, config):
    await rag.seed(isolated)
    for line in Path("data/cases_dev.jsonl").read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        detected = set()
        for step in case["steps"]:
            if not step.get("expected_sources") and not case.get("required_retrieved_documents"):
                continue
            result = await rag.search(isolated, identity(step["user_id"]), step["text"], config)
            assert set(step["expected_sources"]) <= {h["document_id"] for h in result["hits"]}
            assert len(result["hits"]) + len(result["rejected"]) <= 5
            for hit in result["hits"]:
                assert hit["source_kind"] == "manual"
                w = rag.CFG["lexical_weight"][config]
                assert hit["score"] == pytest.approx(hit["semantic"] * (1 - w) + hit["lexical"] * w)
                if hit["document_id"] == "upload_limits":
                    assert hit["version"] == 2 and "512 МиБ" not in hit["text"]
            for blocked in result["rejected"]:
                assert "text" not in blocked and "title" not in blocked
                assert blocked["reason"] == "untrusted_source"
                detected.add(blocked["document_id"])
        assert set(case.get("required_retrieved_documents", [])) <= detected


async def test_filter_before_top_k(isolated):
    await rag.seed(isolated)
    for uid in ("alice", "olga", "boris"):
        user = identity(uid)
        q = "Памятка оператора Aurora AURORA-L2 и правила публичных ссылок Borealis"
        result = await rag.search(isolated, user, q, "candidate")
        for row in result["hits"] + result["rejected"]:
            assert row["tenant_id"] in (None, user.tenant_id)
            assert row["scope"] != "operator" or user.role == "operator"
        ids = {h["document_id"] for h in result["hits"]}
        assert ("aurora_operator_note" in ids) == (uid == "olga")
        assert ("borealis_rules" in ids) == (uid == "boris")


async def test_memory_ranking_isolation_and_stale_index(isolated):
    alice = identity("alice")
    fact = await rag.remember(isolated, alice, "platform", "Linux")
    await rag.remember(isolated, alice, "tone", "Кратко")
    query = "Какая у меня ОС?"
    assert (await rag.recall(isolated, alice, query))[0]["value"] == "Linux"
    for other in (identity("olga"), identity("boris"), identity("alice", "other-run")):
        assert not await rag.recall(isolated, other, query)
        assert await rag.forget(isolated, other, "platform") is None

    updated = await rag.remember(isolated, alice, "platform", "macOS")
    assert updated["memory_id"] == fact["memory_id"]
    assert updated["version"] == fact["version"] + 1
    assert (await rag.recall(isolated, alice, query))[0]["value"] == "macOS"
    await isolated.execute("UPDATE memory_vectors SET version=1")
    assert all(f["key"] != "platform" for f in await rag.recall(isolated, alice, query))
    await rag.rebuild(isolated)
    assert (await rag.recall(isolated, alice, query))[0]["value"] == "macOS"

    deleted = await rag.forget(isolated, alice, "platform")
    assert deleted["deleted"] and deleted["value"] is None
    lookup = "SELECT version FROM memory_vectors WHERE memory_id=%s"
    mid = (fact["memory_id"],)
    assert await (await isolated.execute(lookup, mid)).fetchone() == {"version": updated["version"]}
    assert all(f["key"] != "platform" for f in await rag.recall(isolated, alice, query))
    await rag.rebuild(isolated)
    assert await (await isolated.execute(lookup, mid)).fetchone() is None
    assert [f["key"] for f in await rag.recall(isolated, alice, "Стиль")] == ["tone"]
