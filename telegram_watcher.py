"""Configured Telegram ingestion, plus the shared safe ingest primitive."""

import asyncio
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from config import APP_TIMEZONE, ROOT, require_network, telegram_sources
from db import open_db, remember_source_label, touch_component


async def save_post(chat_id, message_id, text, created_at, source_label=None):
    if not isinstance(text, str):
        raise ValueError("content must be a string")
    if not isinstance(created_at, str):
        raise ValueError("publication timestamp must be a string")
    if source_label is not None and not isinstance(source_label, str):
        raise ValueError("source label must be a string")
    text = (text or "").strip()
    if not isinstance(chat_id, str) or not chat_id.strip():
        raise ValueError("source must be non-empty")
    if type(message_id) is not int or message_id < 1:
        raise ValueError("message_id must be positive integer")
    if len(text) < 20:
        raise ValueError("content must contain at least 20 characters")
    if len(text) > 50000:
        raise ValueError("content exceeds ingest limit")
    moment = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(APP_TIMEZONE))
    published = (
        moment.astimezone(ZoneInfo(APP_TIMEZONE))
        .replace(tzinfo=None)
        .strftime("%Y-%m-%d %H:%M:%S")
    )
    if source_label:
        await remember_source_label(chat_id, source_label)
    db = await open_db()
    try:
        cursor = await db.execute(
            """INSERT OR IGNORE INTO posts(source,message_id,text,created_at,analyzed)
            VALUES(?,?,?,?,0)""",
            (chat_id, message_id, text, published),
        )
        await db.commit()
        inserted = cursor.rowcount == 1
    finally:
        await db.close()
    await touch_component(
        "watcher",
        "record_saved" if inserted else "identity_duplicate",
        success=inserted,
    )
    return inserted


async def run_watcher():
    require_network()
    import os
    from telethon import TelegramClient, events

    sources = telegram_sources()
    api_id = int(os.getenv("TELEGRAM_API_ID", "0"))
    api_hash = os.getenv("TELEGRAM_API_HASH", "")
    if not sources or not api_id or not api_hash:
        raise RuntimeError("Configure your own Telegram test sources and credentials")
    session = Path(os.getenv("TELEGRAM_SESSION", str(ROOT / ".runtime/client")))
    if not session.is_absolute():
        session = ROOT / session
    session.parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(session), api_id, api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError(
                "A separately authorized test session is required; no automatic account login is attempted"
            )

        async def accept(message, chat):
            if len((message.raw_text or "").strip()) < 20 or not message.date:
                return
            label = (
                getattr(chat, "title", None)
                or getattr(chat, "username", None)
                or "Configured source"
            )
            await save_post(
                str(message.chat_id),
                message.id,
                message.raw_text,
                message.date.isoformat(),
                label,
            )

        async def handler(event):
            await accept(event.message, await event.get_chat())

        client.add_event_handler(handler, events.NewMessage(chats=sources))
        day_start = datetime.now(ZoneInfo(APP_TIMEZONE)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        for source in sources:
            entity = await client.get_entity(source)
            async for message in client.iter_messages(entity):
                if message.date and message.date < day_start:
                    break
                await accept(message, entity)
        while client.is_connected():
            await touch_component("watcher", "waiting_for_records")
            try:
                await asyncio.wait_for(asyncio.shield(client.disconnected), timeout=30)
            except asyncio.TimeoutError:
                pass
    finally:
        await client.disconnect()
