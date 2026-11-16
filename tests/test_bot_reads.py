from types import SimpleNamespace
import pytest
import bot
import db
import analyzer
from demo import fixture_result
from telegram_watcher import save_post
from datetime import datetime, timezone


class Message:
    def __init__(self):
        self.sent = []

    async def reply_text(self, text, **kw):
        self.sent.append(text)


@pytest.mark.parametrize(
    "command",
    ["health", "queue", "sources", "worker_status", "errors", "today", "next"],
)
async def test_read_commands_empty_no_ai(database, monkeypatch, command):
    monkeypatch.setattr(bot, "ALLOWED_USER_ID", 42)
    update = SimpleNamespace(effective_user=SimpleNamespace(id=42), message=Message())
    await getattr(bot, command + "_cmd")(update, SimpleNamespace(args=[]))
    assert update.message.sent


@pytest.mark.parametrize("argument", ["abc", "999"])
async def test_error_argument(database, monkeypatch, argument):
    monkeypatch.setattr(bot, "ALLOWED_USER_ID", 42)
    update = SimpleNamespace(effective_user=SimpleNamespace(id=42), message=Message())
    await bot.error_cmd(update, SimpleNamespace(args=[argument]))
    assert update.message.sent


@pytest.mark.parametrize(
    "command",
    [
        "health",
        "queue",
        "sources",
        "worker_status",
        "errors",
        "today",
        "next",
        "worker_on",
        "worker_off",
    ],
)
async def test_foreign_user_denied(database, monkeypatch, command):
    monkeypatch.setattr(bot, "ALLOWED_USER_ID", 42)
    update = SimpleNamespace(effective_user=SimpleNamespace(id=43), message=Message())
    await getattr(bot, command + "_cmd")(update, SimpleNamespace(args=[]))
    assert len(update.message.sent) == 1 and await db.is_worker_paused()


async def test_chart_excludes_clone_and_legacy(database, tmp_path):
    stamp = datetime.now(timezone.utc).isoformat()
    await save_post(
        "synthetic", 1, "Synthetic unique content with enough detail.", stamp
    )
    await save_post(
        "synthetic", 2, "Synthetic unique content with enough detail.", stamp
    )
    data = analyzer.validate_analysis_result_v2(
        fixture_result("today", 67, "Синтетическое описание.", "Проверяемые факты.")
    )
    await analyzer.save_analysis_result(
        1, "Synthetic unique content with enough detail.", data
    )
    assert await analyzer.try_clone_existing_cluster_analysis(
        2, "Synthetic unique content with enough detail."
    )
    chart = await bot.get_today_chart_data()
    assert chart["total"] == 1
    bot.render_today_chart(chart, str(tmp_path / "chart.png"))
    assert (tmp_path / "chart.png").is_file()
