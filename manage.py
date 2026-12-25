"""Windows setup and controls. No configuration is touched by downloading the repository."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
import venv
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
DEST = HOME / "model-audit"
MARK = DEST / ".installed"
PY = DEST / ".venv" / "Scripts" / "python.exe"
PYW = PY.with_name("pythonw.exe")
APP = DEST / "app"
PROGRAMS = (
    "audit",
    "collector",
    "control",
    "dashboard",
    "diagnostics",
    "popup",
    "relay",
    "selftest",
    "test_diagnostics",
    "supervisor",
    "worker",
)
PRODUCT = "codex-model-audit-release-1"


class Problem(Exception):
    pass


def run(args):
    subprocess.run(args, check=True)


def owned():
    return MARK.is_file() and MARK.read_text(encoding="ascii").strip() == PRODUCT


def metadata():
    try:
        return json.loads((DEST / "service.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def live(s):
    return s.get("stage") in ("watching", "verified") and 0 <= time.time() - s.get("time", 0) < 8


def check_home():
    if not HOME.is_dir():
        raise Problem("请先用 ChatGPT 账号启动 Codex，再执行安装。")
    if any(os.environ.get(n) for n in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")):
        raise Problem("检测到 API 密钥或自定义服务环境变量。本工具只支持默认的 ChatGPT 登录模式。")
    file = HOME / "config.toml"
    if file.is_symlink() or DEST.is_symlink():
        raise Problem("不支持将配置或安装目录重定向到符号链接。")
    config = tomllib.loads(file.read_text(encoding="utf-8-sig")) if file.is_file() else {}
    if (
        config.get("model_provider", "openai") != "openai"
        or config.get("forced_login_method") == "api"
        or any(k in config for k in ("openai_base_url", "chatgpt_base_url", "profile"))
    ):
        raise Problem("检测到其他服务地址、提供方或配置档，已保留现有设置并停止安装。")


# Use the current user's normal Startup folder. Never overwrite another program's shortcut.
LINK_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$folder=[Environment]::GetFolderPath('Startup')
if (-not $folder) { throw 'No Startup folder' }
$path=Join-Path $folder 'Codex Model Audit.lnk'
$exe=$env:MODEL_AUDIT_EXE
$work=$env:MODEL_AUDIT_DIR
$arguments='-IB "' + (Join-Path $work 'app\supervisor.py') + '" login'
$ws=New-Object -ComObject WScript.Shell
$present=Test-Path -LiteralPath $path
$link=$ws.CreateShortcut($path)
if ($present -and (($link.TargetPath -ne $exe) -or ($link.Arguments -ne $arguments))) {
    if ($env:MODEL_AUDIT_OP -eq 'status') {Write-Output 'foreign';exit 0}
    throw 'A different shortcut already exists'
}
switch ($env:MODEL_AUDIT_OP) {
    'status' { if ($present){ Write-Output 'enabled' } else { Write-Output 'absent' } }
    'enable' {
        if(-not $present) {
            $link.TargetPath=$exe
            $link.Arguments=$arguments
            $link.Description='Codex Model Audit - local response check'
            $link.WorkingDirectory=$work
            $link.Save()
        }
        $saved=$ws.CreateShortcut($path)
        if($saved.TargetPath -ne $exe -or $saved.Arguments -ne $arguments){throw 'Shortcut verification failed'}
    }
    'remove' { if ($present){ Remove-Item -LiteralPath $path -ErrorAction Stop } }
}
"""


def shortcut(action):
    env = dict(
        os.environ, MODEL_AUDIT_DIR=str(DEST), MODEL_AUDIT_EXE=str(PYW), MODEL_AUDIT_OP=action
    )
    ps = (
        Path(os.environ["SystemRoot"])
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    result = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-Command", LINK_SCRIPT],
        env=env,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=20,
    )
    if result.returncode:
        raise Problem("启动项操作失败，可能有同名快捷方式。未覆盖其他程序的快捷方式。")
    return result.stdout.decode("ascii", errors="replace").strip()


def status():
    info = metadata()
    print("服务运行中" if live(info) else "未检测到活跃服务")
    print("已暂停" if (DEST / "paused").exists() else "未暂停")
    print("登录快捷方式", shortcut("status"))
    print(
        "已发现话题",
        int(info.get("tracked", 0)),
        "已核验响应",
        int(info.get("verified", 0)),
        "待匹配",
        int(info.get("pending", 0)),
        "重路由提醒",
        int(info.get("alerts", 0)),
    )
    if (DEST / "report.html").exists():
        print("报告位置  CODEX_HOME 下的 model-audit/report.html")
    if info.get("diagnostics_version"):
        print(
            "本次运行的异常及重试记录",
            int(info.get("diagnostic_events", 0)),
            "日志写入失败",
            int(info.get("diagnostic_write_errors", 0)),
        )
    return 0 if live(info) else 1


def control(op):
    if not owned() or not PY.exists():
        raise Problem("此位置没有本发布版管理的安装，未改动现有文件。")
    run([str(PY), "-IB", str(APP / "control.py"), op])


def launchers():
    for action in ["start", "stop", "status", "report", "uninstall"]:
        command = (
            '@echo off\r\nchcp 65001 >nul\r\n"%~dp0.venv\\Scripts\\python.exe" -IB "%~dp0manage.py" '
            + action
            + "\r\n"
        )
        if action != "report":
            command += "pause\r\n"
        (DEST / (action + ".cmd")).write_bytes(command.encode("ascii"))


def setup(args):
    if DEST.exists() and not owned():
        raise Problem("检测到同名目录或其他版本，不会覆盖。请先核实已有安装。")
    if owned() and live(metadata()):
        print("已在运行，未重复安装。")
        return status()
    check_home()
    print(
        "仅适用于使用 ChatGPT 登录的本机 Codex。程序会修改当前用户的 openai_base_url，"
        "本机进程将处理认证头、请求和响应，并把请求转给官方 Codex 服务。"
        "仅保存核验元数据和脱敏诊断日志。"
        + ("本次还会创建登录启动快捷方式。" if args.startup else "本次不新增登录启动项。")
    )
    if not args.accept and input("确认安装并启动？ [y/N] ").strip().lower() not in ("y", "yes"):
        raise Problem("已取消，未安装。")
    if args.startup and shortcut("status") == "foreign":
        raise Problem("已存在其他同名启动项，未覆盖。")
    if not DEST.exists():
        DEST.mkdir()
        MARK.write_text(PRODUCT, encoding="ascii")
    APP.mkdir(exist_ok=True)
    if not PY.exists():
        print("正在创建独立 Python 环境。", flush=True)
        venv.EnvBuilder(with_pip=True).create(DEST / ".venv")
    print("正在从 PyPI 安装依赖。", flush=True)
    run(
        [
            str(PY),
            "-IB",
            "-m",
            "pip",
            "--isolated",
            "install",
            "--disable-pip-version-check",
            "--index-url",
            "https://pypi.org/simple",
            "--only-binary=:all:",
            "-r",
            str(SOURCE / "requirements.txt"),
        ]
    )
    run([str(PY), "-IB", "-c", "import tkinter,sqlite3,aiohttp,multidict"])
    for n in PROGRAMS:
        name = n + ".py"
        if APP != SOURCE / "app":
            shutil.copyfile(SOURCE / "app" / name, APP / name)
    for name in ("manage.py", "README.md", "SECURITY.md", "requirements.txt"):
        if SOURCE != DEST:
            shutil.copyfile(SOURCE / name, DEST / name)
    launchers()
    run([str(PY), "-IB", str(APP / "selftest.py")])
    try:
        control("start")
        if args.startup:
            shortcut("enable")
    except Exception:
        control("stop")
        raise
    print("请等正在执行的任务结束后退出并重开 Codex，在任意话题发一条新消息，再查看报告。")
    return status()


def main():
    cli = argparse.ArgumentParser(description="Codex Model Audit · Windows")
    cli.add_argument(
        "action", choices=["install", "start", "stop", "status", "report", "uninstall", "test"]
    )
    cli.add_argument(
        "--startup", action="store_true", help="安装时为当前 Windows 用户创建登录快捷方式"
    )
    cli.add_argument("--accept", action="store_true", help="已明确同意本机转发及修改 Codex 配置")
    args = cli.parse_args()
    if os.name != "nt":
        raise Problem("安装和维护命令仅支持 Windows。")
    if args.action == "install":
        return setup(args)
    if args.action == "status":
        return status()
    if not owned():
        raise Problem("未找到此发布版的安装，已有配置保持不变。")
    if args.action == "report":
        if not (DEST / "report.html").is_file():
            raise Problem("暂无报告，请检查服务状态。")
        os.startfile(str(DEST / "report.html"))
    elif args.action == "test":
        run([str(PY), "-IB", str(APP / "selftest.py")])
    elif args.action == "uninstall":
        control("stop")
        if shortcut("status") == "enabled":
            shortcut("remove")
        print(
            "已停用转发并移除本程序的登录启动项。文件和核验记录留在原目录，可按 README 手动清理。"
        )
    else:
        control(args.action)
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except Problem as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
    except (Exception, KeyboardInterrupt) as exc:
        print(
            "操作未完成，请检查 Python 环境、依赖和配置文件。错误类别",
            type(exc).__name__,
            file=sys.stderr,
        )
        sys.exit(2)
