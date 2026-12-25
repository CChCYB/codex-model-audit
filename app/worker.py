"""Serve Codex on the user's existing loopback route and independently audit all local chats."""

import asyncio
import contextlib
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import collector
import dashboard
import diagnostics
import relay
from audit import BASE, Evidence, save

DISABLED = BASE / "paused"


def notify(thread, turn, src, dst):
    # Only the short session identifier and the two model labels are displayed.
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [
                str(Path(sys.executable).with_name("pythonw.exe")),
                "-IB",
                str(HERE / "popup.py"),
                thread[:8] + "..." + thread[-6:],
                src or "-",
                dst or "-",
            ],
            cwd=HERE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def write(path, data):
    try:
        save(path, data)
    except OSError:
        pass


async def serve(endpoint, journal):
    ev = Evidence()
    watch = collector.AllSessions(ev, notify, journal=journal)
    info = watch.poll(force=True)
    started = int(time.time())
    async with relay.client() as sess:
        for n in range(70):
            try:
                tr, runner = await relay.start(sess, ev, endpoint, journal)
                break
            except OSError:
                if n == 0:
                    journal.record("bind", stage="start")
                if n == 69 or not endpoint:
                    raise
                await asyncio.sleep(0.2)
        try:
            try:
                _, cfg = relay.settings()
                if DISABLED.exists():
                    return
                if not cfg.get("openai_base_url"):
                    relay.install(tr.url)
                elif cfg["openai_base_url"] != tr.url:
                    raise RuntimeError("Endpoint changed")
            except Exception:
                journal.record("config", stage="start")
                raise
            journal.record("started", stage="start")
            next_status = next_page = 0
            last = None
            issues = 0
            while not DISABLED.exists() and not (BASE / "cycle").exists():
                t = time.monotonic()
                try:
                    info = watch.poll()
                    issues = 0
                except Exception as ex:
                    issues += 1
                    if issues == 1:
                        journal.record("collector")
                    write(
                        BASE / "health.json",
                        dict(problem=type(ex).__name__, time=int(time.time())),
                    )
                    if issues > 10:
                        raise
                if t >= next_status:
                    status = dict(
                        version=2,
                        pid=os.getpid(),
                        launch_ns=int(os.environ.get("MODEL_AUDIT_LAUNCH_NS", "0")),
                        stage="verified" if info["verified"] else "watching",
                        scope="all_local_sessions",
                        time=int(time.time()),
                        started=started,
                        deadline=None,
                        tracked=info["tracked"],
                        calls=tr.calls,
                        websockets=tr.upgrades,
                        upstream_errors=tr.failures,
                        diagnostics_version=1,
                        diagnostic_events=journal.errors,
                        diagnostic_write_errors=journal.dropped,
                        server_completed=ev.n,
                        verified=info["verified"],
                        verified_threads=info["verified_threads"],
                        pending=len(watch.pending),
                        unreadable=watch.problem,
                        alerts=info["alert_count"],
                    )
                    write(BASE / "service.json", status)
                    write(
                        BASE / "alerts-state.json",
                        dict(
                            version=2,
                            state="watching",
                            time=int(time.time()),
                            pid=os.getpid(),
                            scope="all_local_sessions",
                            checked=info["verified"],
                            alerts=info["alert_count"],
                        ),
                    )
                    next_status = t + 1
                if info is not last:
                    write(BASE / "result.json", info)
                    last = info
                if t >= next_page:
                    with contextlib.suppress(Exception):
                        dashboard.render(BASE, status, info, journal)
                    next_page = t + 6
                await asyncio.sleep(0.38)
            tr.enabled = False
        finally:
            await runner.cleanup()
            try:
                info = watch.poll(force=True)
                write(BASE / "result.json", info)
                journal.record("stopped", stage="stop")
                dashboard.render(BASE, {"stage": "stopped"}, info, journal)
            finally:
                watch.close()


if __name__ == "__main__":
    journal = diagnostics.Journal(BASE)
    try:
        endpoint = sys.stdin.readline().strip() or None
        asyncio.run(serve(endpoint, journal))
    except Exception as ex:
        journal.record("worker", stage="stop")
        write(BASE / "health.json", dict(problem=type(ex).__name__, time=int(time.time())))
        sys.exit(1)
