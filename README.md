<p align="center"><img src="desktop/brand/xiaotuan.png" width="104" alt="小团的大熊猫图标"></p>

# 小团 · Xiaotuan

**基于 Hermes 的云端个人助理。** 在一个窗口交代多件事，分别查看进度，随时回到之前的话题。小团还会跟进承诺和截止日期，生成带有依据的回顾，在执行受控操作前请求审批。

[English](README.en.md) · [本地演示](#本地演示) · [系统设计](docs/architecture.md) · [测试与联验](docs/testing.md) · [Windows](desktop/README.md) · [Android](android/README.md)

![小团桌面端的主会话将一条消息分成评审议程和露营计划，并显示未读结果](docs/images/desktop.png)

*从固定版本 Hermes Desktop 源码构建的渲染界面。截图使用合成数据。*

## 本地演示

在仓库根目录使用 Python 3.10 或更新版本。演示只依赖 Python 标准库，不需要模型密钥、服务器、Go 或 Android SDK。

```sh
python -B demo.py
```

在浏览器打开终端显示的本机地址，粘贴当次临时令牌，依次发送两条消息。

> 准备明天的评审提纲，另列周末骑行清单

> 给评审加一条风险检查

第一条产生两个二级会话。第二条会接续评审，骑行清单保持独立。主会话展示去向和预览，结果按返回时间排列。打开一个话题只会清除该话题的未读点。

这个入口运行真实的 HTTP 服务、会话引擎、SQLite 账本与 Web 页面，路由和回复由脚本提供。只监听本机，按 Ctrl+C 退出后清理临时数据。请使用虚构内容。运行 `python -B demo.py --check` 可以在终端完成同一流程的自动核对。

<details>
<summary>查看本地 Web 演示截图</summary>

![Web 演示中生成了两份独立的结果](docs/images/web-demo.png)

</details>

## 做了哪些扩展

| 能力 | 行为 | 代码 |
| --- | --- | --- |
| 智能会话 | 一个主入口，独立任务并行、同话题排队。可手动指定、改派、归档和追问 | [调度](engine.py) · [会话目录](inbox.py) |
| 长期记忆 | 保存来源和时间，按需检索。用户可以更正、遗忘或限制哪些对话可被使用 | [记忆](assistant/memory.py) · [来源](assistant/provenance.py) |
| 主动跟进 | 跟进事项、目标、等待和截止日期，支持延后、安静时段、简报和周回顾 | [事项](assistant/items.py) · [计划](assistant/planning.py) · [回顾](weekly_report.py) |
| 工具与审批 | 为文件、报告、受限计算、网页资料及 MCP 提供受管入口。审阅内容变化后旧审批失效 | [权限服务](security/service.py) · [工具协议](security/tool_protocol.py) |
| 多端接续 | Windows、Web 和 Android 共用工作区。支持未读水位、恢复与设备撤权 | [桌面适配](platform/desktop) · [Web](static) · [Android](android) |

## 架构

```mermaid
flowchart TB
    A["Windows · Web · Android"] -->|HTTPS / WSS| G["Go 接入网关"]
    C["Connector"] -->|主动建立 mTLS 双向 gRPC 流| G
    C --> P["Personal Agent 产品服务"]
    P --> R["主会话分派与话题队列"]
    R --> H["Hermes Agent Loop"]
    P --> M[("SQLite · 记忆 · 事项 · 已读状态")]
    H --> T["受管工具与权限服务"]
    T --> E["受控执行 · 凭据 · 模型代理 · 审批与审计"]
```

配套仓库 `xiaotuan-gateway` 提供接入网关与 Connector。上图展示完整产品的连接方向。本地演示直接访问临时工作区，跨仓测试会启动网关和 Connector。

## 复现与范围

- **核心测试**　[验证手册](docs/testing.md)列出了 Python、Node、浏览器和跨仓命令。
- **桌面客户端**　提供针对上游固定提交的补丁、组件、构建脚本和测试。编译渲染界面与组装已登记的 Windows 安装包属于不同步骤。
- **Android**　包含 Kotlin、Compose、Room、设备登记与私网模块。默认调试包不内置任何内测登记公钥或真实地址。
- **部署状态**　单用户内测。手机端已做模拟器验证，实体手机和手机端真实模型生成仍待验。外发使用站内演练。长期自改进、第三方生态接入和生产级网关仍在待办。

[Hermes Agent](https://github.com/NousResearch/hermes-agent) 提供原生 Agent Loop、会话和桌面基础。上游版本、版权及依赖范围见[第三方说明](THIRD_PARTY.md)。
