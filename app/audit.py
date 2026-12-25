"""Correlate server evidence and Codex response IDs. Never store prompts, outputs or HTTP headers."""

import hashlib
import json
import os
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
HOME = BASE.parent
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{1,158}")


def sig(s):
    return hashlib.sha256(s.encode()).hexdigest()


def save(p, x):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(x, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def model_value(x):
    if (
        not isinstance(x, str)
        or not TOKEN.fullmatch(x)
        or x.lower()
        in {"unknown", "auto", "default", "null", "none", "openai", "model", "unspecified"}
    ):
        return None
    return x


def headers(h):
    if not hasattr(h, "items"):
        return []
    return [
        model_value(v) for k, v in h.items() if k.lower() in ("openai-model", "x-openai-model")
    ]


class Evidence:
    def __init__(self):
        self.data = {}
        self.n = 0

    def record(self, rid, models, messages):
        self.n += 1
        key = sig(rid)
        entry = (frozenset(models), frozenset(messages))
        if key in self.data and self.data[key] != entry:
            entry = (frozenset([None]), frozenset())
        self.data[key] = entry
        if len(self.data) > 2048:
            self.data.pop(next(iter(self.data)))


class Stream:
    """Only consume downstream server events. Do not reuse WebSocket handshake data across replies."""

    def __init__(self, sink, final_headers=None, observer=None):
        self.sink = sink
        self.observer = observer
        self.initial = headers(final_headers)
        self.clear()

    def clear(self):
        self.rid = None
        self.models = list(self.initial)
        self.mids = set()
        self.bad = False

    def feed(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind not in (
            "response.created",
            "response.metadata",
            "response.in_progress",
            "response.output_item.done",
            "response.completed",
            "response.failed",
            "response.incomplete",
            "error",
        ):
            return
        if kind in ("response.failed", "response.incomplete", "error"):
            if self.observer:
                self.observer(kind, event.get("status"))
            self.clear()
            return
        if kind == "response.created" and self.observer:
            self.observer(kind)
        body = event.get("response")
        if not isinstance(body, dict):
            body = {}
        rid = body.get("id") or event.get("response_id")
        if kind == "response.created" and self.rid and self.rid != rid:
            self.clear()
        if rid:
            if not isinstance(rid, str) or not rid.startswith("resp_") or len(rid) > 250:
                self.bad = True
                return
            if self.rid and self.rid != rid:
                self.bad = True
            self.rid = rid
        if self.rid:
            self.models.extend(headers(body.get("headers")))
            self.models.extend(headers(event.get("headers")))
        item = event.get("item") or {}
        if (
            kind == "response.output_item.done"
            and self.rid
            and isinstance(item, dict)
            and item.get("role") == "assistant"
            and isinstance(item.get("id"), str)
        ):
            self.mids.add(sig(item["id"]))
        if kind == "response.completed":
            if self.rid and body.get("id") == self.rid and body.get("status") == "completed":
                if "model" in body:
                    self.models.append(model_value(body.get("model")))
                for i in body.get("output") or []:
                    if (
                        isinstance(i, dict)
                        and i.get("role") == "assistant"
                        and isinstance(i.get("id"), str)
                    ):
                        self.mids.add(sig(i["id"]))
                self.sink.record(self.rid, self.models if not self.bad else [None], self.mids)
                if self.observer:
                    self.observer(kind)
            self.clear()

    def wire(self, b):
        try:
            if isinstance(b, (bytes, str)) and len(b) <= 32 * 1024 * 1024:
                self.feed(json.loads(b))
        except (ValueError, TypeError, UnicodeError, RecursionError, AttributeError):
            self.bad = True
