"""Local JSONL adapter. No account or remote source required."""

import json
from pathlib import Path
from telegram_watcher import save_post


async def ingest_jsonl(path):
    inserted = duplicates = 0
    for index, line in enumerate(
        Path(path).read_text(encoding="utf-8").splitlines(), 1
    ):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            required = {"source", "message_id", "text", "published_at"}
            if not isinstance(row, dict) or not required <= set(row):
                raise ValueError("missing input fields")
            if not isinstance(row["text"], str):
                raise ValueError("text must be a string")
            ok = await save_post(
                row["source"],
                row["message_id"],
                row["text"],
                row["published_at"],
                row.get("source_label"),
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(
                f"Invalid JSONL record at line {index}: {type(exc).__name__}"
            ) from None
        inserted += ok
        duplicates += not ok
    return {"inserted": inserted, "identity_duplicates": duplicates}
