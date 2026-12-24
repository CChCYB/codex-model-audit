"""Operator controls for the per-user Codex audit."""

import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from supervisor import BASE, PAUSED, read, restore


def ready():
    s = read(BASE / "service.json")
    return (
        s.get("version") == 2
        and s.get("stage") in ("watching", "verified")
        and 0 <= time.time() - s.get("time", 0) < 7
    )


def launch():
    if not (BASE / ".installed").is_file():
        raise RuntimeError("Run manage.py install first")
    PAUSED.unlink(missing_ok=True)
    if not ready():
        subprocess.Popen(
            [
                str(Path(sys.executable).with_name("pythonw.exe")),
                "-IB",
                str(HERE / "supervisor.py"),
                "start",
            ],
            cwd=BASE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    for _ in range(100):
        if ready():
            print(
                "本机所有话题的核验与重路由提醒已启动。已经打开的客户端若仍直连，请在任务完成后退出并重开 Codex。"
            )
            return 0
        time.sleep(0.25)
    print("启动未完成，请检查 supervisor.json 和 service.json。")
    return 1


def pause():
    PAUSED.touch(exist_ok=True)
    for _ in range(70):
        if not ready():
            break
        time.sleep(0.25)
    if restore():
        print("已恢复直连并暂停登录启动。请在任务结束后重开 Codex。运行“启动核验.cmd”可重新启用。")
        return 0
    print("尚未恢复直连，请检查 config.toml。")
    return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1] == "start":
        sys.exit(launch())
    if sys.argv[1] == "stop":
        sys.exit(pause())
    raise SystemExit("start / stop")
