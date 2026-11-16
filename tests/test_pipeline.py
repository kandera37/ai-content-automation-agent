import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
import analyzer
import bot
import db
import worker
from demo import FixtureLLM, run_demo, fixture_result
from telegram_watcher import save_post


async def query(sql, args=()):
    c = await db.open_db()
    try:
        return await (await c.execute(sql, args)).fetchall()
    finally:
        await c.close()


async def add(index, stamp=None):
    return await save_post(
        "synthetic",
        index,
        f"[SYN-001] Synthetic unique content item number {index}, with sufficient detail.",
        (stamp or datetime.now(timezone.utc)).isoformat(),
    )


async def test_end_to_end_and_restart(tmp_path):
    first = await run_demo(tmp_path / "run")
    assert first["statuses"] == {"analyzed": 5, "error": 2, "outdated": 1}
    assert first["analyses"] == 5 and first["fixture_http_calls_this_run"] == 6
    assert first["max_parallel_fixture_calls"] == 3 and first["integrity"] == "ok"
    assert first["worker_paused"] and first["network_calls"] == 0
    second = await run_demo(tmp_path / "run")
    assert (
        second["fixture_http_calls_this_run"] == 0 and second["inserted_this_run"] == 0
    )
    assert second["analyses"] == 5 and second["errors"] == 2
    assert (
        len(json.loads((tmp_path / "run/outbox.json").read_text(encoding="utf-8"))) == 5
    )


async def test_identity_dedup(database):
    assert await add(1)
    assert not await add(1)
    assert await query("SELECT COUNT(*) FROM posts") == [(1,)]


async def test_atomic_claims(database):
    for i in range(1, 7):
        await add(i)
    results = await asyncio.gather(
        analyzer.claim_pending_posts(3), analyzer.claim_pending_posts(3)
    )
    ids = [r[0] for _, rows in results for r in rows]
    assert len(ids) == len(set(ids)) == 6
    assert not (await analyzer.claim_pending_posts(3))[1]


@pytest.mark.parametrize(
    "age,claimed", [(23 + 59 / 60, True), (24, True), (24 + 1 / 60, False)]
)
async def test_outdated_boundaries(database, age, claimed):
    now = datetime.now(timezone.utc)
    # Keep exact seconds: source timestamps are second-resolution.
    now = now.replace(microsecond=0)
    await add(1, now - timedelta(hours=age))
    _, rows = await analyzer.claim_pending_posts(3, now=now)
    assert bool(rows) == claimed
    if not claimed:
        assert await query("SELECT processing_status,analyzed FROM posts") == [
            ("outdated", 0)
        ]
        assert await query("SELECT COUNT(*) FROM errors") == [(0,)]


async def test_pause_during_requests_and_heartbeat(database, monkeypatch):
    for i in range(1, 7):
        await add(i)

    async def no_clone(*a):
        return False

    monkeypatch.setattr(analyzer, "try_clone_existing_cluster_analysis", no_clone)
    adapter = FixtureLLM()
    monkeypatch.setattr(analyzer, "requests", adapter)
    monkeypatch.setattr(analyzer, "API_KEY", "fixture-not-secret")
    monkeypatch.setattr(analyzer, "BASE_URL", "https://example.invalid/v1")
    monkeypatch.setattr(analyzer, "MODEL_NAME", "fixture")
    beats = []
    original_touch = analyzer.touch_component

    async def touch(*args, **kwargs):
        beats.append(args)
        await original_touch(*args, **kwargs)

    monkeypatch.setattr(analyzer, "touch_component", touch)

    async def wave(**kwargs):
        return await analyzer.analyze_unprocessed_posts(heartbeat_interval_seconds=0.02)

    monkeypatch.setattr(worker, "analyze_unprocessed_posts", wave)
    await db.set_worker_paused(False)
    task = asyncio.create_task(worker.process_backlog())
    for _ in range(100):
        if len(adapter.calls) >= 3:
            break
        await asyncio.sleep(0.01)
    await db.set_worker_paused(True)
    await task
    assert len(adapter.calls) == 3 and adapter.peak == 3 and len(beats) >= 2
    assert dict(
        await query("SELECT processing_status,COUNT(*) FROM posts GROUP BY 1")
    ) == {"analyzed": 3, "pending": 3}
    await db.init_db()
    assert await db.is_worker_paused()


async def test_no_automatic_retry_after_uncertain_completion(database):
    await add(1)
    c = await db.open_db()
    try:
        await c.execute(
            "UPDATE posts SET processing_status='processing',processing_started_at=datetime('now','-20 minutes')"
        )
        await c.commit()
    finally:
        await c.close()
    assert await analyzer.mark_stale_processing_as_errors() == 1
    await db.init_db()
    assert not (await analyzer.claim_pending_posts(3))[1]
    assert await query("SELECT processing_status FROM posts") == [("error",)]
    assert await query("SELECT COUNT(*) FROM errors") == [(1,)]


async def test_owner_access_and_command_registration(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_USER_ID", 42)
    assert bot.is_allowed(SimpleNamespace(effective_user=SimpleNamespace(id=42)))
    assert not bot.is_allowed(SimpleNamespace(effective_user=SimpleNamespace(id=43)))
    assert not bot.is_allowed(SimpleNamespace(effective_user=None))
    monkeypatch.setenv("APP_MODE", "connected")
    monkeypatch.setenv("ALLOW_NETWORK", "1")
    monkeypatch.setattr(bot, "BOT_TOKEN", "42:" + ("testfixture" * 4))
    app = bot.build_bot()
    registered = {
        cmd for h in app.handlers[0] if hasattr(h, "commands") for cmd in h.commands
    }
    assert {
        "next",
        "show",
        "health",
        "queue",
        "sources",
        "today",
        "errors",
        "error",
        "worker_on",
        "worker_off",
        "worker_status",
    } <= registered
    assert len(app.job_queue.jobs()) == 1


async def test_cleanup_rollback_and_relations(database):
    old = datetime.now(timezone.utc) - timedelta(hours=25)
    await add(1, old)
    value = analyzer.validate_analysis_result_v2(
        fixture_result("trash", 10, "Синтетический пример.", "Не подходит.")
    )
    await analyzer.save_analysis_result(1, "Synthetic item", value)
    c = await db.open_db()
    try:
        await c.execute("INSERT INTO feedback(post_id,action) VALUES(1,'test')")
        await c.execute("INSERT INTO notifications(post_id,kind) VALUES(1,'test')")
        await c.commit()
    finally:
        await c.close()
    with pytest.raises(RuntimeError):
        await worker.cleanup_old_data(inject_failure=True)
    assert await query("SELECT COUNT(*) FROM posts") == [(1,)]
    assert await query("SELECT COUNT(*) FROM analyses") == [(1,)]
    result = await worker.cleanup_old_data()
    assert result["trash"] == 1
    for table in [
        "posts",
        "analyses",
        "feedback",
        "notifications",
        "post_cluster_links",
        "topic_clusters",
    ]:
        assert await query("SELECT COUNT(*) FROM " + table) == [(0,)]


async def test_errors_and_pending_protected(database):
    old = datetime.now(timezone.utc) - timedelta(days=10)
    for i in [1, 2]:
        await add(i, old)
    await analyzer.record_analysis_error(
        post_id=1, source="synthetic", error_type="http_error", message="test"
    )
    await worker.cleanup_old_data()
    assert await query("SELECT COUNT(*) FROM posts") == [(2,)]
