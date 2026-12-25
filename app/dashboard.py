import html
import os
import time

from diagnostics import EVENTS, LABELS


def esc(s):
    return html.escape(str(s or "—"))


def render(base, stat, summary, journal=None):
    status = {
        "verified": "已核验",
        "waiting": "等待匹配",
        "message_mismatch": "消息不匹配",
        "model_missing": "未返回型号",
        "no_server_response": "无服务端证据",
        "invalid_or_conflicting": "证据冲突",
        "ambiguous": "关联不唯一",
    }
    phase = {"sampling": "中间请求", "final_answer": "最终答复", "commentary": "进度回复"}

    def row(values):
        return "<tr>" + "".join("<td>" + esc(v) + "</td>" for v in values) + "</tr>"

    def short(t):
        return t[:8] + "…" + t[-6:]

    def timestamp(t):
        if not t:
            return ""
        from datetime import datetime

        return (
            datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M:%S")
        )

    def table(title, heads, items):
        return (
            "<section><h2>"
            + title
            + "</h2><table><thead><tr>"
            + "".join("<th>" + h + "</th>" for h in heads)
            + "</tr></thead><tbody>"
            + "".join(row(i) for i in items)
            + "</tbody></table></section>"
        )

    active = stat.get("stage") not in ("restored", "stopped", "error")
    page = """<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <title>Codex · 本机会话核验</title>"""
    if active:
        page += '<meta http-equiv="refresh" content="10">'
    page += """<style>body{font:15px/1.6 "Microsoft YaHei",sans-serif;color:#1d3244;background:#eff4f7;margin:3vw auto;max-width:1110px;padding:0 18px}
    main,section{padding:20px 25px;background:white;border:1px solid #dce5ea;border-radius:14px;margin-bottom:20px;overflow:auto}
    h1,h2{margin:0 0 12px}h1{font-size:25px}h2{font-size:18px}aside{display:flex;gap:30px;flex-wrap:wrap}
    aside div{padding:8px 16px;background:#f3f8f8;flex:1;min-width:120px;border-radius:10px}
    b{font-size:24px;display:block;color:#136459}small,p{color:#516878} table{width:100%;border-collapse:collapse;white-space:nowrap;text-align:left}
    td,th{padding:9px 12px;font-size:14px;border-bottom:1px solid #e6ebf0}th{background:#f5f8f9;color:#475c6c}
    td:first-child{font-family:Consolas,monospace}</style><main><small>CODEX　/　当前 Windows 用户</small><h1>本机会话核验</h1><aside>"""
    for label, k in [
        ("正在监听的会话", "tracked"),
        ("有已核验响应的会话", "verified_threads"),
        ("核验通过的响应", "verified"),
        ("重路由提醒", "alert_count"),
    ]:
        page += "<div>" + label + "<b>" + str(summary[k]) + "</b></div>"
    page += "</aside><p>监听旧话题的新增请求和新话题。没有新请求的话题不会产生核验结果。仅在确认发生重路由时提醒。</p>"
    page += (
        "<small>"
        + ("运行中" if active else "已停止")
        + "　最近更新 "
        + time.strftime("%Y-%m-%d %H:%M:%S")
        + "　时间为本机时间，更新停止时请检查程序。</small></main>"
    )
    if summary["alerts"]:
        page += table(
            "最近的重路由",
            ["会话", "时间", "请求型号", "服务端型号"],
            [
                (short(r["thread"]), timestamp(r["time"]), r["source"], r["target"])
                for r in summary["alerts"]
            ],
        )
    if journal is not None:
        stages = {
            "start": "启动",
            "stop": "停止",
            "connect": "连接",
            "read": "接收",
            "write": "发送",
            "stream": "响应流",
            "client": "客户端",
            "check": "核验",
        }

        def diagnostic_row(r):
            details = []
            if "status" in r:
                details.append("状态码 " + str(r["status"]))
            if "retry" in r:
                details.append("第 " + str(r["retry"]) + " 次重试")
            if "delay_ms" in r:
                details.append("计划等待 " + str(r["delay_ms"]) + " ms")
            if "elapsed_ms" in r:
                label = "距首次异常 " if r["event"] == "next_success" else "耗时 "
                details.append(label + str(r["elapsed_ms"]) + " ms")
            target = {
                "audit": "核验程序",
                "responses": "模型响应",
                "models": "模型列表",
                "other": "其他接口",
            }[r["target"]]
            if r["protocol"] != "internal":
                target += " / " + r["protocol"].upper()
            return (
                timestamp(r["time"]),
                LABELS[r["area"]],
                target,
                stages[r["stage"]],
                EVENTS[r["event"]][1],
                " · ".join(details),
            )

        page += table(
            "最近诊断 · 仅本机记录",
            ["时间", "观察位置", "接口", "阶段", "事件", "详情"],
            [diagnostic_row(r) for r in reversed(journal.recent)],
        )
        page += (
            "<p>仅列出本次运行最近 12 条。完整记录见安装目录的 diagnostics*.jsonl。"
            "同类后续成功只代表相同接口类别和协议再次成功。超时和重试无法单独确定故障原因。"
            "日志写入失败 " + str(journal.dropped) + " 次。</p>"
        )
    page += table(
        "最近回复",
        ["会话", "时间", "类型", "请求型号", "服务端型号", "核验结果"],
        [
            (
                short(r["thread"]),
                timestamp(r["time"]),
                phase[r["phase"]],
                r["requested_model"],
                r["server_model"],
                status[r["status"]],
            )
            for r in reversed(summary["replies"][-24:])
        ],
    )
    page += table(
        "会话覆盖情况",
        ["会话", "监听状态", "最近响应", "响应数", "核验通过"],
        [
            (
                short(s["thread"]),
                "监听中" if s["active"] else "已归档或离线",
                timestamp(s["last_time"]),
                str(s["responses"]),
                str(s["verified"]),
            )
            for s in summary["threads"]
        ],
    )
    page += "<small>仅保存本机核验元数据和脱敏诊断记录，不展示会话内容。</small></html>"
    tmp = base / "report.html.next"
    tmp.write_text(page, encoding="utf-8")
    os.replace(tmp, base / "report.html")
