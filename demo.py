"""Execute real SQLite/claim/validation/error/clone pipeline with a labelled LLM fixture.

Fixture values are not live model output. Network calls are blocked process-wide
during the demo, even when an ambient environment contains credentials.
"""

import asyncio
import copy
import html
import json
import socket
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import analyzer
import db
from config import APP_TIMEZONE
from telegram_watcher import save_post

ROOT = Path(__file__).resolve().parent


def fixture_result(verdict, strength, summary, reason):
    return {
        "verdict": verdict,
        "summary": summary,
        "reason": reason,
        "key_point": None,
        "confidence": 90,
        "news_strength": strength,
        "absurdity": 20,
        "field_significance": 50,
    }


class Response:
    def __init__(self, status, data):
        self.status_code = status
        self.data = data
        self.text = json.dumps(data, ensure_ascii=False)
        self.headers = {"Content-Type": "application/json"}

    def json(self):
        return self.data


class FixtureLLM:
    """A deterministic HTTP-boundary substitute, never an actual LLM call."""

    Timeout = __import__("requests").Timeout
    RequestException = __import__("requests").RequestException

    def __init__(self):
        self.calls = []
        self.active = 0
        self.peak = 0
        self.lock = threading.Lock()

    def post(self, url, **kwargs):
        text = kwargs["json"]["messages"][1]["content"]
        with self.lock:
            self.calls.append(text)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(0.15)
            if "SYN-005" in text:
                return Response(
                    503, {"error": {"message": "Synthetic upstream unavailable"}}
                )
            if "SYN-006" in text:
                content = "not valid JSON (synthetic test)"
            else:
                fixtures = json.loads(
                    (ROOT / "examples/llm-fixtures.json").read_text(encoding="utf-8")
                )
                key = next(k for k in fixtures if k in text)
                content = json.dumps(fixtures[key], ensure_ascii=False)
            return Response(
                200,
                {
                    "model": "fixture-adapter-not-a-live-model",
                    "choices": [{"message": {"content": content}}],
                },
            )
        finally:
            with self.lock:
                self.active -= 1


async def deliver_local(directory):
    database = await db.open_db()
    try:
        rows = await (
            await database.execute(
                """SELECT p.id,p.source,a.verdict,a.summary,a.reason,a.news_strength,a.is_duplicate
            FROM analyses a JOIN posts p ON p.id=a.post_id ORDER BY p.id"""
            )
        ).fetchall()
        # Rewrite one deterministic local receiver from saved rows; no remote send.
        outbox = [
            {
                "post_id": r[0],
                "source": r[1],
                "verdict": r[2],
                "summary": r[3],
                "reason": r[4],
                "strength": r[5],
                "cloned": bool(r[6]),
            }
            for r in rows
        ]
        target = directory / "outbox.json"
        target.write_text(
            json.dumps(outbox, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        for r in rows:
            await database.execute(
                "INSERT OR IGNORE INTO notifications(post_id,kind) VALUES (?,'local_file')",
                (r[0],),
            )
        await database.commit()
        return outbox
    finally:
        await database.close()


def render_report(directory, summary, outbox):
    rows = "".join(
        "<tr>"
        + "".join(
            "<td>" + html.escape(str(v)) + "</td>"
            for v in [
                r["post_id"],
                r["source"],
                r["verdict"],
                r["strength"],
                r["summary"],
                "clone" if r["cloned"] else "validated",
            ]
        )
        + "</tr>"
        for r in outbox
    )
    cards = "".join(
        f"<section><strong>{value}</strong><span>{html.escape(key)}</span></section>"
        for key, value in [
            ("Записей", summary["posts"]),
            ("Анализов", summary["analyses"]),
            ("Ошибок сохранено", summary["errors"]),
            ("Дублей identity", summary["identity_duplicates"]),
        ]
    )
    document = (
        """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AI Content Agent — отчёт запуска</title><style>
    *{box-sizing:border-box}body{margin:0;background:#0b1020;color:#e9edf7;font:17px system-ui,Segoe UI,sans-serif}main{max-width:1320px;margin:auto;padding:56px}small{color:#75decf;letter-spacing:2px}h1{font-size:42px;line-height:1.14;margin:14px 0}p{color:#abb8cf;line-height:1.55}header{border-bottom:1px solid #2d3855;padding-bottom:25px}.cards{display:flex;gap:16px;margin:30px 0}section{flex:1;background:#151e35;border:1px solid #2d3855;border-radius:16px;padding:22px}strong{display:block;font-size:38px;color:#75decf}span{font-size:14px;color:#abb8cf}table{width:100%;border-collapse:collapse;font-size:15px}td,th{padding:18px 12px;text-align:left;border-bottom:1px solid #2d3855}th{color:#abb8cf;font-weight:500}footer{margin-top:28px;padding:18px;background:#151e35;border-radius:12px;color:#abb8cf}
    @media(max-width:800px){main{padding:30px}h1{font-size:34px}.cards{gap:10px}section{padding:16px}section span{font-size:12px}table{font-size:12px;table-layout:fixed}td,th{padding:14px 5px;overflow-wrap:anywhere}th:nth-child(1){width:5%}th:nth-child(2){width:17%}th:nth-child(3){width:12%}th:nth-child(4){width:8%}th:nth-child(5){width:44%}th:nth-child(6){width:14%}small{font-size:10px;letter-spacing:1.5px}footer{font-size:13px}}
    </style><main><header><small>AI CONTENT AUTOMATION AGENT / RUN REPORT</small><h1>Входящая запись → проверенный результат</h1><p>Синтетические данные. Настоящие SQLite, atomic claim, строгий validator и сохранение ошибок.<br>LLM заменён явно обозначенным fixture-адаптером; внешних запросов нет.</p></header><div class="cards">"""
        + cards
        + """</div><table><thead><tr><th>ID</th><th>Источник</th><th>Вердикт</th><th>Сила</th><th>Результат обработки</th><th>Путь</th></tr></thead><tbody>"""
        + rows
        + """</tbody></table><footer>Получатель: локальный outbox.json · API 503 и invalid JSON сохранены как отдельные ошибки · worker после запуска остаётся paused</footer></main></html>"""
    )
    (directory / "report.html").write_text(document, encoding="utf-8")


async def run_demo(output="demo-output"):
    directory = Path(output).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    # Refuse to point the synthetic demo at an unrelated existing database.
    path = directory / "demo.sqlite3"
    marker = directory / ".synthetic-demo"
    if path.exists() and not marker.exists():
        raise RuntimeError("Refusing an unmarked existing demo database")
    marker.write_text("Synthetic fixture demo only\n", encoding="utf-8")
    old_path = db.DB_PATH
    db.DB_PATH = str(path)
    adapter = FixtureLLM()
    started = time.monotonic()
    try:
        with patch.object(
            socket.socket,
            "connect",
            side_effect=RuntimeError("Network disabled in demo"),
        ), patch.object(
            socket,
            "create_connection",
            side_effect=RuntimeError("Network disabled in demo"),
        ), patch.object(
            analyzer, "requests", adapter
        ), patch.object(
            analyzer, "API_KEY", "fixture-placeholder-not-a-secret"
        ), patch.object(
            analyzer, "BASE_URL", "https://example.invalid/v1"
        ), patch.object(
            analyzer, "MODEL_NAME", "fixture-adapter-not-a-live-model"
        ):
            await db.init_db()
            await db.set_worker_paused(True)
            records = json.loads(
                (ROOT / "examples/synthetic-input.json").read_text(encoding="utf-8")
            )
            now = datetime.now(ZoneInfo(APP_TIMEZONE))
            inserted = duplicates = 0
            for r in records:
                stamp = (now - timedelta(hours=r["age_hours"])).isoformat()
                ok = await save_post(
                    r["source"], r["message_id"], r["text"], stamp, r["source_label"]
                )
                inserted += ok
                duplicates += not ok
            # Explicit finite demo override; persistent pause remains True throughout.
            claimed = 0
            while True:
                wave = await analyzer.analyze_unprocessed_posts(
                    heartbeat_interval_seconds=0.05
                )
                claimed += wave
                if not wave:
                    break
            outbox = await deliver_local(directory)
            database = await db.open_db()
            try:
                counts = dict(
                    await (
                        await database.execute(
                            "SELECT processing_status,COUNT(*) FROM posts GROUP BY 1"
                        )
                    ).fetchall()
                )
                analyses = (
                    await (
                        await database.execute("SELECT COUNT(*) FROM analyses")
                    ).fetchone()
                )[0]
                errors = (
                    await (
                        await database.execute("SELECT COUNT(*) FROM errors")
                    ).fetchone()
                )[0]
                integrity = (
                    await (await database.execute("PRAGMA integrity_check")).fetchone()
                )[0]
            finally:
                await database.close()
            summary = {
                "mode": "synthetic_demo",
                "llm_adapter": "fixture (not a live model)",
                "network_calls": 0,
                "posts": sum(counts.values()),
                "inserted_this_run": inserted,
                "identity_duplicates": duplicates,
                "analyses": analyses,
                "errors": errors,
                "statuses": counts,
                "fixture_http_calls_this_run": len(adapter.calls),
                "max_parallel_fixture_calls": adapter.peak,
                "claimed_this_run": claimed,
                "worker_paused": await db.is_worker_paused(),
                "integrity": integrity,
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }
            (directory / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            render_report(directory, summary, outbox)
            return summary
    finally:
        db.DB_PATH = old_path
