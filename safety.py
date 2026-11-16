"""Network guard for optional LLM HTTP calls. Offline runs inject a labelled fixture."""

import requests
import os
import re
from config import require_network


class GuardedRequests:
    Timeout = requests.Timeout
    RequestException = requests.RequestException

    def post(self, *args, **kwargs):
        require_network()
        return requests.post(*args, **kwargs)

    def get(self, *args, **kwargs):
        require_network()
        return requests.get(*args, **kwargs)


guarded_requests = GuardedRequests()


def redact(value):
    text = str(value)
    for name, value in os.environ.items():
        if (
            any(
                tag in name
                for tag in ["TOKEN", "API_KEY", "API_HASH", "SECRET", "PASSWORD"]
            )
            and len(value) > 5
        ):
            text = text.replace(value, "[REDACTED]")
    text = re.sub(
        r"(?i)(?:Bearer\s+|(?:sk-|qx_|gyw-sk-))[\w.\-]{8,}", "[REDACTED]", text
    )
    text = re.sub(r"\d{8,12}:[\w-]{25,}", "[REDACTED]", text)
    return text
