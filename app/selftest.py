import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import uuid

import audit
import collector
import dashboard
import relay
import test_diagnostics
from aiohttp import ClientSession, web


def sample(i, m):
    response = {
        "object": "response",
        "id": "resp_" + str(i),
        "status": "completed",
        "output": [{"id": "msg_" + str(i), "role": "assistant"}],
    }
    if m:
        response["model"] = m
    return {"type": "response.completed", "response": response}


async def tests():
    old = relay.UPSTREAM
    app = web.Application()

    async def ws(r):
        w = web.WebSocketResponse()
        w.headers["x-unrelated-test"] = "ok"
        await w.prepare(r)
        i = 0
        async for m in w:
            i += 1
            obj = sample(
                i,
                {
                    1: "test-requested",
                    2: "test-rerouted",
                    3: None,
                    4: "test-original",
                    5: None,
                }.get(i),
            )
            if i == 4:
                obj["response"]["headers"] = {"openai-model": "test-another"}
            if i == 5:
                obj["response"]["headers"] = {"X-OpenAI-Model": "test-header"}
            await w.send_json(obj)
        return w

    async def sse(r):
        assert await r.read() == b"{}"
        resp = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", "openai-model": "test-sse"}
        )
        await resp.prepare(r)
        data = b"data: " + json.dumps(sample(6, None)).encode() + b"\r\n\r\n"
        await resp.write(data[:12])
        await resp.write(data[12:])
        await resp.write_eof()
        return resp

    app.router.add_get(relay.BACKEND + "/responses", ws)
    app.router.add_post(relay.BACKEND + "/responses", sse)
    sock = relay.bind_port()
    relay.UPSTREAM = "http://127.0.0.1:" + str(sock.getsockname()[1])
    server = web.AppRunner(app, access_log=None)
    await server.setup()
    await web.SockSite(server, sock).start()
    try:
        async with relay.client() as c, ClientSession() as local:
            ev = audit.Evidence()
            tr, runner = await relay.start(c, ev)
            try:
                async with local.ws_connect(tr.url + "/responses") as w:
                    assert w._response.headers["x-unrelated-test"] == "ok"
                    for i in range(1, 6):
                        await w.send_json({"type": "response.create", "model": "test-requested"})
                        data = await w.receive_json()
                        assert data["response"]["id"] == "resp_" + str(i)
                async with local.post(tr.url + "/responses", json={}) as r:
                    assert r.status == 200, (r.status, await r.text())
                    assert b"resp_6" in await r.read()
                assert (
                    await local.get(tr.url + "/responses", headers={"Origin": "http://localhost"})
                ).status == 403
                assert (await local.get("http://" + tr.host + "/bad")).status == 403
                assert tr.calls == 2 and ev.n == 6, (tr.calls, ev.n)
                print("WS/SSE, restricted host and origin tests passed")
            finally:
                await runner.cleanup()
    finally:
        await server.cleanup()
        relay.UPSTREAM = old
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        folder = home / "sessions" / "2000" / "01" / "01"
        folder.mkdir(parents=True)
        orig = relay.CFG
        relay.CFG = home / "config.toml"
        try:
            prev = b'model="x"\n[features]\nother=true\n'
            relay.CFG.write_bytes(prev)
            relay.install(tr.url)
            assert relay.settings()[1]["openai_base_url"] == tr.url
            relay.restore()
            assert relay.CFG.read_bytes() == prev
        finally:
            relay.CFG = orig

        alerts = []

        def uid():
            return str(uuid.uuid4())

        def name(thread):
            return folder / ("rollout-test-" + thread + ".jsonl")

        def append(h, t, i, requested="test-requested", mid=None):
            messages = [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": t}},
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "id": mid or "msg_" + str(i),
                        "phase": "final_answer",
                    },
                },
                {
                    "type": "token_usage_record",
                    "payload": {
                        "response_id": "resp_" + str(i),
                        "thread_id": h,
                        "turn_id": t,
                        "model": requested,
                    },
                },
            ]
            with name(h).open("a", encoding="utf-8") as f:
                for m in messages:
                    f.write(json.dumps(m) + chr(10))

        a, b, c = uid(), uid(), uid()
        append(a, uid(), 100)
        append(b, uid(), 101)
        events = collector.AllSessions(ev, lambda *args: alerts.append(args), home, home)
        initial = events.poll(force=True)
        assert initial["tracked"] == 2 and initial["responses"] == 0 and not alerts
        ta, tb, tc = uid(), uid(), uid()
        append(a, ta, 1)
        append(b, tb, 2)
        append(c, tc, 5, "test-header")
        append(a, uid(), 3)
        append(b, uid(), 4)
        append(a, uid(), 6, "test-sse")
        s = events.poll(force=True)
        assert (
            s["verified_threads"] == 3
            and s["tracked"] == 3
            and s["responses"] == 6
            and s["verified"] == 4
        ), s
        assert alerts == [(b, tb, "test-requested", "test-rerouted")], alerts
        events.signal(b, tb, "test-requested", "test-rerouted")
        assert len(alerts) == 1
        events.signal(a, ta, None, None)
        assert len(alerts) == 2
        append(a, uid(), 7)
        assert events.poll()["latest"]["status"] == "waiting"
        ev.record("resp_7", ["foo"], [audit.sig("wrong-id")])
        assert events.poll()["latest"]["status"] == "message_mismatch" and len(alerts) == 2
        append(b, uid(), 8)
        events.poll()
        ev.record("resp_8", ["test-requested"], [audit.sig("msg_8")])
        assert events.poll()["latest"]["status"] == "verified"
        dashboard.render(home, dict(stage="verified"), events.summary)
        assert "test-rerouted" in (home / "report.html").read_text(encoding="utf8")
        events.close()
        w = collector.AllSessions(ev, lambda *args: alerts.append(args), home, home)
        assert w.poll()["responses"] == 8 and len(alerts) == 2
        append(c, uid(), 9)
        ev.record("resp_9", ["other"], [audit.sig("msg_9")])
        assert w.poll()["responses"] == 9 and len(alerts) == 3
        w.close()
        print(
            "PASS: no history replay, simultaneous existing and new chats incl. first message, delayed match, contradictory responses, event dedup, restart, exact restore"
        )
    await test_diagnostics.run()


if __name__ == "__main__":
    asyncio.run(tests())
