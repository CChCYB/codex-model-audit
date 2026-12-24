# Codex Model Audit

Windows 上的 Codex 模型重路由提醒工具。旧话题继续聊天、新话题第一条消息都能自动纳入。正常时保持安静，检测到重路由时才显示桌面提醒。

[下载 ZIP](https://github.com/CChCYB/codex-model-audit/archive/refs/heads/main.zip) · [版本发布](https://github.com/CChCYB/codex-model-audit/releases) · [数据与安全说明](SECURITY.md)

## 下载后怎么用

**适用环境**　Windows 10 / 11、Python 3.11 或更高版本（含 tkinter、pip 和 venv），以及已用 ChatGPT 账号登录、使用默认 OpenAI 服务的本机 Codex。请先启动一次 Codex。首次安装需要联网下载 Python 依赖。

**安装前请了解**　第三方工具，与 OpenAI 无隶属关系。它会修改当前用户 Codex 的 `openai_base_url`，让模型请求经过本机回环地址，再转发给官方服务。认证头和对话内容会经过转发进程内存。仅在自己信任的电脑上使用。使用 API 密钥、第三方服务地址或受管网关的用户请勿安装。

### 方法一　让 Codex 完成安装

确认接受以上影响后，把下方整段发给 Windows 上的 Codex。工具会安装到当前用户目录，下面的指令也会启用登录自动启动。

```text
请从 https://github.com/CChCYB/codex-model-audit 下载最新版到一个独立目录。
先阅读 README.md 和 SECURITY.md，核对 Windows、Python 3.11+ 和 Codex 的登录方式。
我使用 ChatGPT 登录和默认 OpenAI 服务，同意本机转发、修改当前用户 Codex 配置并添加登录启动项。
如果已经在运行，只检查状态。否则在解压后的仓库根目录运行
py -3 -IB manage.py install --accept --startup
然后执行 py -3 -IB manage.py status 和 py -3 -IB manage.py test。
没有 py 启动器时可改用满足版本要求的 python。遇到其他服务地址或同名安装时不要覆盖。
不要读取或输出我的登录凭据、会话正文及完整配置。不要强制关闭 Codex。
最后告诉我安装结果、报告位置、还需要做什么，以及怎样停用。
```

下载仓库本身不会运行任何程序。安装后请按下方“验证是否生效”操作一次。

### 方法二　手动安装

1. 点击顶部的 **下载 ZIP**，解压到一个新目录。不要在压缩包预览里运行。
2. 缺少 Python 时，先从 [Python 官网](https://www.python.org/downloads/windows/) 安装 Windows 版，保留 pip、Tcl/Tk 和 Python Launcher。
3. 双击 **`install.cmd`**。确认本机转发和登录启动提示后输入 `y` 并回车。脚本创建独立虚拟环境，安装依赖，运行离线自检并启动服务。
4. 如果不想添加登录启动项，在解压目录打开 PowerShell，运行 `py -3 -IB manage.py install`。新安装时省略 `--startup` 就不会创建快捷方式。

### 验证是否生效

1. 等正在执行的任务结束。完全退出 Codex 并重新打开，确保客户端加载新地址。
2. 在旧话题发一条短消息，再新建一个话题发一条短消息。每次真实请求都会正常使用你的模型额度。
3. 打开 **`%USERPROFILE%\.codex\model-audit\report.html`**。设置过 `CODEX_HOME` 时，请改到该目录下的 `model-audit` 文件夹。也可以在下载目录运行 `py -3 -IB manage.py report`。
4. 等回复生成完毕并刷新报告。两个话题各自出现“已核验”的新记录，才表明两条真实响应已经匹配。仅显示“服务运行中”或“监听中”只能说明程序或文件监控已运行。

## 使用与退出

安装目录默认是 `%USERPROFILE%\.codex\model-audit`。安装完成后可以移走下载目录。以下命令可在下载目录或安装目录运行。

| 目的 | 双击安装目录内的文件 | 命令 |
| --- | --- | --- |
| 查看状态 | `status.cmd` | `py -3 -IB manage.py status` |
| 打开本机报告 | `report.cmd` | `py -3 -IB manage.py report` |
| 暂停并恢复直连 | `stop.cmd` | `py -3 -IB manage.py stop` |
| 重新启动 | `start.cmd` | `py -3 -IB manage.py start` |
| 停用并移除本工具的登录启动项 | `uninstall.cmd` | `py -3 -IB manage.py uninstall` |
| 离线自检 | — | `py -3 -IB manage.py test` |

- 使用 `--startup` 时，会在当前 Windows 用户的“启动”文件夹中添加 `Codex Model Audit.lnk`。登录后运行，无需管理员权限。暂停状态会跨登录保留，运行 `start.cmd` 可解除暂停。
- 切换账号、服务提供方或 API 密钥前，先停止核验、恢复直连，再重开 Codex。
- 完整移除时，请先运行 `uninstall.cmd`，确认已恢复直连并退出程序，再按需删除安装目录。为防误删，卸载命令保留程序文件和本地核验记录。

## 原理和范围

Codex 的请求设置和用量记录只能提供请求侧信息。程序从同一条服务端完成响应的型号字段或对应响应头取得报告值，按响应 ID 的 SHA-256 摘要关联本机话题和轮次。两侧都有消息 ID 时再交叉检查。

- 检测到明确重路由事件，或同一响应的请求型号与已核验的服务端型号不同，才提醒。相同话题、相同轮次最多提醒一次。型号别名或快照名称变化也可能引起差异提示。
- 缺失证据、消息不匹配或多个来源冲突时保持静默，在报告中标记原因。核验在响应完成后进行，不给聊天内容添加尾注，也不代发消息或切换模型。
- 范围为当前用户、当前 `CODEX_HOME` 的本地旧话题新增请求及新话题。已归档的话题恢复后可继续监听。历史回复不补验。跳过本机转发、没有本地会话记录的临时请求、其他设备或云端任务无法保证关联。
- 结果代表服务端报告的型号。程序无法独立验证底层权重，也无法证明未上报的路由行为。Codex 客户端版本变化可能改变文件格式或连接方式。

## 常见问题

**没有新记录**　确认选择的是默认 OpenAI 服务、已完成重开、报告更新时间仍在变化。检查 `status.cmd` 的已发现话题数和已核验响应数。不要把完整日志或配置发布到 GitHub。

**显示同名目录或自定义地址冲突**　程序不会覆盖其他安装。先检查现有工具与配置，避免同时运行两套代理。既有独立部署可继续使用，不需要重复安装。

**无法连接 Codex**　先等当前任务结束，再运行 `stop.cmd` 并重开 Codex。若 Python 已损坏，请按 [手动恢复说明](SECURITY.md#手动恢复) 操作。

**需要开发自测**　在隔离的 Python 环境安装 `requirements.txt` 后运行 `python -IB app/selftest.py`。测试使用回环模拟服务和临时文件，覆盖 WebSocket、SSE、新旧话题并发、延迟匹配、证据冲突、提醒去重及配置恢复。无需登录或真实模型额度。

相关官方资料见 [Codex 配置项](https://developers.openai.com/codex/config-reference/)、[App Server 事件](https://developers.openai.com/codex/app-server/#turn-events) 和 [Responses API 的响应字段](https://developers.openai.com/api/reference/resources/responses/methods/retrieve/)。
