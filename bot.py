import os
import html
import asyncio
import tempfile
from datetime import datetime, timedelta, timezone, time
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

from config import load_local_env as load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    CallbackQueryHandler,
    TypeHandler,
)

from db import is_worker_paused, open_db, set_worker_paused, touch_component
from analyzer import AI_CONCURRENCY
from writer import generate_script_with_api
from memory import mark_cluster_status_by_post, get_cluster_posts

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = int(os.getenv("ALLOWED_TELEGRAM_USER_ID", "0"))
MOSCOW_TZ = ZoneInfo(__import__("config").APP_TIMEZONE)


def clean_text(text: str | None, limit: int = 1000) -> str:
    if not text:
        return ""
    text = text.replace("\n", " ").replace("\r", " ").strip()
    while "  " in text:
        text = text.replace("  ", " ")
    return text[:limit]


def esc(text: str | None, limit: int = 1000) -> str:
    return html.escape(clean_text(text, limit))


def is_allowed(update: Update) -> bool:
    user = update.effective_user
    user_id = user.id if user else None
    allowed = bool(ALLOWED_USER_ID > 0 and user and user_id == ALLOWED_USER_ID)
    if allowed:
        print(f"access_granted user_id={user_id}")
    else:
        print(f"access_denied user_id={user_id}")
    return allowed


async def diagnostic_update_logger(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Local smoke-test telemetry: record command metadata, never message bodies."""
    message = update.effective_message
    text = getattr(message, "text", None) or ""
    command = (
        text.split(maxsplit=1)[0][:64] if text.startswith("/") else "<non-command>"
    )
    user = update.effective_user
    user_id = user.id if user else None
    print(
        f"update_received update_id={update.update_id} user_id={user_id} command={command}"
    )


async def deny_access(update: Update):
    if update.message:
        await update.message.reply_text("Тебе сюда нельзя 🙂")
    elif update.callback_query:
        await update.callback_query.answer("Тебе сюда нельзя 🙂", show_alert=True)


def hours_ago_sql(hours: int) -> str:
    now_moscow = datetime.now(MOSCOW_TZ)
    cutoff = now_moscow - timedelta(hours=hours)
    return cutoff.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


def has_script(row) -> bool:
    if not row:
        return False
    draft_script = row[11]
    return bool(draft_script and str(draft_script).strip())


def build_cluster_context(rows) -> str:
    if not rows:
        return ""

    parts = []
    for row in rows:
        post_id, text, score, urgency, angle, reason = row
        parts.append(
            f"[POST {post_id}] score={score}, urgency={urgency}\n"
            f"TEXT: {clean_text(text, 500)}\n"
            f"ANGLE: {clean_text(angle, 200)}\n"
            f"REASON: {clean_text(reason, 200)}"
        )
    return "\n\n".join(parts)


TOPIC_SELECT = """
    p.id,
    p.text,
    p.created_at,
    a.verdict,
    a.score,
    a.urgency,
    a.angle,
    a.reason,
    s.hook_1,
    s.hook_2,
    s.hook_3,
    s.draft_script,
    COALESCE(tc.status, 'new') AS cluster_status,
    COALESCE(sl.label, p.source) AS source_label,
    a.summary,
    a.key_point,
    a.news_strength,
    a.absurdity,
    a.field_significance,
    a.confidence,
    a.prompt_version
"""


def format_topic_datetime(value) -> str:
    if not value:
        return ""
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
        # Watcher stores legacy timestamps as Moscow wall time without an offset.
        # Offset-aware values retain their original timezone before conversion.
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=MOSCOW_TZ)
        moment = parsed.astimezone(MOSCOW_TZ)
    except ValueError:
        return esc(raw, 40)
    today = datetime.now(MOSCOW_TZ).date()
    if moment.date() == today:
        return f"сегодня {moment:%H:%M}"
    return moment.strftime("%d.%m %H:%M")


def topic_heading(post_id, verdict) -> tuple[str, str]:
    headings = {
        "trash": ("🗑", "не брать", "Почему не подходит"),
        "maybe": ("🤔", "можно рассмотреть", "Что мешает теме быть сильнее"),
        "today": ("🔥", "стоит брать сегодня", "Почему стоит брать"),
        "urgent": ("🚨", "срочно", "Почему это срочно"),
    }
    icon, label, reason_title = headings.get(
        verdict, ("📰", "на рассмотрении", "Почему это важно")
    )
    return f"{icon} <b>Тема #{post_id} · {label}</b>", reason_title


def format_source_label(value) -> str:
    raw = clean_text(str(value or ""), 160)
    if not raw:
        return ""
    if raw.startswith("@") or raw.lstrip("-").isdigit():
        return esc(raw, 160)
    if raw.replace("_", "").isalnum():
        return esc(f"@{raw}", 160)
    return esc(raw, 160)


def format_topic(row) -> str:
    if not row:
        return "Ничего не найдено."

    (
        post_id,
        text,
        created_at,
        verdict,
        _score,
        _urgency,
        _angle,
        reason,
        _hook_1,
        _hook_2,
        _hook_3,
        _draft_script,
        _cluster_status,
        source,
        summary,
        key_point,
        news_strength,
        absurdity,
        field_significance,
        confidence,
        prompt_version,
    ) = row
    heading, reason_title = topic_heading(post_id, verdict)
    metadata = [
        part
        for part in (format_source_label(source), format_topic_datetime(created_at))
        if part
    ]
    blocks = [heading]
    if metadata:
        blocks.append(" · ".join(metadata))
    if summary:
        blocks.append(f"<b>Суть</b>\n{esc(summary, 700)}")
    if reason:
        blocks.append(f"<b>{reason_title}</b>\n{esc(reason, 700)}")
    if key_point:
        blocks.append(f"<b>Ключевой момент</b>\n{esc(key_point, 500)}")
    if prompt_version == "analysis_v2":
        metrics = []
        for label, value in (
            ("Сила", news_strength),
            ("Безумность", absurdity),
            ("Значимость", field_significance),
            ("Уверенность", confidence),
        ):
            if value is not None:
                metrics.append(f"{label}: {int(value)}/100")
        if metrics:
            blocks.append("\n".join(metrics))
    if text:
        blocks.append(
            f"<b>Оригинал</b>\n<blockquote expandable>{esc(text, 1200)}</blockquote>"
        )
    return "\n\n".join(blocks)


def format_trash_list(rows) -> str:
    if not rows:
        return "🗑 Trash пуст."

    parts = ["🗑 Trash-темы:\n"]
    for row in rows:
        post_id, score, urgency, text = row
        parts.append(
            f"ID {post_id} | скор {score} | {urgency}\n" f"{clean_text(text, 140)}\n"
        )
    return "\n".join(parts)


def split_long_text(text: str, limit: int = 3500) -> list[str]:
    if len(text) <= limit:
        return [text]

    parts = []
    current = ""

    for block in text.split("\n\n"):
        candidate = block if not current else current + "\n\n" + block
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = block

    if current:
        parts.append(current)

    return parts


def build_nav_row(prefix: str, offset: int):
    buttons = []
    if offset > 0:
        buttons.append(
            InlineKeyboardButton("⏮️", callback_data=f"{prefix}_prev:{offset - 1}")
        )
    buttons.append(
        InlineKeyboardButton("⏭️", callback_data=f"{prefix}_next:{offset + 1}")
    )
    return buttons


def build_next_keyboard(
    post_id: int, offset: int, script_exists: bool
) -> InlineKeyboardMarkup:
    write_label = "🔁 Переписать сценарий" if script_exists else "✍️ Написать сценарий"

    keyboard = [
        [
            InlineKeyboardButton(
                "✅ Оставляем", callback_data=f"save:{post_id}:{offset}"
            ),
            InlineKeyboardButton("❌ Скип", callback_data=f"skip:{post_id}:{offset}"),
        ],
        [
            InlineKeyboardButton(
                write_label, callback_data=f"write_new:{post_id}:{offset}"
            ),
        ],
        build_nav_row("next", offset),
    ]
    return InlineKeyboardMarkup(keyboard)


def build_picked_keyboard(
    post_id: int, offset: int, script_exists: bool
) -> InlineKeyboardMarkup:
    write_label = "🔁 Переписать сценарий" if script_exists else "✍️ Написать сценарий"

    keyboard = [
        [
            InlineKeyboardButton("🎬 Снято", callback_data=f"done:{post_id}:{offset}"),
            InlineKeyboardButton(
                "❌ Скип", callback_data=f"picked_skip:{post_id}:{offset}"
            ),
        ],
        [
            InlineKeyboardButton(
                write_label, callback_data=f"write_picked:{post_id}:{offset}"
            ),
        ],
        build_nav_row("picked", offset),
    ]
    return InlineKeyboardMarkup(keyboard)


def build_show_keyboard(
    post_id: int, cluster_status: str | None, script_exists: bool
) -> InlineKeyboardMarkup | None:
    status = cluster_status or "new"
    write_label = "🔁 Переписать сценарий" if script_exists else "✍️ Написать сценарий"

    if status == "new":
        keyboard = [
            [
                InlineKeyboardButton(
                    "✅ Оставляем", callback_data=f"show_save:{post_id}"
                ),
                InlineKeyboardButton("❌ Скип", callback_data=f"show_skip:{post_id}"),
            ],
            [
                InlineKeyboardButton(
                    write_label, callback_data=f"show_write:{post_id}"
                ),
            ],
        ]
        return InlineKeyboardMarkup(keyboard)

    if status == "covered":
        keyboard = [
            [
                InlineKeyboardButton("🎬 Снято", callback_data=f"show_done:{post_id}"),
                InlineKeyboardButton("❌ Скип", callback_data=f"show_skip:{post_id}"),
            ],
            [
                InlineKeyboardButton(
                    write_label, callback_data=f"show_write:{post_id}"
                ),
            ],
        ]
        return InlineKeyboardMarkup(keyboard)

    keyboard = [
        [
            InlineKeyboardButton(write_label, callback_data=f"show_write:{post_id}"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


async def get_ranked_topic(offset: int = 0):
    cutoff_24h = hours_ago_sql(24)

    db = await open_db()
    try:
        cursor = await db.execute(
            f"""
            SELECT {TOPIC_SELECT}
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            LEFT JOIN scripts s ON p.id = s.post_id
            LEFT JOIN post_cluster_links pcl ON p.id = pcl.post_id
            LEFT JOIN topic_clusters tc ON pcl.cluster_id = tc.id
            LEFT JOIN source_labels sl ON sl.source = p.source
            WHERE p.created_at >= ?
              AND a.verdict IN ('maybe', 'today', 'urgent')
              AND COALESCE(tc.status, 'new') NOT IN ('skipped', 'covered', 'done')
            ORDER BY
                CASE a.verdict
                    WHEN 'urgent' THEN 0
                    WHEN 'today' THEN 1
                    WHEN 'maybe' THEN 2
                    ELSE 3
                END,
                a.score DESC,
                a.id DESC
            LIMIT 1 OFFSET ?
            """,
            (cutoff_24h, offset),
        )
        return await cursor.fetchone()
    finally:
        await db.close()


async def get_picked_topic(offset: int = 0):
    cutoff_72h = hours_ago_sql(72)

    db = await open_db()
    try:
        cursor = await db.execute(
            f"""
            SELECT {TOPIC_SELECT}
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            LEFT JOIN scripts s ON p.id = s.post_id
            LEFT JOIN post_cluster_links pcl ON p.id = pcl.post_id
            LEFT JOIN topic_clusters tc ON pcl.cluster_id = tc.id
            LEFT JOIN source_labels sl ON sl.source = p.source
            WHERE p.created_at >= ?
              AND COALESCE(tc.status, 'new') = 'covered'
            ORDER BY a.score DESC, a.id DESC
            LIMIT 1 OFFSET ?
            """,
            (cutoff_72h, offset),
        )
        return await cursor.fetchone()
    finally:
        await db.close()


async def get_topic_by_id(post_id: int):
    db = await open_db()
    try:
        cursor = await db.execute(
            f"""
            SELECT {TOPIC_SELECT}
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            LEFT JOIN scripts s ON p.id = s.post_id
            LEFT JOIN post_cluster_links pcl ON p.id = pcl.post_id
            LEFT JOIN topic_clusters tc ON pcl.cluster_id = tc.id
            LEFT JOIN source_labels sl ON sl.source = p.source
            WHERE p.id = ?
            LIMIT 1
            """,
            (post_id,),
        )
        return await cursor.fetchone()
    finally:
        await db.close()


async def get_topic_for_script(post_id: int):
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT
                p.id,
                p.text,
                a.angle,
                a.reason
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            WHERE p.id = ?
            LIMIT 1
            """,
            (post_id,),
        )
        return await cursor.fetchone()
    finally:
        await db.close()


async def save_script_result(post_id: int, result: dict):
    db = await open_db()
    try:
        await db.execute("DELETE FROM scripts WHERE post_id = ?", (post_id,))
        await db.execute(
            """
            INSERT INTO scripts (
                post_id, hook_1, hook_2, hook_3, draft_script, risk, why_it_fits
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                post_id,
                result.get("hook_1", ""),
                result.get("hook_2", ""),
                result.get("hook_3", ""),
                result.get("draft_script", ""),
                result.get("risk", ""),
                result.get("why_it_fits", ""),
            ),
        )
        await db.commit()
    finally:
        await db.close()


async def save_feedback(post_id: int, action: str, reason: str = ""):
    db = await open_db()
    try:
        await db.execute(
            "INSERT INTO feedback (post_id, action, reason) VALUES (?, ?, ?)",
            (post_id, action, reason),
        )
        await db.commit()
    finally:
        await db.close()


async def get_trash_topics(limit: int = 50):
    cutoff_24h = hours_ago_sql(24)

    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT
                p.id,
                a.score,
                a.urgency,
                p.text
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            LEFT JOIN post_cluster_links pcl ON p.id = pcl.post_id
            LEFT JOIN topic_clusters tc ON pcl.cluster_id = tc.id
            WHERE p.created_at >= ?
              AND a.verdict = 'trash'
              AND COALESCE(tc.status, 'new') NOT IN ('skipped', 'done')
            ORDER BY a.score DESC, a.id DESC
            LIMIT ?
            """,
            (cutoff_24h, limit),
        )
        return await cursor.fetchall()
    finally:
        await db.close()


async def get_digest_picked_topics(limit: int = 3):
    cutoff_72h = hours_ago_sql(72)

    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT
                p.id,
                p.text,
                a.score,
                a.urgency,
                COALESCE(s.hook_1, ''),
                COALESCE(s.draft_script, '')
            FROM posts p
            JOIN analyses a ON p.id = a.post_id
            LEFT JOIN scripts s ON p.id = s.post_id
            LEFT JOIN post_cluster_links pcl ON p.id = pcl.post_id
            LEFT JOIN topic_clusters tc ON pcl.cluster_id = tc.id
            WHERE p.created_at >= ?
              AND COALESCE(tc.status, 'new') = 'covered'
            ORDER BY a.score DESC, a.id DESC
            LIMIT ?
            """,
            (cutoff_72h, limit),
        )
        return await cursor.fetchall()
    finally:
        await db.close()


async def daily_digest_job(context: ContextTypes.DEFAULT_TYPE):
    rows = await get_digest_picked_topics(limit=3)

    if not rows:
        await context.bot.send_message(
            chat_id=ALLOWED_USER_ID, text="Сегодня выбранных тем пока нет."
        )
        return

    parts = ["🌙 Топ 3 выбранных тем:\n"]

    for i, row in enumerate(rows, start=1):
        post_id, text, score, urgency, hook_1, draft_script = row
        hook_text = hook_1 if hook_1 else "Сценарий ещё не написан."
        parts.append(
            f"{i}. ID {post_id} | скор {score} | {urgency}\n"
            f"{clean_text(text, 180)}\n"
            f"Хук: {clean_text(hook_text, 120)}\n"
        )

    await context.bot.send_message(chat_id=ALLOWED_USER_ID, text="\n\n".join(parts))


async def send_next_message(target, row, offset: int):
    if not row:
        if hasattr(target, "reply_text"):
            await target.reply_text("Ничего не найдено.")
        else:
            await target.edit_message_text("Ничего не найдено.")
        return

    text = format_topic(row)
    reply_markup = build_next_keyboard(row[0], offset, has_script(row))

    if hasattr(target, "reply_text"):
        await target.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await target.edit_message_text(
            text, parse_mode="HTML", reply_markup=reply_markup
        )


async def send_picked_message(target, row, offset: int):
    if not row:
        if hasattr(target, "reply_text"):
            await target.reply_text("Ничего не найдено.")
        else:
            await target.edit_message_text("Ничего не найдено.")
        return

    text = format_topic(row)
    reply_markup = build_picked_keyboard(row[0], offset, has_script(row))

    if hasattr(target, "reply_text"):
        await target.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await target.edit_message_text(
            text, parse_mode="HTML", reply_markup=reply_markup
        )


async def send_show_message(target, row):
    if not row:
        if hasattr(target, "reply_text"):
            await target.reply_text("Ничего не найдено.")
        else:
            await target.edit_message_text("Ничего не найдено.")
        return

    text = format_topic(row)
    reply_markup = build_show_keyboard(row[0], row[12], has_script(row))

    if hasattr(target, "reply_text"):
        await target.reply_text(text, parse_mode="HTML", reply_markup=reply_markup)
    else:
        await target.edit_message_text(
            text, parse_mode="HTML", reply_markup=reply_markup
        )


def age_text(value: str | None, value_timezone=timezone.utc) -> str:
    if not value:
        return "нет данных"
    try:
        moment = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=value_timezone
        )
    except (TypeError, ValueError):
        return "нет данных"
    seconds = max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))
    if seconds < 60:
        return "только что"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} мин назад"
    hours = minutes // 60
    return f"{hours} ч назад"


def component_indicator(row) -> str:
    if not row or not row[1]:
        return "🔴"
    try:
        seen = datetime.strptime(row[1], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        success = (
            datetime.strptime(row[2], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            if row[2]
            else None
        )
    except (TypeError, ValueError):
        return "🔴"
    now = datetime.now(timezone.utc)
    if (now - seen).total_seconds() > 180:
        return "🔴"
    if not success or (now - success).total_seconds() > 900:
        return "🟡"
    return "🟢"


async def get_control_snapshot():
    db = await open_db()
    try:
        components_cursor = await db.execute("""
            SELECT component, last_seen_at, last_success_at, current_action
            FROM component_state
            """)
        components = {row[0]: row for row in await components_cursor.fetchall()}
        paused_cursor = await db.execute(
            "SELECT value FROM runtime_settings WHERE key = 'worker_paused'"
        )
        paused_row = await paused_cursor.fetchone()
        queue_cursor = await db.execute(
            "SELECT COUNT(*), MIN(created_at) FROM posts WHERE processing_status = 'pending'"
        )
        queue_count, oldest_pending = await queue_cursor.fetchone()
        processing_cursor = await db.execute("""
            SELECT COUNT(*), MIN(id) FROM posts
            WHERE processing_status = 'processing'
            """)
        processing_row = await processing_cursor.fetchone()
        analysis_cursor = await db.execute(
            "SELECT MAX(processing_finished_at) FROM posts WHERE processing_status = 'analyzed'"
        )
        last_analysis = (await analysis_cursor.fetchone())[0]
        errors_cursor = await db.execute(
            "SELECT COUNT(*) FROM errors WHERE resolved_at IS NULL"
        )
        errors_count = (await errors_cursor.fetchone())[0]
        quick_check = await (await db.execute("PRAGMA quick_check")).fetchone()
        return {
            "components": components,
            "paused": bool(paused_row and paused_row[0] == "1"),
            "queue_count": queue_count,
            "oldest_pending": oldest_pending,
            "processing_count": processing_row[0] if processing_row else 0,
            "processing_post_id": (
                processing_row[1]
                if processing_row and processing_row[1] is not None
                else None
            ),
            "last_analysis": last_analysis,
            "errors_count": errors_count,
            "database_ok": bool(quick_check and quick_check[0] == "ok"),
        }
    finally:
        await db.close()


async def health_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    print(f"handler_entered command=/health user_id={user.id if user else None}")
    if not is_allowed(update):
        await deny_access(update)
        return
    print("health_db_snapshot_started")
    await touch_component("bot", "health_command", success=True)
    data = await get_control_snapshot()
    print("health_db_snapshot_finished")
    watcher = data["components"].get("watcher")
    worker = data["components"].get("worker")
    bot_state = data["components"].get("bot")
    worker_mode = "обработка на паузе" if data["paused"] else "обработка включена"
    database = "OK" if data["database_ok"] else "ошибка"
    indicators = [
        component_indicator(watcher),
        component_indicator(worker),
        component_indicator(bot_state),
    ]
    overall = (
        "🟢"
        if data["database_ok"] and all(item == "🟢" for item in indicators)
        else "🟡"
    )
    print("health_reply_started")
    try:
        await update.message.reply_text(
            f"{overall} AI Content Agent работает\n\n"
            f"Watcher: {component_indicator(watcher)} работает · последнее получение {age_text(watcher[2] if watcher else None)}\n"
            f"Worker: {component_indicator(worker)} работает · {worker_mode}\n"
            f"Bot: {component_indicator(bot_state)} работает\n"
            f"База: {database}\n"
            f"Очередь: {data['queue_count']}\n"
            f"Ошибки: {data['errors_count']}"
        )
    except Exception as exc:
        print(f"health_reply_failed type={type(exc).__name__}")
        raise
    print("health_reply_sent")


async def queue_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await touch_component("bot", "queue_command", success=True)
    data = await get_control_snapshot()
    processing = (
        f"post {data['processing_post_id']}"
        if data["processing_post_id"] is not None
        else "нет"
    )
    await update.message.reply_text(
        f"Очередь: {data['queue_count']}\n"
        f"Обрабатывается: {processing}\n"
        f"Самый старый: {age_text(data['oldest_pending'], MOSCOW_TZ)}\n"
        f"Последний анализ: {age_text(data['last_analysis'])}\n"
        f"Worker: {'выключен' if data['paused'] else 'включён'}"
    )


async def sources_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await touch_component("bot", "sources_command", success=True)
    day_start = (
        datetime.now(MOSCOW_TZ)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .replace(tzinfo=None)
        .strftime("%Y-%m-%d %H:%M:%S")
    )
    db = await open_db()
    try:
        total = (
            await (
                await db.execute("SELECT COUNT(DISTINCT source) FROM posts")
            ).fetchone()
        )[0]
        rows = await (
            await db.execute(
                """
            SELECT COALESCE(sl.label, p.source), COUNT(*)
            FROM posts p
            LEFT JOIN source_labels sl ON sl.source = p.source
            WHERE p.created_at >= ?
            GROUP BY p.source, sl.label
            ORDER BY COUNT(*) DESC, COALESCE(sl.label, p.source) ASC
            """,
                (day_start,),
            )
        ).fetchall()
        latest = (
            await (
                await db.execute(
                    "SELECT MAX(created_at) FROM posts WHERE created_at >= ?",
                    (day_start,),
                )
            ).fetchone()
        )[0]
    finally:
        await db.close()

    lines = [
        f"Источники: {total}",
        f"Активны сегодня: {len(rows)}",
        f"Последнее сообщение: {age_text(latest, MOSCOW_TZ)}",
    ]
    lines.extend(f"{label} — {count}" for label, count in rows)
    for chunk in split_long_text("\n".join(lines), limit=3500):
        await update.message.reply_text(chunk)


CHART_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
CHART_COLORS = {
    "news_strength": (62, 139, 255),
    "absurdity": (231, 104, 128),
    "overload": (242, 176, 74),
}


def clamp_score(value: float) -> int:
    return max(0, min(100, round(value)))


def overload_score(
    post_count: int, strength: float, significance: float, volume_factor: int
) -> int:
    volume_score = min(100, post_count * volume_factor)
    return clamp_score(0.45 * volume_score + 0.30 * strength + 0.25 * significance)


async def get_today_chart_data(now: datetime | None = None):
    now = now or datetime.now(MOSCOW_TZ)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_sql = day_start.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    end_sql = now.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT p.created_at, a.news_strength, a.absurdity,
                   a.field_significance, a.verdict
            FROM analyses a
            JOIN posts p ON p.id = a.post_id
            WHERE a.prompt_version = 'analysis_v2'
              AND COALESCE(a.is_duplicate, 0) = 0
              AND a.news_strength IS NOT NULL
              AND a.absurdity IS NOT NULL
              AND a.field_significance IS NOT NULL
              AND p.created_at >= ?
              AND p.created_at <= ?
            ORDER BY p.created_at ASC
            """,
            (start_sql, end_sql),
        )
        rows = await cursor.fetchall()
    finally:
        await db.close()

    hourly = {hour: [] for hour in range(now.hour + 1)}
    verdict_counts = {name: 0 for name in ("urgent", "today", "maybe", "trash")}
    for created_at, strength, absurdity, significance, verdict in rows:
        try:
            hour = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S").hour
        except (TypeError, ValueError):
            continue
        if hour not in hourly:
            continue
        hourly[hour].append((int(strength), int(absurdity), int(significance)))
        if verdict in verdict_counts:
            verdict_counts[verdict] += 1

    series = {"news_strength": [], "absurdity": [], "overload": []}
    peak_hour = None
    peak_overload = -1
    for hour in range(now.hour + 1):
        bucket = hourly[hour]
        if not bucket:
            for values in series.values():
                values.append(None)
            continue
        count = len(bucket)
        strength = sum(item[0] for item in bucket) / count
        absurdity = sum(item[1] for item in bucket) / count
        significance = sum(item[2] for item in bucket) / count
        overload = overload_score(count, strength, significance, volume_factor=8)
        series["news_strength"].append(clamp_score(strength))
        series["absurdity"].append(clamp_score(absurdity))
        series["overload"].append(overload)
        if overload > peak_overload:
            peak_overload = overload
            peak_hour = hour

    total = len(rows)
    if not total:
        return None
    day_strength = clamp_score(sum(row[1] for row in rows) / total)
    day_absurdity = clamp_score(sum(row[2] for row in rows) / total)
    day_significance = sum(row[3] for row in rows) / total
    day_overload = overload_score(
        total, day_strength, day_significance, volume_factor=3
    )
    return {
        "hours": list(range(now.hour + 1)),
        "series": series,
        "total": total,
        "strength": day_strength,
        "absurdity": day_absurdity,
        "overload": day_overload,
        "verdict_counts": verdict_counts,
        "peak_hour": peak_hour,
    }


def chart_fonts():
    try:
        return (
            ImageFont.truetype(CHART_FONT_PATH, 26),
            ImageFont.truetype(CHART_FONT_PATH, 18),
            ImageFont.truetype(CHART_FONT_PATH, 15),
        )
    except OSError:
        default = ImageFont.load_default()
        return default, default, default


def render_today_chart(data: dict, output_path: str):
    image = Image.new("RGB", (1200, 680), (20, 25, 34))
    draw = ImageDraw.Draw(image)
    title_font, label_font, small_font = chart_fonts()
    left, top, right, bottom = 85, 110, 1150, 585
    draw.text((left, 38), "Инфополе сегодня", fill=(242, 245, 250), font=title_font)
    draw.text(
        (left, 75),
        "Москва · линии с разрывами обозначают часы без анализов",
        fill=(157, 170, 190),
        font=small_font,
    )
    draw.rounded_rectangle((left, top, right, bottom), radius=12, fill=(27, 34, 46))

    for value in range(0, 101, 25):
        y = bottom - (bottom - top) * value / 100
        draw.line((left, y, right, y), fill=(52, 62, 78), width=1)
        draw.text((25, y - 9), str(value), fill=(157, 170, 190), font=small_font)

    hours = data["hours"]
    step = (right - left) / max(1, len(hours) - 1)
    for index, hour in enumerate(hours):
        if hour % 2 == 0 or hour == hours[-1]:
            x = left + index * step
            draw.text(
                (x - 10, bottom + 14),
                f"{hour:02d}",
                fill=(157, 170, 190),
                font=small_font,
            )

    def point(index: int, value: int):
        return left + index * step, bottom - (bottom - top) * value / 100

    labels = (
        ("news_strength", "Сила новостей"),
        ("absurdity", "Безумность"),
        ("overload", "Перегруженность"),
    )
    legend_x = left
    for key, label in labels:
        color = CHART_COLORS[key]
        draw.line((legend_x, 640, legend_x + 28, 640), fill=color, width=4)
        draw.text((legend_x + 36, 630), label, fill=(225, 230, 238), font=label_font)
        legend_x += 230 if key != "overload" else 0
        previous = None
        for index, value in enumerate(data["series"][key]):
            if value is None:
                previous = None
                continue
            current = point(index, value)
            if previous is not None:
                draw.line((previous, current), fill=color, width=4)
            draw.ellipse(
                (current[0] - 4, current[1] - 4, current[0] + 4, current[1] + 4),
                fill=color,
            )
            previous = current

    image.save(output_path, "PNG")


def overload_label(value: int) -> str:
    if value <= 29:
        return "спокойное"
    if value <= 59:
        return "заметное"
    if value <= 79:
        return "перегруженное"
    return "очень перегруженное"


async def today_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await touch_component("bot", "today_command", success=True)
    data = await get_today_chart_data()
    if not data:
        await update.message.reply_text("Сегодня ещё нет анализов версии analysis_v2.")
        return

    temporary = tempfile.NamedTemporaryFile(
        prefix="content_today_", suffix=".png", delete=False
    )
    output_path = temporary.name
    temporary.close()
    try:
        render_today_chart(data, output_path)
        peak = data["peak_hour"]
        caption = (
            f"Инфополе сегодня: {overload_label(data['overload'])}\n\n"
            f"Сила новостей: {data['strength']}/100\n"
            f"Безумность: {data['absurdity']}/100\n"
            f"Перегруженность: {data['overload']}/100\n\n"
            f"Проанализировано: {data['total']}\n"
            f"urgent: {data['verdict_counts']['urgent']} · today: {data['verdict_counts']['today']} · "
            f"maybe: {data['verdict_counts']['maybe']} · trash: {data['verdict_counts']['trash']}\n"
            f"Пиковый час: {peak:02d}:00–{peak + 1:02d}:00"
        )
        with open(output_path, "rb") as image_file:
            await update.message.reply_photo(photo=image_file, caption=caption)
    finally:
        if os.path.exists(output_path):
            os.remove(output_path)


def format_error_datetime(value: str | None) -> str:
    if not value:
        return "нет даты"
    try:
        moment = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
    except (TypeError, ValueError):
        return "нет даты"
    local = moment.astimezone(MOSCOW_TZ)
    today = datetime.now(MOSCOW_TZ).date()
    if local.date() == today:
        return f"сегодня {local:%H:%M}"
    if local.date() == today - timedelta(days=1):
        return f"вчера {local:%H:%M}"
    return local.strftime("%d.%m %H:%M")


def safe_error_value(value: object, limit: int) -> str:
    return html.escape(clean_text(str(value or "—"), limit))


async def errors_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await touch_component("bot", "errors_command", success=True)
    db = await open_db()
    try:
        cursor = await db.execute("""
            SELECT id, component, post_id, error_type, http_status, created_at
            FROM errors
            WHERE resolved_at IS NULL
            ORDER BY created_at DESC, id DESC
            LIMIT 15
            """)
        rows = await cursor.fetchall()
    finally:
        await db.close()
    if not rows:
        await update.message.reply_text("Нерешённых ошибок нет.")
        return

    lines = [f"<b>Ошибок: {len(rows)}</b>"]
    for error_id, component, post_id, error_type, http_status, created_at in rows:
        post_part = f" · post {post_id}" if post_id is not None else ""
        http_part = f" · HTTP {http_status}" if http_status is not None else ""
        lines.append(
            f"\n<b>#{error_id}</b> · {safe_error_value(component, 80)}{post_part}{http_part}\n"
            f"{safe_error_value(error_type, 120)} · {format_error_datetime(created_at)}"
        )
    for chunk in split_long_text("\n".join(lines), limit=3300):
        await update.message.reply_text(chunk, parse_mode="HTML")


async def error_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    if len(context.args) != 1:
        await update.message.reply_text("Использование: /error <id>")
        return
    try:
        error_id = int(context.args[0])
        if error_id <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("ID ошибки должен быть положительным числом.")
        return

    await touch_component("bot", "error_command", success=True)
    db = await open_db()
    try:
        cursor = await db.execute(
            """
            SELECT id, component, post_id, source, error_type, http_status,
                   safe_response_body, message, payload_size, created_at
            FROM errors
            WHERE id = ?
            LIMIT 1
            """,
            (error_id,),
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    if not row:
        await update.message.reply_text("Ошибка не найдена.")
        return

    (
        error_id,
        component,
        post_id,
        source,
        error_type,
        http_status,
        safe_response_body,
        message,
        payload_size,
        created_at,
    ) = row
    blocks = [
        f"<b>Ошибка #{error_id}</b>",
        "\n".join(
            [
                f"<b>Компонент:</b> {safe_error_value(component, 120)}",
                f"<b>Post ID:</b> {post_id if post_id is not None else '—'}",
                f"<b>Источник:</b> {safe_error_value(source, 300)}",
                f"<b>Тип:</b> {safe_error_value(error_type, 160)}",
                f"<b>HTTP:</b> {http_status if http_status is not None else '—'}",
                f"<b>Размер payload:</b> {payload_size if payload_size is not None else '—'}",
                f"<b>Создана:</b> {format_error_datetime(created_at)}",
            ]
        ),
        f"<b>Сообщение:</b>\n{safe_error_value(message, 1500)}",
        f"<b>Ответ API:</b>\n{safe_error_value(safe_response_body, 2000)}",
    ]
    for chunk in split_long_text("\n\n".join(blocks), limit=3300):
        await update.message.reply_text(chunk, parse_mode="HTML")


async def worker_off_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await set_worker_paused(True)
    await touch_component("bot", "worker_paused", success=True)
    await update.message.reply_text("Worker: AI-обработка поставлена на паузу.")


async def worker_on_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await set_worker_paused(False)
    await touch_component("bot", "worker_resumed", success=True)
    await update.message.reply_text("Worker: AI-обработка включена.")


async def worker_status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await touch_component("bot", "worker_status_command", success=True)
    data = await get_control_snapshot()
    worker = data["components"].get("worker")
    lines = [
        f"Worker: {'на паузе' if data['paused'] else 'работает'}",
        f"Параллельность: {AI_CONCURRENCY}",
        (
            f"Сейчас завершается: {data['processing_count']}"
            if data["paused"]
            else f"Сейчас обрабатывается: {data['processing_count']}"
        ),
        f"Очередь: {data['queue_count']}",
        f"Последний анализ: {age_text(data['last_analysis'])}",
        f"Текущее действие: {worker[3] if worker and worker[3] else 'нет данных'}",
    ]
    await update.message.reply_text("\n".join(lines))


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return

    await update.message.reply_text(
        "Бот запущен 😎\n\n"
        "Команды:\n"
        "/next — следующая тема\n"
        "/show <id> — открыть тему по ID\n"
        "/picked — выбранные темы\n"
        "/trash — список мусорных тем\n"
        "/digestnow — топ 3 выбранных тем\n"
        "/health — состояние проекта\n"
        "/queue — очередь AI\n"
        "/sources — источники сегодня\n"
        "/today — график инфополя\n"
        "/errors — сохранённые ошибки\n"
        "/error <id> — подробности ошибки\n"
        "/worker_off — пауза AI\n"
        "/worker_on — включить AI\n"
        "/worker_status — статус worker"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start_cmd(update, context)


async def next_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return

    row = await get_ranked_topic(0)
    await send_next_message(update.message, row, 0)


async def picked_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return

    row = await get_picked_topic(0)
    await send_picked_message(update.message, row, 0)


async def show_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return

    if len(context.args) < 1:
        await update.message.reply_text("Использование: /show <id>")
        return

    try:
        post_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("ID должен быть числом.")
        return

    row = await get_topic_by_id(post_id)
    if not row:
        await update.message.reply_text("Ничего не найдено.")
        return

    await send_show_message(update.message, row)


async def trash_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return

    rows = await get_trash_topics(limit=50)
    text = format_trash_list(rows)

    for chunk in split_long_text(text, limit=3500):
        await update.message.reply_text(chunk, parse_mode=None)


async def digestnow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await deny_access(update)
        return
    await daily_digest_job(context)


async def write_script_for_post(post_id: int):
    topic = await get_topic_for_script(post_id)
    if not topic:
        return False, "Тема не найдена"

    _, post_text, angle, reason = topic

    cluster_rows = await get_cluster_posts(post_id, limit=8)
    cluster_context = build_cluster_context(cluster_rows)

    merged_text = (
        f"Главный пост:\n{post_text}\n\n"
        f"Контекст по этой теме из похожих новостей:\n{cluster_context}"
    )

    try:
        result = await asyncio.to_thread(
            generate_script_with_api,
            merged_text,
            angle,
            reason,
        )
        await save_script_result(post_id, result)
        return True, ""
    except Exception as e:
        return False, str(e)


async def topic_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not query.from_user or query.from_user.id != ALLOWED_USER_ID:
        await query.answer("Тебе сюда нельзя 🙂", show_alert=True)
        return

    data = (query.data or "").split(":")
    action = data[0]

    try:
        if action in ("next_next", "next_prev"):
            offset = int(data[1])
            row = await get_ranked_topic(offset)
            await send_next_message(query, row, offset)
            return

        if action in ("picked_next", "picked_prev"):
            offset = int(data[1])
            row = await get_picked_topic(offset)
            await send_picked_message(query, row, offset)
            return

        post_id = int(data[1])
        offset = int(data[2]) if len(data) > 2 else 0
    except Exception:
        await query.answer("Кривые данные кнопки", show_alert=True)
        return

    if action == "save":
        await save_feedback(post_id, "button_save", "")
        await mark_cluster_status_by_post(post_id, "covered")
        next_row = await get_ranked_topic(offset)
        await send_next_message(query, next_row, offset)

    elif action == "skip":
        await save_feedback(post_id, "button_skip", "")
        await mark_cluster_status_by_post(post_id, "skipped")
        next_row = await get_ranked_topic(offset)
        await send_next_message(query, next_row, offset)

    elif action == "write_new":
        ok, err = await write_script_for_post(post_id)
        if not ok:
            await query.answer(f"Ошибка сценария: {err}", show_alert=True)
            return

        updated_row = await get_topic_by_id(post_id)
        await send_next_message(query, updated_row, offset)

    elif action == "write_picked":
        ok, err = await write_script_for_post(post_id)
        if not ok:
            await query.answer(f"Ошибка сценария: {err}", show_alert=True)
            return

        updated_row = await get_topic_by_id(post_id)
        await send_picked_message(query, updated_row, offset)

    elif action == "show_write":
        ok, err = await write_script_for_post(post_id)
        if not ok:
            await query.answer(f"Ошибка сценария: {err}", show_alert=True)
            return

        updated_row = await get_topic_by_id(post_id)
        await send_show_message(query, updated_row)

    elif action == "done":
        await save_feedback(post_id, "done", "")
        await mark_cluster_status_by_post(post_id, "done")
        next_row = await get_picked_topic(offset)
        await send_picked_message(query, next_row, offset)

    elif action == "picked_skip":
        await save_feedback(post_id, "picked_skip", "")
        await mark_cluster_status_by_post(post_id, "skipped")
        next_row = await get_picked_topic(offset)
        await send_picked_message(query, next_row, offset)

    elif action == "show_save":
        await save_feedback(post_id, "show_save", "")
        await mark_cluster_status_by_post(post_id, "covered")
        updated_row = await get_topic_by_id(post_id)
        await send_show_message(query, updated_row)

    elif action == "show_skip":
        await save_feedback(post_id, "show_skip", "")
        await mark_cluster_status_by_post(post_id, "skipped")
        updated_row = await get_topic_by_id(post_id)
        await send_show_message(query, updated_row)

    elif action == "show_done":
        await save_feedback(post_id, "show_done", "")
        await mark_cluster_status_by_post(post_id, "done")
        updated_row = await get_topic_by_id(post_id)
        await send_show_message(query, updated_row)

    else:
        await query.answer("Неизвестное действие", show_alert=True)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    update_id = getattr(update, "update_id", None)
    print(
        f"bot_handler_error update_id={update_id} type={type(context.error).__name__}"
    )


def build_bot():
    from config import require_network

    require_network()
    if not BOT_TOKEN or ALLOWED_USER_ID <= 0:
        raise ValueError("Configure a test bot token and positive owner user ID")
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(TypeHandler(Update, diagnostic_update_logger), group=-1)
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("next", next_cmd))
    app.add_handler(CommandHandler("picked", picked_cmd))
    app.add_handler(CommandHandler("show", show_cmd))
    app.add_handler(CommandHandler("trash", trash_cmd))
    app.add_handler(CommandHandler("digestnow", digestnow_cmd))
    app.add_handler(CommandHandler("health", health_cmd))
    app.add_handler(CommandHandler("queue", queue_cmd))
    app.add_handler(CommandHandler("sources", sources_cmd))
    app.add_handler(CommandHandler("today", today_cmd))
    app.add_handler(CommandHandler("errors", errors_cmd))
    app.add_handler(CommandHandler("error", error_cmd))
    app.add_handler(CommandHandler("worker_off", worker_off_cmd))
    app.add_handler(CommandHandler("worker_on", worker_on_cmd))
    app.add_handler(CommandHandler("worker_status", worker_status_cmd))
    app.add_handler(
        CallbackQueryHandler(
            topic_action_callback,
            pattern=r"^(next_next|next_prev|picked_next|picked_prev|save|skip|write_new|write_picked|done|picked_skip|show_save|show_skip|show_write|show_done):",
        )
    )
    app.add_error_handler(error_handler)

    if app.job_queue is not None:
        app.job_queue.run_daily(
            daily_digest_job,
            time=time(
                hour=23, minute=30, tzinfo=ZoneInfo(__import__("config").APP_TIMEZONE)
            ),
            name="daily_digest",
        )

    return app
