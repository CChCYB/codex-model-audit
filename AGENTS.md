# Codex Model Audit 协作说明

此仓库是 Windows 本机 Codex 核验工具的发布源码。使用说明在 README.md，数据流和回退步骤在 SECURITY.md。

- 仅阅读或下载时不执行安装。用户要求安装时，先阅读上述文件，检查 Windows、Python 3.11+、tkinter 和登录方式。用户已明确同意本机转发和登录启动时，可直接在仓库根目录执行 `py -3 -IB manage.py install --accept --startup`。未要求自动启动时省略 `--startup`。
- 运行 `py -3 -IB manage.py status` 检查状态，再运行 `py -3 -IB manage.py test`。没有 py 时可换成经过版本检查的 python。若检测到已有安装或自定义地址，保留已有配置，说明具体情况。
- 不要代发真实消息、强行关闭 Codex、导出登录凭据或展示完整配置。安装后说明需要在任务结束后重开 Codex，收到新回复后再检查本机报告。离线测试成功不能代替真实会话验证。
- 修改源码时只用隔离环境运行测试。真实核验记录、配置、虚拟环境、登录启动快捷方式和安装目录均不得提交。
