# Mobile Agent Platform

一个开放、可扩展的 Android 智能体操作与测试平台。

[English](README.md) · [参与贡献](CONTRIBUTING.md) · [路线图](ROADMAP.md) · [安全说明](SECURITY.md)

> 当前状态：`v0.1.0` 源码预览版。在 `v1.0` 之前，API 与插件接口可能调整。

## 能做什么

- 通过本地网页与 Android 设备进行交互式操作。
- 通过 MCP Server 提供 Android 观察和动作工具。
- 从 Excel 用例表执行可重复的移动端测试，并生成证据与结果报告。
- 支持 Anthropic、Kimi 兼容服务和自定义 Claude 兼容端点。
- 提供简洁的插件机制和内置示例插件。
- 提供可审计的 Windows Companion 源码构建脚本；仓库不提交预编译二进制。

## 环境要求

- Python 3.10–3.12（构建 Windows Companion 需 Python 3.12 x64）
- Android SDK Platform-Tools（`adb`）
- 已启用 USB 调试的 Android 设备
- 一个受支持的 Claude 兼容模型服务凭据

## 快速开始

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"
mobile-agent-platform-web
```

打开 `http://127.0.0.1:8000`，连接一台 Android 设备，并在设置中配置模型服务。API Key 仅保存在进程内存中，应用不会将其写入磁盘。

只使用 MCP Server：

```bash
mobile-agent-platform-mcp
```

## 模型服务

当前智能体运行时使用 Claude 兼容适配器，界面支持 Anthropic、Kimi 兼容预设和自定义 Claude 兼容端点。模型服务是可替换的适配层，不与底层设备工具绑定。

## 插件

插件可通过 `mobile_agent_platform.plugins` 入口组添加智能体工具及可选设置接口。最小示例位于 [`mobile_agent_platform/plugins/example`](mobile_agent_platform/plugins/example)。

## Excel 测试套件

运行器读取 `.xlsx` 测试套件并输出完整留证。常用列包括序号、操作、观测点和预期结果。可生成一个中性示例：

```bash
python examples/create_example_suite.py
```

## Windows Companion

源码构建脚本位于 `mobile_agent_platform/companion`。请单独下载并校验官方 Windows Android SDK Platform-Tools，再在 Windows 10/11 x64 上运行 PowerShell 构建脚本。详见 [Windows 构建说明](mobile_agent_platform/companion/E2E-WINDOWS10.md)。

## 参与社区

提交 PR 前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。社区行为规范见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)，治理方式与维护者职责见 [GOVERNANCE.md](GOVERNANCE.md)。

## 许可证

项目采用 [Apache License 2.0](LICENSE)，另请参阅 [NOTICE](NOTICE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
