"""Local-only transport. No request/response dumping or secret persistence."""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import socket
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aiohttp
from aiohttp import web
from audit import BASE, HOME, Stream
from multidict import CIMultiDict

logging.disable(logging.CRITICAL)
UPSTREAM = "https://chatgpt.com"
BACKEND = "/backend-api/codex"
NOTE = b"# Codex local model verification / temporary route\n"
CFG = HOME / "config.toml"
STATUS = BASE / "service.json"


def settings():
    b = CFG.read_bytes() if CFG.exists() else b""
    return b, tomllib.loads(b.decode("utf-8-sig"))


def change_cfg(before, after):
    tomllib.loads(after.decode("utf-8-sig"))
    if CFG.is_symlink():
        raise RuntimeError("Refusing to replace a symlink")
    staging = CFG.with_name("config.audit-" + secrets.token_hex(12) + ".tmp")
    try:
        with staging.open("xb") as f:
            f.write(after)
            f.flush()
            os.fsync(f.fileno())
        if (CFG.read_bytes() if CFG.exists() else b"") != before:
            raise RuntimeError("configuration changed")
        os.replace(staging, CFG)
    finally:
        if staging.is_file():
            staging.unlink()


def restore():
    b, c = settings()
    url = c.get("openai_base_url", "")
    if not re.fullmatch(
        r"http://127\.0\.0\.1:\d{1,5}/model-check-[0-9a-f]{40}/backend-api/codex", url
    ):
        return
    bom = b"\xef\xbb\xbf" if b.startswith(b"\xef\xbb\xbf") else b""
    lines = b[len(bom) :].splitlines(keepends=True)
    own = [
        i
        for i, v in enumerate(lines)
        if v.strip().startswith(b"openai_base_url") and url.encode() in v
    ]
    if len(own) != 1:
        raise RuntimeError("configuration moved")
    idx = own[0]
    del lines[idx]
    if idx and lines[idx - 1].strip() == NOTE.strip():
        del lines[idx - 1]
    rest = bom + b"".join(lines)
    if tomllib.loads(rest.decode("utf-8-sig")) != {
        k: v for k, v in c.items() if k != "openai_base_url"
    }:
        raise RuntimeError("other settings touched")
    change_cfg(b, rest)


def install(url):
    b, c = settings()
    if (
        "openai_base_url" in c
        or "chatgpt_base_url" in c
        or c.get("model_provider", "openai") != "openai"
    ):
        raise RuntimeError("another endpoint is configured")
    if not url.startswith("http://127.0.0.1:") or not url.endswith(BACKEND):
        raise ValueError()
    if not owned(url):
        raise ValueError("Invalid local endpoint")
    bom = b"\xef\xbb\xbf" if b.startswith(b"\xef\xbb\xbf") else b""
    change_cfg(b, bom + NOTE + ('openai_base_url = "' + url + '"\n').encode() + b[len(bom) :])


def filtered(h, ws=False):
    blocked = {
        "host",
        "connection",
        "upgrade",
        "proxy-connection",
        "proxy-authorization",
        "proxy-authenticate",
        "keep-alive",
        "te",
        "trailer",
        "transfer-encoding",
    }
    blocked.update(v.strip().lower() for v in h.get("Connection", "").split(","))
    return CIMultiDict(
        (k, v)
        for k, v in h.items()
        if k.lower() not in blocked
        and not k.lower().startswith("sec-websocket-")
        and not (ws and k.lower() == "content-length")
    )


class SSE:
    def __init__(self, stream):
        self.s = stream
        self.buf = b""
        self.lines = []
        self.bytes = 0
        self.disabled = False

    def feed(self, x):
        if self.disabled:
            return
        lines = (self.buf + x).split(b"\n")
        self.buf = lines.pop()
        if len(self.buf) + self.bytes > 32 * 1024 * 1024:
            self.disabled = True
            return
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                self.lines.append(line[5:].lstrip())
                self.bytes += len(line)
            elif not line and self.lines:
                data = b"\n".join(self.lines)
                if data != b"[DONE]":
                    self.s.wire(data)
                self.lines = []
                self.bytes = 0


class Transport:
    def __init__(self, session, evidence, sock):
        self.session = session
        self.evidence = evidence
        self.host = "127.0.0.1:" + str(sock.getsockname()[1])
        self.prefix = "/model-check-" + secrets.token_hex(20)
        self.url = "http://" + self.host + self.prefix + BACKEND
        self.calls = self.failures = self.upgrades = 0
        self.enabled = True

    async def handle(self, r):
        if not self.enabled:
            return web.Response(status=503)
        if (
            r.host != self.host
            or "Origin" in r.headers
            or "Sec-Fetch-Site" in r.headers
            or not r.remote == "127.0.0.1"
            or not r.raw_path.startswith(self.prefix + BACKEND + "/")
            or r.method not in ("POST", "GET", "HEAD", "DELETE", "PUT", "PATCH")
        ):
            return web.Response(status=403)
        sub = r.raw_path[len(self.prefix) :]
        clean = sub.split("?", 1)[0]
        if ".." in clean or "\\" in clean or "%" in clean or "//" in clean or "#" in clean:
            return web.Response(status=400)
        self.calls += 1
        try:
            if r.headers.get("Upgrade", "").lower() == "websocket":
                return await self.ws(r, sub)
            return await self.http(r, sub, clean)
        except aiohttp.WSServerHandshakeError as e:
            self.failures += 1
            return web.Response(status=e.status if 400 <= e.status < 600 else 502)
        except Exception:
            self.failures += 1
            return web.Response(status=502, text="Upstream unavailable")

    async def http(self, r, sub, clean):
        h = filtered(r.headers)
        is_response = clean == BACKEND + "/responses"
        if is_response:
            h["Accept-Encoding"] = "identity"
        async with self.session.request(
            r.method,
            UPSTREAM + sub,
            headers=h,
            data=r.content if r.can_read_body else None,
            allow_redirects=False,
        ) as src:
            if 300 <= src.status < 400 and src.status != 304:
                return web.Response(status=502)
            res = web.StreamResponse(status=src.status, headers=filtered(src.headers))
            await res.prepare(r)
            parse = is_response and src.status == 200 and not src.headers.get("Content-Encoding")
            sse = (
                SSE(Stream(self.evidence, src.headers))
                if parse and src.content_type == "text/event-stream"
                else None
            )
            buf = bytearray() if parse and src.content_type == "application/json" else None
            async for part in src.content.iter_any():
                await res.write(part)
                if sse:
                    sse.feed(part)
                if buf is not None:
                    if len(buf) + len(part) > 32 * 1024 * 1024:
                        buf = None
                    else:
                        buf.extend(part)
            if sse:
                sse.feed(b"\n\n")
            if buf:
                with contextlib.suppress(Exception):
                    Stream(self.evidence, src.headers).feed(
                        {"type": "response.completed", "response": json.loads(buf)}
                    )
            await res.write_eof()
            return res

    async def ws(self, r, sub):
        protocols = [
            v.strip() for v in r.headers.get("Sec-WebSocket-Protocol", "").split(",") if v.strip()
        ]
        async with self.session.ws_connect(
            UPSTREAM.replace("https://", "wss://") + sub,
            headers=filtered(r.headers, True),
            protocols=protocols,
            autoping=True,
            max_msg_size=128 * 1024 * 1024,
            compress=0,
        ) as up:
            down = web.WebSocketResponse(
                protocols=[up.protocol] if up.protocol else [],
                compress=False,
                max_msg_size=128 * 1024 * 1024,
                autoping=True,
            )
            down.headers.extend(filtered(up._response.headers, True))
            await down.prepare(r)
            self.upgrades += 1
            stream = Stream(self.evidence)

            async def pump(src, dest, server):
                async for m in src:
                    if m.type == aiohttp.WSMsgType.TEXT:
                        if server:
                            stream.wire(m.data)
                        await dest.send_str(m.data)
                    elif m.type == aiohttp.WSMsgType.BINARY:
                        if server:
                            stream.wire(m.data)
                        await dest.send_bytes(m.data)
                    elif m.type == aiohttp.WSMsgType.ERROR:
                        break

            jobs = [
                asyncio.create_task(pump(up, down, True)),
                asyncio.create_task(pump(down, up, False)),
            ]
            try:
                await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                await down.close()
            return down


def bind_port(port=0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    sock.setblocking(False)
    return sock


def no_redirect(t, ctx, params):
    raise ValueError("unexpected redirect")


def client():
    trace = aiohttp.TraceConfig()

    async def deny(t, ctx, params):
        no_redirect(t, ctx, params)

    trace.on_request_redirect.append(deny)
    return aiohttp.ClientSession(
        auto_decompress=False,
        trust_env=False,
        cookie_jar=aiohttp.DummyCookieJar(),
        trace_configs=[trace],
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=600),
        skip_auto_headers={"User-Agent", "Accept-Encoding", "Content-Type", "Accept"},
    )


async def start(sess, ev, endpoint=None):
    if endpoint and not owned(endpoint):
        raise ValueError("unexpected route")
    sock = bind_port(int(endpoint.split(":")[2].split("/")[0]) if endpoint else 0)
    tr = Transport(sess, ev, sock)
    if endpoint:
        tr.prefix = endpoint.split(tr.host, 1)[1][: -len(BACKEND)]
        tr.url = endpoint
    app = web.Application(client_max_size=128 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", tr.handle)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=4, auto_decompress=False)
    await runner.setup()
    await web.SockSite(runner, sock).start()
    return tr, runner


def owned(url):
    return bool(
        re.fullmatch(
            r"http://127[.]0[.]0[.]1:[0-9]{1,5}/model-check-[0-9a-f]{40}/backend-api/codex",
            url or "",
        )
    )
