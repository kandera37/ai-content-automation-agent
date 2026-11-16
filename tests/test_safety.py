import json
from datetime import datetime, timezone
import pytest
from config import require_network
from safety import guarded_requests
from ingest import ingest_jsonl
from telegram_watcher import save_post
import analyzer
import writer


def test_network_is_opt_in():
    with pytest.raises(RuntimeError):
        require_network()
    with pytest.raises(RuntimeError):
        guarded_requests.post("https://example.invalid")


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", ""),
        ("message_id", True),
        ("message_id", -1),
        ("text", "short"),
        ("text", None),
        ("published_at", None),
        ("published_at", "not a date"),
    ],
)
async def test_input_validation(database, tmp_path, field, value):
    row = {
        "source": "synthetic",
        "message_id": 1,
        "text": "Synthetic content with sufficient detail.",
        "published_at": datetime.now(timezone.utc).isoformat(),
    }
    row[field] = value
    p = tmp_path / "input.jsonl"
    p.write_text(json.dumps(row), encoding="utf-8")
    with pytest.raises(ValueError):
        await ingest_jsonl(p)


def test_writer_does_not_invent_success(monkeypatch):
    monkeypatch.setattr(writer, "API_KEY", "fixture-not-secret")
    monkeypatch.setattr(writer, "BASE_URL", "https://example.invalid/v1")
    monkeypatch.setattr(writer, "MODEL_NAME", "fixture")
    from demo import Response

    class Adapter:
        def post(self, *a, **kw):
            return Response(200, {"choices": [{"message": {"content": "not json"}}]})

    monkeypatch.setattr(writer, "requests", Adapter())
    with pytest.raises(ValueError):
        writer.generate_script_with_api("Synthetic content.", "", "")
