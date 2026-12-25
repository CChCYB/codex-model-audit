"""Allowlisted local diagnostics. Never serialize exceptions, requests or response data."""

import json
import os
import socket
import ssl
import time
from collections import deque
from datetime import datetime, timezone

import aiohttp

LIMIT = 1024 * 1024
CHANNELS = {"http", "ws", "internal"}
TARGETS = {"responses", "models", "other", "audit"}
STAGES = {"start", "connect", "read", "write", "stream", "client", "check", "stop"}
LABELS = {
    "local": "本机程序",
    "client": "本机客户端连接",
    "network": "网络 / TLS",
    "upstream": "上游响应",
    "unknown": "原因未定",
    "state": "运行记录",
}
# Each event has a fixed classification. Do not use arbitrary exception strings as codes.
EVENTS = {
    "started": ("state", "转发已启动"),
    "stopped": ("state", "转发已停止"),
    "next_success": ("state", "同类请求后续成功"),
    "after_retry": ("state", "重试后同轮已有核验结果"),
    "bind": ("local", "监听端口失败"),
    "config": ("local", "转发配置异常"),
    "worker": ("local", "工作进程异常退出"),
    "collector": ("local", "会话核验异常"),
    "unreadable": ("local", "本机会话文件读取失败"),
    "client_io": ("client", "客户端连接中断或取消"),
    "dns": ("network", "域名解析失败"),
    "tls": ("network", "TLS 或证书校验失败"),
    "connect_timeout": ("network", "建立连接超时"),
    "connect_failed": ("network", "无法建立连接"),
    "disconnected": ("network", "上游链路中断"),
    "redirect": ("upstream", "重定向已拦截"),
    "http_status": ("upstream", "上游返回错误状态"),
    "handshake": ("upstream", "上游拒绝 WebSocket 握手"),
    "stream_error": ("upstream", "上游返回错误事件"),
    "incomplete": ("upstream", "上游返回未完成事件"),
    "timeout": ("unknown", "等待超时"),
    "interrupted": ("unknown", "响应流未正常完成"),
    "relay_error": ("unknown", "转发期间发生未分类异常"),
    "retry": ("unknown", "Codex 报告响应重试"),
    "models_timeout": ("unknown", "Codex 刷新模型列表超时"),
    "no_server_response": ("unknown", "90 秒内无匹配的响应证据"),
    "message_mismatch": ("unknown", "消息标识不匹配"),
    "model_missing": ("unknown", "未收到型号字段"),
    "invalid_or_conflicting": ("unknown", "型号证据冲突或无效"),
    "ambiguous": ("unknown", "响应无法唯一关联"),
}


class RedirectBlocked(ValueError):
    pass


def classify(exc, client=False):
    """Identify the observed failure point, without guessing who caused a timeout."""
    if client:
        return (
            "client_io"
            if isinstance(exc, (OSError, aiohttp.ClientConnectionError))
            else "relay_error"
        )
    if isinstance(exc, RedirectBlocked):
        return "redirect"
    if isinstance(exc, (aiohttp.ClientConnectorDNSError, socket.gaierror)):
        return "dns"
    if isinstance(exc, (ssl.SSLError, aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch)):
        return "tls"
    if isinstance(exc, aiohttp.ConnectionTimeoutError):
        return "connect_timeout"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (aiohttp.ClientConnectorError, ConnectionRefusedError)):
        return "connect_failed"
    if isinstance(
        exc, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, ConnectionError)
    ):
        return "disconnected"
    return "relay_error"


class Journal:
    """One writer per worker. No popups, no network access, bounded history."""

    def __init__(self, base):
        self.paths = [
            base / name
            for name in ("diagnostics.jsonl", "diagnostics.1.jsonl", "diagnostics.2.jsonl")
        ]
        self.recent = deque(maxlen=12)
        self.pending = {}
        self.dropped = 0
        self.errors = 0

    def record(
        self,
        event,
        target="audit",
        protocol="internal",
        stage="check",
        *,
        status=None,
        elapsed_ms=None,
        retry=None,
        delay_ms=None,
    ):
        try:
            if (
                event not in EVENTS
                or target not in TARGETS
                or protocol not in CHANNELS
                or stage not in STAGES
            ):
                return
            area = EVENTS[event][0]
            row = {
                "time": datetime.now(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
                "area": area,
                "event": event,
                "target": target,
                "protocol": protocol,
                "stage": stage,
            }
            for key, value, low, high in (
                ("status", status, 100, 599),
                ("elapsed_ms", elapsed_ms, 0, 86_400_000),
                ("retry", retry, 1, 100),
                ("delay_ms", delay_ms, 0, 3_600_000),
            ):
                if type(value) is int and low <= value <= high:
                    row[key] = value
            if area != "state":
                self.errors += 1
            self.recent.append(row)
            data = (json.dumps(row, separators=(",", ":")) + "\n").encode("ascii")
            current, older, oldest = self.paths
            if any(p.is_symlink() for p in self.paths):
                raise OSError
            if current.exists() and current.stat().st_size + len(data) > LIMIT:
                if older.exists():
                    os.replace(older, oldest)
                os.replace(current, older)
            with current.open("ab") as out:
                out.write(data)
        except Exception:
            # A full disk or locked log must never interrupt a response or trigger a popup.
            self.dropped += 1

    def problem(self, event, target, protocol, stage, **values):
        self.pending.setdefault((target, protocol), time.monotonic())
        self.record(event, target, protocol, stage, **values)

    def success(self, target, protocol):
        since = self.pending.pop((target, protocol), None)
        if since is not None:
            self.record(
                "next_success",
                target,
                protocol,
                "stream",
                elapsed_ms=int((time.monotonic() - since) * 1000),
            )


class Exchange:
    """Observe one HTTP exchange or a persistent WebSocket without storing identifiers."""

    def __init__(self, journal, target, protocol):
        self.journal = journal
        self.target = target
        self.protocol = protocol
        self.started = time.monotonic()
        self.stage = "connect"
        self.failed = False
        self.completed = False

    def fault(self, event, status=None, stage=None):
        self.failed = True
        if self.journal is not None:
            self.journal.problem(
                event,
                self.target,
                self.protocol,
                stage or self.stage,
                status=status,
                elapsed_ms=int((time.monotonic() - self.started) * 1000),
            )

    def success(self):
        if self.journal is not None:
            self.journal.success(self.target, self.protocol)
        self.started = time.monotonic()
        self.completed = True
        self.failed = False

    def observe(self, kind, status=None):
        if kind == "response.created":
            self.started = time.monotonic()
            self.failed = False
            self.completed = False
        elif kind == "response.completed":
            self.success()
        elif kind in ("error", "response.failed", "response.incomplete"):
            self.fault(
                "incomplete" if kind == "response.incomplete" else "stream_error", status, "stream"
            )
