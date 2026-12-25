"""User logon supervisor. Keep one owner, respect manual pause, retain the working URL on recovery."""

import contextlib
import json
import msvcrt
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import relay
from audit import BASE, save

PAUSED = BASE / "paused"
CYCLE = BASE / "cycle"


def read(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def mark(stage, **kw):
    with contextlib.suppress(OSError):
        save(
            BASE / "supervisor.json",
            dict(time=int(time.time()), stage=stage, pid=os.getpid(), **kw),
        )


def endpoint():
    _, cfg = relay.settings()
    url = cfg.get("openai_base_url")
    if (
        (url and not relay.owned(url))
        or cfg.get("model_provider", "openai") != "openai"
        or "chatgpt_base_url" in cfg
    ):
        raise ValueError("custom provider in use")
    return url


def restore():
    for _ in range(6):
        try:
            relay.restore()
            return True
        except Exception:
            time.sleep(0.4)
    return False


def exclusive(lock):
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def healthy(info, launch):
    # On Windows a venv launcher can spawn a second Python process with a different PID.
    return (
        info.get("version") == 2
        and info.get("launch_ns") == launch
        and 0 <= time.time() - info.get("time", 0) < 6
    )


def supervise(url):
    failures = 0
    while not PAUSED.exists():
        CYCLE.unlink(missing_ok=True)
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "SYSTEMROOT",
                "WINDIR",
                "USERPROFILE",
                "LOCALAPPDATA",
                "TEMP",
                "TMP",
                "APPDATA",
                "SYSTEMDRIVE",
                "PROGRAMFILES",
                "PROGRAMDATA",
                "USERNAME",
                "PATH",
                "PATHEXT",
                "COMSPEC",
                "USERDOMAIN",
            }
        }
        started = time.time()
        launch = time.time_ns()
        env["MODEL_AUDIT_LAUNCH_NS"] = str(launch)
        proc = subprocess.Popen(
            [str(Path(sys.executable).with_name("python.exe")), "-IB", str(HERE / "worker.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=HERE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            proc.stdin.write(((url or "") + "\n").encode("ascii"))
            proc.stdin.close()
            mark("starting", worker=proc.pid)
            last = started
            grace = 0
            while proc.poll() is None:
                time.sleep(0.7)
                s = read(relay.STATUS)
                if healthy(s, launch):
                    last = time.time()
                    if not url:
                        url = endpoint()
                    if time.time() - started > 120:
                        failures = 0
                    if read(BASE / "supervisor.json").get("stage") != "running":
                        mark("running", worker=s["pid"])
                if PAUSED.exists() or CYCLE.exists():
                    if not grace:
                        grace = time.monotonic() + 12
                    if time.monotonic() > grace:
                        break
                elif time.time() - last > 45:
                    # Allow the worker to catch up after a system sleep.
                    time.sleep(3)
                    info = read(relay.STATUS)
                    if healthy(info, launch):
                        last = time.time()
                    else:
                        break
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
        if PAUSED.exists():
            return
        if CYCLE.exists():
            if not url:
                url = endpoint()
            continue
        failures += 1
        if failures >= 3:
            raise RuntimeError("worker restart limit")
        time.sleep(1)
        new = endpoint()
        if new and url and new != url:
            raise ValueError("settings changed")
        url = new or url


def main():
    if PAUSED.exists() or not (BASE / ".installed").is_file():
        return
    with (BASE / "all-sessions.lock").open("a+b") as owner:
        if not exclusive(owner):
            return
        try:
            url = endpoint()
        except ValueError:
            mark("custom_provider")
            return
        try:
            supervise(url)
        finally:
            ok = restore()
            state = "restored" if ok else "restore_error"
            mark(state)
            with contextlib.suppress(OSError):
                save(relay.STATUS, dict(stage=state, version=2, time=int(time.time())))
                save(BASE / "alerts-state.json", dict(state="stopped", time=int(time.time())))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        mark("stopped_on_error", problem=type(e).__name__)
        sys.exit(1)
