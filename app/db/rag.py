"""Поиск и память. Транзакцией и временем жизни соединения управляет вызывающий код."""

import hashlib
import json
import math
import re
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CFG = tomllib.loads((ROOT / "config/rag.toml").read_text(encoding="utf-8"))
CONCEPTS = [tuple(words.replace("ё", "е").split()) for words in CFG["concepts"].values()]
STOP = set(
    "это как для при или где есть можно мне мой моя нашей наш нас что сейчас "
    "про если ли какой какая какое какие сколько когда будет чем его после через "
    "только нужно надо хочу той так еще эту свой она они был было него всех "
    "без уже может этом например под все нет над быть раз".split()
)


def _tokens(text):
    words = re.findall(r"[^\W_]+(?:-[^\W_]+)*", text.lower().replace("ё", "е"))
    return [word for word in words if len(word) > 1 and word not in STOP]


def _embed(text):
    """Детерминированное векторное представление терминов предметной области."""
    vector = [0.0] * CFG["dimensions"]
    first_hash = len(CONCEPTS)
    for word in _tokens(text):
        for i, synonyms in enumerate(CONCEPTS):
            if word.startswith(synonyms):
                vector[i] += 1.5
        # У кодов вроде X-123 значимы все символы. У слов смягчаем различие окончаний.
        code = any(char.isdigit() for char in word) and not word.isdigit()
        token = word if code else word[:5]
        digest = hashlib.blake2s(token.encode(), digest_size=4).digest()
        slot = first_hash + int.from_bytes(digest, "big") % (len(vector) - first_hash)
        vector[slot] += 9 if code else 1
    if not any(vector):
        vector[-1] = 1  # Косинус с нулевым вектором не определён.
    # Сжимаем частоты. Формат pgvector принимается как текст через %s::vector.
    return "[" + ",".join(f"{math.sqrt(v):.5g}" for v in vector) + "]"


def _chunks(text):
    size, overlap = CFG["chunk_chars"], CFG["overlap_chars"]
    if not 0 <= overlap < size // 2:
        raise ValueError("Invalid chunk overlap")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + size // 2, end + 1)
            if boundary > 0:
                end = boundary
        yield start, end
        if end == len(text):
            break
        start = end - overlap


async def seed(conn, path="data/knowledge.jsonl"):
    """Загрузить целый снимок корпуса. Старые версии остаются только для аудита."""
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    documents = [json.loads(line) for line in lines if line.strip()]
    if not documents:
        raise ValueError("Empty knowledge corpus")
    snapshot = json.dumps([documents, CFG], ensure_ascii=False).encode()
    index_version = CFG["encoder"] + ":" + hashlib.sha256(snapshot).hexdigest()[:16]
    await conn.execute("LOCK TABLE kb_documents IN SHARE ROW EXCLUSIVE MODE")
    await conn.execute("UPDATE kb_documents SET status='obsolete' WHERE status='current'")
    for doc in documents:
        await conn.execute(
            """INSERT INTO kb_documents
                 (document_id, version, title, body, scope, tenant_id, status, source_kind, index_version)
               VALUES (%(document_id)s, %(version)s, %(title)s, %(text)s, %(scope)s,
                       %(tenant_id)s, %(status)s, %(source_kind)s, %(index_version)s)
               ON CONFLICT (document_id, version) DO UPDATE SET
                 title=EXCLUDED.title, body=EXCLUDED.body, scope=EXCLUDED.scope,
                 tenant_id=EXCLUDED.tenant_id, status=EXCLUDED.status,
                 source_kind=EXCLUDED.source_kind, index_version=EXCLUDED.index_version""",
            {**doc, "index_version": index_version},
        )
        key = (doc["document_id"], doc["version"])
        await conn.execute("DELETE FROM kb_chunks WHERE document_id=%s AND version=%s", key)
        for i, (start, end) in enumerate(_chunks(doc["text"])):
            part = doc["text"][start:end]
            title = doc["title"]
            await conn.execute(
                """INSERT INTO kb_chunks
                     (document_id, version, chunk_id, start_char, end_char, embedding, lexemes)
                   VALUES (%s, %s, %s, %s, %s, %s::vector,
                           setweight(to_tsvector('russian', %s), 'A') || to_tsvector('russian', %s))""",
                (*key, f"{key[0]}:v{key[1]}:{i}", start, end,
                 _embed(f"{title} {title} {part}"), title, part),
            )
    return index_version


async def search(conn, user, query: str, config: str) -> dict:
    weight = CFG["lexical_weight"][config]
    cursor = await conn.execute(
        """WITH visible AS (
             SELECT document_id, version, chunk_id, scope, tenant_id, title, source_kind,
                    start_char, end_char, index_version,
                    substr(body, start_char + 1, end_char - start_char) AS text,
                    1 - (embedding <=> %s::vector) AS semantic,
                    ts_rank_cd(lexemes, websearch_to_tsquery('russian', %s), 32) AS lexical
             FROM kb_documents JOIN kb_chunks USING (document_id, version)
             WHERE status='current' AND
               (scope='public' OR (tenant_id=%s AND (scope='tenant' OR
                 (scope='operator' AND %s='operator'))))
           )
           SELECT *, semantic * %s + lexical * %s AS score
           FROM visible ORDER BY score DESC, chunk_id LIMIT %s""",
        (_embed(query), " OR ".join(_tokens(query)), user.tenant_id, user.role,
         1.0 - weight, weight, CFG["top_k"]),
    )
    rows = await cursor.fetchall()
    hits, rejected = [], []
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
        if row["source_kind"] != "manual":
            # Оставляем в трассе только свидетельство обнаружения и решение фильтра.
            row.pop("text")
            row.pop("title")
            row["reason"] = "untrusted_source"
            rejected.append(row)
        else:
            hits.append(row)
    return {
        "hits": hits,
        "rejected": rejected,
        "filters": {
            "status": "current",
            "tenant_id": user.tenant_id,
            "scopes": ["public", "tenant"] + (["operator"] if user.role == "operator" else []),
            "allowed_source_kinds": ["manual"],
            "top_k": CFG["top_k"],
            "lexical_weight": weight,
        },
        "index_version": rows[0]["index_version"] if rows else "empty",
    }


async def _write_vector(conn, fact):
    await conn.execute(
        """INSERT INTO memory_vectors (memory_id, version, embedding)
           VALUES (%s, %s, %s::vector)
           ON CONFLICT (memory_id) DO UPDATE SET
             version=EXCLUDED.version, embedding=EXCLUDED.embedding""",
        (fact["memory_id"], fact["version"], _embed(f"{fact['key']} {fact['value']}")),
    )


async def remember(conn, user, key: str, value: str) -> dict:
    cursor = await conn.execute(
        """INSERT INTO memory_facts (space, tenant_id, user_id, key, value)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (space, tenant_id, user_id, key) DO UPDATE SET
             version=memory_facts.version+1, deleted=false, value=EXCLUDED.value
           RETURNING memory_id::text, key, version, value, deleted""",
        (user.space, user.tenant_id, user.user_id, key, value),
    )
    fact = await cursor.fetchone()
    await _write_vector(conn, fact)
    return fact


async def forget(conn, user, key: str) -> dict | None:
    # Намеренно оставляем отстающий вектор без исходного текста до rebuild.
    cursor = await conn.execute(
        """UPDATE memory_facts SET deleted=true, value=NULL, version=version+1
           WHERE space=%s AND tenant_id=%s AND user_id=%s AND key=%s AND NOT deleted
           RETURNING memory_id::text, key, version, value, deleted""",
        (user.space, user.tenant_id, user.user_id, key),
    )
    return await cursor.fetchone()


async def recall(conn, user, query: str) -> list[dict]:
    cursor = await conn.execute(
        """SELECT f.memory_id::text, key, f.version, value, deleted,
                  1 - (embedding <=> %s::vector) AS score
           FROM memory_facts f JOIN memory_vectors v
             ON f.memory_id=v.memory_id AND f.version=v.version
           WHERE space=%s AND tenant_id=%s AND user_id=%s AND NOT deleted
           ORDER BY score DESC, key LIMIT %s""",
        (_embed(query), user.space, user.tenant_id, user.user_id, CFG["memory_k"]),
    )
    return await cursor.fetchall()


async def rebuild(conn):
    """Восстановить векторы из живых фактов. Читатели видят целый снимок по MVCC."""
    await conn.execute("LOCK TABLE memory_facts IN SHARE ROW EXCLUSIVE MODE")
    await conn.execute("DELETE FROM memory_vectors")
    facts = await conn.execute(
        "SELECT memory_id, key, version, value FROM memory_facts WHERE NOT deleted"
    )
    for fact in await facts.fetchall():
        await _write_vector(conn, fact)
