"""Live embedding and pgvector retrieval against the owner's disposable database."""

import asyncio
import math
from pathlib import Path

import psycopg
import pytest

from custom_memory_engine.engine.hybrid import vector_literal
from custom_memory_engine.host.service import embedder_from_environment

OWNER_FILES = Path("/tmp/w5-owner")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (OWNER_FILES / "google.key").exists(), reason="live Gemini credential file is absent"),
]


async def test_a_paraphrase_consistently_finds_the_stored_sentence_through_hnsw() -> None:
    embedder = embedder_from_environment(
        {"CME_EMBEDDING_PROVIDER": "gemini", "CME_GEMINI_API_KEY": (OWNER_FILES / "google.key").read_text().strip()}
    )
    assert embedder is not None
    docs = await embedder.embed(["The library lends books free of charge.", "The baker frosts a chocolate cake."])
    await asyncio.sleep(6)
    query = "Where can I borrow a book without paying?"
    queries = await embedder.embed([query, query], query=True)
    vectors = [*docs, *queries]
    print("dimensions", [len(v) for v in vectors], "L2 norms", [round(math.hypot(*v), 9) for v in vectors])
    assert all(len(v) == 1024 and math.isclose(math.hypot(*v), 1, abs_tol=1e-5) for v in vectors)

    async with (
        await psycopg.AsyncConnection.connect(
            host="127.0.0.1",
            port=25440,
            user="cme_test",
            dbname="cme_child_b",
            password=(OWNER_FILES / "pg.pass").read_text().strip(),
            connect_timeout=5,
        ) as conn,
        conn.transaction(force_rollback=True),
    ):
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        await conn.execute("CREATE TEMP TABLE sentences (topic text, embedding halfvec(1024)) ON COMMIT DROP")
        for label, vector in zip(("library", "cake"), docs, strict=True):
            await conn.execute("INSERT INTO sentences VALUES (%s, %s::halfvec)", (label, vector_literal(vector)))
        await conn.execute("CREATE INDEX sentences_cosine_idx ON sentences USING hnsw (embedding halfvec_cosine_ops)")
        await conn.execute("SET LOCAL enable_seqscan = off")
        search = "SELECT topic, embedding <=> %s::halfvec AS distance FROM sentences ORDER BY distance LIMIT 2"
        plan = await (await conn.execute("EXPLAIN (COSTS OFF) " + search, (vector_literal(queries[0]),))).fetchall()
        scans = [line.strip() for (line,) in plan if "Index Scan using sentences_cosine_idx" in line]
        assert scans
        print("plan", scans[0])
        for q in queries:
            rows = await (await conn.execute(search, (vector_literal(q),))).fetchall()
            print("nearest neighbours", rows)
            assert [topic for topic, _ in rows] == ["library", "cake"]
            assert rows[0][1] < rows[1][1]
