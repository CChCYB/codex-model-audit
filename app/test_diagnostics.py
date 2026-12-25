"""Isolated failure scenarios. Only loopback sockets and synthetic records."""

import asyncio
import json
import os
import socket
import sqlite3
import ssl
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web

import audit
import collector
import dashboard
import diagnostics
import relay

CANARY = "synthetic-not-for-logs"


def records(home):
    return [json.loads(line) for line in (home / "diagnostics.jsonl").read_bytes().splitlines()]


def privacy(home, extra=()):
    for f in list(home.glob("diagnostics*.jsonl")) + list(home.glob("report.html")):
        data = f.read_bytes()
        assert all(
            v.encode() not in data for v in (CANARY, "Authorization", "model-check-", *extra)
        )
    for row in records(home):
        assert set(row) <= {
            "time",
            "area",
            "event",
            "stage",
            "target",
            "protocol",
            "status",
            "elapsed_ms",
            "retry",
            "delay_ms",
        }
        assert row["event"] in diagnostics.EVENTS


def offline(home):
    if os.name == "nt":
        import supervisor

        # A venv launcher and its child can have different process IDs.
        heartbeat = {"version": 2, "launch_ns": 123, "time": time.time(), "pid": 10}
        assert supervisor.healthy(heartbeat, 123)
        assert not supervisor.healthy(heartbeat, 124)
        assert not supervisor.healthy(dict(heartbeat, time=time.time() - 60), 123)

    j = diagnostics.Journal(home)
    assert diagnostics.classify(socket.gaierror(CANARY)) == "dns"
    assert diagnostics.classify(ssl.SSLError(CANARY)) == "tls"
    assert diagnostics.classify(aiohttp.ConnectionTimeoutError(CANARY)) == "connect_timeout"
    assert diagnostics.classify(TimeoutError(CANARY)) == "timeout"
    assert diagnostics.classify(ConnectionResetError(CANARY)) == "disconnected"
    assert diagnostics.classify(ConnectionResetError(CANARY), True) == "client_io"
    assert diagnostics.classify(RuntimeError(CANARY)) == "relay_error"
    j.record(CANARY)
    j.record("timeout", CANARY)
    j.record("timeout", status=CANARY, retry=CANARY, elapsed_ms=True, delay_ms=10**20)
    (row,) = records(home)
    assert not {"status", "retry", "elapsed_ms", "delay_ms"}.intersection(row)
    with patch.object(diagnostics, "LIMIT", 500):
        for _ in range(24):
            j.record("dns", "models", "http", "connect")
        assert len(list(home.glob("diagnostics*.jsonl"))) == 3
        assert all(p.stat().st_size <= 500 for p in j.paths)
        assert len(j.recent) == 12 and j.dropped == 0
    privacy(home)
    bad = diagnostics.Journal(home / "unavailable")
    bad.record("worker")
    assert bad.dropped == 1
    notices = []
    native = sqlite3.connect(home / "logs_2.sqlite")
    native.execute(
        "CREATE TABLE logs(id INTEGER PRIMARY KEY,thread_id TEXT,target TEXT,level TEXT,feedback_log_body TEXT,ts INTEGER)"
    )
    watcher = collector.AllSessions(
        audit.Evidence(), lambda *args: notices.append(args), home, home, j
    )
    try:
        native.executemany(
            "INSERT INTO logs(thread_id,target,level,feedback_log_body) VALUES (?,?,?,?)",
            [
                (
                    CANARY,
                    "codex_core::responses_retry",
                    "WARN",
                    CANARY + " retrying response stream retries=2 delay=153ms",
                ),
                (
                    CANARY,
                    "codex_models_manager::manager",
                    "ERROR",
                    "failed to refresh available models: request timed out " + CANARY,
                ),
                (CANARY, "other", "WARN", "retrying response stream retries=8 delay=8ms"),
            ],
        )
        native.commit()
        watcher.log()
        watcher.log()
        retries = [r for r in records(home) if r["event"] == "retry"]
        assert len(retries) == 1 and retries[0]["retry"] == 2 and retries[0]["delay_ms"] == 153
        assert records(home)[-1]["event"] == "models_timeout"
        thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
        native.execute(
            "INSERT INTO logs(thread_id,target,level,feedback_log_body,ts) VALUES (?,?,?,?,?)",
            (
                thread,
                "codex_core::responses_retry",
                "WARN",
                "retrying response stream turn_id=" + turn + " retries=1 delay=80ms",
                int(time.time()) - 5,
            ),
        )
        native.commit()
        watcher.log()
        watcher.attach(thread, turn, audit.sig("resp_fake"), "test", "sampling", set())
        watcher.evidence.record("resp_fake", ["test"], [])
        watcher.resolve()
        watcher.check_retries()
        assert records(home)[-1]["event"] == "after_retry" and not watcher.retry_turns
        privacy(home, (thread, turn))
        watcher.attach(str(uuid.uuid4()), str(uuid.uuid4()), "missing", "test", "sampling", set())
        key = watcher.pending["missing"]
        watcher.pending["missing"] = (*key[:-1], key[-1] - 91)
        info = watcher.poll(force=True)
        assert info["latest"]["status"] == "no_server_response" and not notices
        assert records(home)[-1]["event"] == "no_server_response"
        dashboard.render(home, {"stage": "verified"}, info, j)
        assert "153 ms" in (home / "report.html").read_text(encoding="utf-8")
        privacy(home)
    finally:
        watcher.close()
        native.close()


async def transport(home):
    async def upstream(r):
        mode = r.query.get("mode")
        if mode == "redirect":
            return web.Response(status=302, headers={"Location": "/" + CANARY})
        if mode == "ws":
            ws = web.WebSocketResponse()
            await ws.prepare(r)
            await ws.receive()
            await ws.send_json({"type": "error", "error": {"message": CANARY}, "status": 429})
            await ws.send_json(
                {
                    "type": "response.completed",
                    "response": {"id": "resp_" + CANARY, "status": "completed"},
                }
            )
            await ws.close()
            return ws
        if mode == "sse":
            evt = {"type": "response.failed", "response": {"error": {"message": CANARY}}}
            return web.Response(
                content_type="text/event-stream", text="data: " + json.dumps(evt) + "\n\n"
            )
        if mode == "timeout":
            await asyncio.sleep(0.4)
        return web.Response(
            status=int(r.query.get("code", 200)), headers={"X-Test": CANARY}, text=CANARY
        )

    app = web.Application()
    app.router.add_route("*", relay.BACKEND + "/{action}", upstream)
    sock = relay.bind_port()
    endpoint = "http://127.0.0.1:" + str(sock.getsockname()[1])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.SockSite(runner, sock).start()
    j = diagnostics.Journal(home)
    try:
        with patch.object(relay, "UPSTREAM", endpoint):
            async with (
                relay.client() as c,
                aiohttp.ClientSession(headers={"Authorization": CANARY}) as caller,
            ):
                tr, local = await relay.start(c, audit.Evidence(), journal=j)
                try:
                    base = tr.url + "/models?test=" + CANARY
                    for code in (401, 429, 503, 200):
                        async with caller.get(base + "&code=" + str(code)) as r:
                            assert r.status == code and await r.text() == CANARY
                    responses = tr.url + "/responses?test=" + CANARY
                    async with caller.post(responses + "&mode=sse", data=CANARY) as r:
                        assert CANARY in await r.text()
                    async with caller.get(base + "&mode=redirect") as r:
                        assert r.status == 502
                    try:
                        await caller.ws_connect(responses + "&code=403")
                        raise AssertionError("Expected failed handshake")
                    except aiohttp.WSServerHandshakeError as exc:
                        assert exc.status == 403
                    async with caller.ws_connect(responses + "&mode=ws") as ws:
                        await ws.send_str(CANARY)
                        assert (await ws.receive_json())["status"] == 429
                        assert (await ws.receive_json())["type"] == "response.completed"
                    with patch.object(c, "_timeout", aiohttp.ClientTimeout(sock_read=0.1)):
                        async with caller.get(base + "&mode=timeout") as r:
                            assert r.status == 502
                    # A client error including sensitive text must not be interpolated into logs.
                    with patch.object(c, "request", side_effect=socket.gaierror(CANARY)):
                        async with caller.get(base) as r:
                            assert r.status == 502
                    with patch.object(c, "request", side_effect=ssl.SSLError(CANARY)):
                        async with caller.get(base) as r:
                            assert r.status == 502
                    with patch.object(j, "paths", diagnostics.Journal(home / "absent").paths):
                        async with caller.get(base + "&code=503") as r:
                            assert r.status == 503 and await r.text() == CANARY
                    assert j.dropped == 1
                    privacy(home, (tr.prefix, "127.0.0.1", "resp_"))
                    rows = records(home)
                    assert [r["status"] for r in rows if r["event"] == "http_status"] == [
                        401,
                        429,
                        503,
                    ]
                    assert {r["event"] for r in rows} >= {
                        "timeout",
                        "tls",
                        "dns",
                        "handshake",
                        "redirect",
                    }
                    assert {r["protocol"] for r in rows if r["event"] == "stream_error"} == {
                        "http",
                        "ws",
                    }
                    assert [r["protocol"] for r in rows if r["event"] == "next_success"] == [
                        "http",
                        "ws",
                    ]
                finally:
                    await local.cleanup()
    finally:
        await runner.cleanup()


async def run():
    with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
        offline(Path(one))
        await transport(Path(two))
    print(
        "PASS: diagnostics, local/transport/upstream faults, retries, recovery, privacy, rotation, silent log failure"
    )
