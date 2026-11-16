"""CLI with explicit connected-mode gates and lazy imports."""

import argparse
import asyncio
import json


async def run(args):
    if args.command == "demo":
        from demo import run_demo

        print(json.dumps(await run_demo(args.output), ensure_ascii=False, indent=2))
        return
    from db import init_db

    await init_db()
    if args.command == "init":
        return
    if args.command == "ingest":
        from ingest import ingest_jsonl

        print(json.dumps(await ingest_jsonl(args.path)))
        return
    if args.command == "status":
        from db import open_db, is_worker_paused

        db = await open_db()
        try:
            rows = await (
                await db.execute(
                    "SELECT processing_status,COUNT(*) FROM posts GROUP BY 1"
                )
            ).fetchall()
        finally:
            await db.close()
        print(json.dumps({"paused": await is_worker_paused(), "posts": dict(rows)}))
        return
    from config import require_network

    require_network()
    if args.command == "analyze":
        from analyzer import analyze_unprocessed_posts

        print("Claimed:", await analyze_unprocessed_posts())
        return
    if args.command == "worker":
        from worker import worker_loop

        await worker_loop()
        return
    if args.command == "watch":
        from telegram_watcher import run_watcher

        await run_watcher()
        return
    if args.command == "write":
        from writer import write_scripts_for_good_posts

        await write_scripts_for_good_posts()
        return
    if args.command == "bot":
        from bot import build_bot
        from db import touch_component

        app = build_bot()
        await app.initialize()
        await app.start()
        await app.updater.start_polling()
        try:
            while True:
                await touch_component("bot", "polling")
                await asyncio.sleep(30)
        finally:
            await app.updater.stop()
            await app.stop()
            await app.shutdown()


def main():
    p = argparse.ArgumentParser(description="AI Content Automation Agent")
    sub = p.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo")
    demo.add_argument("--output", default="demo-output")
    ingest = sub.add_parser("ingest")
    ingest.add_argument("path")
    for command in ["init", "status", "analyze", "worker", "watch", "bot", "write"]:
        sub.add_parser(command)
    args = p.parse_args()
    try:
        asyncio.run(run(args))
    except (ValueError, RuntimeError) as exc:
        from safety import redact

        p.exit(2, redact(str(exc)) + "\n")


if __name__ == "__main__":
    main()
