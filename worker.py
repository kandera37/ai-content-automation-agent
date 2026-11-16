import asyncio
import os
from config import load_local_env as load_dotenv
from telegram import Bot

from db import is_worker_paused, open_db, touch_component
from analyzer import (
    AI_CONCURRENCY,
    analyze_unprocessed_posts,
    mark_outdated_pending_posts,
    mark_stale_processing_as_errors,
)
from time_utils import now_moscow, post_is_older_than

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = int(os.getenv("ALLOWED_TELEGRAM_USER_ID", "0"))

bot = None  # Constructed only after explicit connected-mode approval.


def clean_text(text: str | None, limit: int = 400) -> str:
    if not text:
        return ""
    text = text.replace("\n", " ").replace("\r", " ").strip()
    while "  " in text:
        text = text.replace("  ", " ")
    return text[:limit]


async def get_unsent_urgent_topics():
    db = await open_db()
    try:
        cursor = await db.execute("""
            SELECT
                p.id,
                p.text,
                a.verdict,
                a.score,
                a.urgency,
                a.angle
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            LEFT JOIN notifications n
                ON p.id = n.post_id AND n.kind = 'urgent'
            LEFT JOIN post_cluster_links pcl ON p.id = pcl.post_id
            LEFT JOIN topic_clusters tc ON pcl.cluster_id = tc.id
            WHERE p.created_at >= datetime('now', '-24 hours')
              AND a.urgency = 'urgent'
              AND a.verdict IN ('urgent', 'today')
              AND COALESCE(tc.status, 'new') NOT IN ('skipped', 'done')
              AND n.id IS NULL
            ORDER BY a.score DESC, a.id DESC
            LIMIT 10
            """)
        return await cursor.fetchall()
    finally:
        await db.close()


async def mark_sent(post_id: int, kind: str):
    db = await open_db()
    try:
        await db.execute(
            "INSERT OR IGNORE INTO notifications (post_id, kind) VALUES (?, ?)",
            (post_id, kind),
        )
        await db.commit()
    finally:
        await db.close()


async def send_urgent_topics():
    if bot is None:
        return
    rows = await get_unsent_urgent_topics()

    for row in rows:
        post_id, text, verdict, score, urgency, angle = row

        message = (
            f"🚨 Срочная тема\n"
            f"ID: {post_id}\n"
            f"Вердикт: {verdict}\n"
            f"Скор: {score}\n"
            f"Срочность: {urgency}\n\n"
            f"Тема:\n{clean_text(text, 260)}\n\n"
            f"Угол:\n{clean_text(angle, 220)}"
        )

        try:
            await bot.send_message(chat_id=ALLOWED_USER_ID, text=message)
            await mark_sent(post_id, "urgent")
        except Exception as e:
            print(f"Ошибка отправки urgent post_id={post_id}: {e}")


TRASH_RETENTION_HOURS = 24
OUTDATED_RETENTION_HOURS = 72
CLUSTER_RETENTION_HOURS = 72
PROTECTED_CLEANUP_STATUSES = {"error", "pending", "processing"}


async def _select_cleanup_candidates(db, now):
    cursor = await db.execute("""
        SELECT p.id, p.created_at, p.processing_status, a.verdict, tc.status
        FROM posts p
        LEFT JOIN analyses a ON a.post_id = p.id
        LEFT JOIN post_cluster_links pcl ON pcl.post_id = p.id
        LEFT JOIN topic_clusters tc ON tc.id = pcl.cluster_id
        WHERE NOT EXISTS (SELECT 1 FROM errors e WHERE e.post_id = p.id)
        ORDER BY p.id
        """)
    records = {}
    for (
        post_id,
        created_at,
        processing_status,
        verdict,
        cluster_status,
    ) in await cursor.fetchall():
        item = records.setdefault(
            post_id,
            {
                "created_at": created_at,
                "processing_status": processing_status,
                "verdicts": set(),
                "cluster_statuses": set(),
            },
        )
        if verdict:
            item["verdicts"].add(verdict)
        if cluster_status:
            item["cluster_statuses"].add(cluster_status)

    candidates = {"trash": [], "outdated": [], "covered": [], "done": []}
    for post_id, item in records.items():
        status = item["processing_status"]
        if status in PROTECTED_CLEANUP_STATUSES:
            continue
        if status == "outdated":
            if post_is_older_than(item["created_at"], OUTDATED_RETENTION_HOURS, now):
                candidates["outdated"].append(post_id)
            continue
        if status != "analyzed":
            continue
        cluster_statuses = item["cluster_statuses"]
        if "covered" in cluster_statuses:
            if post_is_older_than(item["created_at"], CLUSTER_RETENTION_HOURS, now):
                candidates["covered"].append(post_id)
        elif "done" in cluster_statuses:
            if post_is_older_than(item["created_at"], CLUSTER_RETENTION_HOURS, now):
                candidates["done"].append(post_id)
        elif "trash" in item["verdicts"]:
            if post_is_older_than(item["created_at"], TRASH_RETENTION_HOURS, now):
                candidates["trash"].append(post_id)
    return candidates


async def get_cleanup_candidate_counts(now=None):
    db = await open_db()
    try:
        candidates = await _select_cleanup_candidates(db, now or now_moscow())
        return {category: len(post_ids) for category, post_ids in candidates.items()}
    finally:
        await db.close()


async def _repair_cluster_best_posts(db, post_ids):
    if not post_ids:
        return
    marks = ",".join("?" for _ in post_ids)
    cursor = await db.execute(
        f"""
        SELECT DISTINCT cluster_id FROM post_cluster_links WHERE post_id IN ({marks})
        UNION
        SELECT id FROM topic_clusters WHERE best_post_id IN ({marks})
        """,
        (*post_ids, *post_ids),
    )
    cluster_ids = [row[0] for row in await cursor.fetchall()]
    for cluster_id in cluster_ids:
        cursor = await db.execute(
            f"""
            SELECT p.id, COALESCE(a.score, 0)
            FROM post_cluster_links pcl
            JOIN posts p ON p.id = pcl.post_id
            LEFT JOIN analyses a ON a.post_id = p.id
            WHERE pcl.cluster_id = ? AND p.id NOT IN ({marks})
            ORDER BY COALESCE(a.score, 0) DESC, a.id DESC, p.id DESC
            LIMIT 1
            """,
            (cluster_id, *post_ids),
        )
        best_row = await cursor.fetchone()
        if best_row:
            await db.execute(
                "UPDATE topic_clusters SET best_post_id = ?, best_score = ? WHERE id = ?",
                (best_row[0], best_row[1], cluster_id),
            )
        else:
            await db.execute(
                "UPDATE topic_clusters SET best_post_id = NULL, best_score = 0 WHERE id = ?",
                (cluster_id,),
            )


async def _delete_post_relations(db, post_ids):
    if not post_ids:
        return
    marks = ",".join("?" for _ in post_ids)
    for table in (
        "notifications",
        "feedback",
        "scripts",
        "analyses",
        "post_cluster_links",
    ):
        await db.execute(f"DELETE FROM {table} WHERE post_id IN ({marks})", post_ids)


async def _remove_orphan_post_relations(db):
    removed = {}
    for table in (
        "notifications",
        "feedback",
        "scripts",
        "analyses",
        "post_cluster_links",
    ):
        cursor = await db.execute(
            f"DELETE FROM {table} WHERE post_id NOT IN (SELECT id FROM posts)"
        )
        removed[table] = cursor.rowcount
    return removed


async def cleanup_old_data(now=None, *, inject_failure=False):
    """Atomically remove only retention-eligible posts and their relations."""
    db = await open_db()
    try:
        await db.execute("BEGIN IMMEDIATE")
        candidates = await _select_cleanup_candidates(db, now or now_moscow())
        post_ids = [post_id for ids in candidates.values() for post_id in ids]
        await _repair_cluster_best_posts(db, post_ids)
        await _delete_post_relations(db, post_ids)
        if inject_failure:
            raise RuntimeError("cleanup rollback test")
        if post_ids:
            marks = ",".join("?" for _ in post_ids)
            await db.execute(f"DELETE FROM posts WHERE id IN ({marks})", post_ids)
        orphan_relations = await _remove_orphan_post_relations(db)
        cursor = await db.execute(
            "DELETE FROM topic_clusters WHERE id NOT IN (SELECT DISTINCT cluster_id FROM post_cluster_links)"
        )
        removed_clusters = cursor.rowcount
        await db.commit()
        return {
            **{key: len(value) for key, value in candidates.items()},
            "empty_clusters": removed_clusters,
            "orphan_relations": sum(orphan_relations.values()),
        }
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def process_backlog():
    claimed_total = 0
    while True:
        if await is_worker_paused():
            print("Worker: pause requested; no new AI requests will start.")
            return claimed_total
        print("Worker: analyze batch...")
        claimed = await analyze_unprocessed_posts(limit=AI_CONCURRENCY)
        claimed_total += claimed

        if claimed == 0:
            print("Worker: backlog done.")
            return claimed_total


async def sleep_with_heartbeat(seconds: int, action: str):
    remaining = seconds
    while remaining > 0:
        await touch_component("worker", action)
        interval = min(30, remaining)
        await asyncio.sleep(interval)
        remaining -= interval


async def worker_loop():
    from config import require_network

    require_network()
    global bot
    bot = Bot(BOT_TOKEN) if BOT_TOKEN else None
    while True:
        if await is_worker_paused():
            print("Worker: AI processing is paused.")
            await touch_component("worker", "paused")
            await sleep_with_heartbeat(30, "paused")
            continue

        await touch_component("worker", "processing_queue")
        await mark_stale_processing_as_errors()
        outdated_count = await mark_outdated_pending_posts()
        print("Worker: process backlog...")
        claimed_total = await process_backlog()
        await touch_component(
            "worker",
            (
                "queue_processed"
                if claimed_total
                else "queue_outdated" if outdated_count else "queue_idle"
            ),
            success=True,
        )

        print("Worker: send urgent...")
        await send_urgent_topics()

        print("Worker: cleanup...")
        await cleanup_old_data()

        print("Worker: sleep 300 sec")
        await sleep_with_heartbeat(300, "waiting_for_queue")
