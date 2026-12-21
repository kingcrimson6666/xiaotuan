<p align="center">
  <img src="desktop/brand/xiaotuan.png" width="96" alt="小团">
</p>

<h1 align="center">小团 · Xiaotuan</h1>

<p align="center">基于 <a href="https://github.com/NousResearch/hermes-agent">Hermes Agent</a> 的云端个人助理</p>

<p align="center">
  <a href="README.en.md">English</a> ·
  <a href="docs/architecture.md">架构设计</a> ·
  <a href="docs/engineering.md">断线恢复案例</a> ·
  <a href="docs/testing.md">验证手册</a> ·
  <a href="https://github.com/kingcrimson6666/xiaotuan-gateway">接入网关</a>
</p>

## 一个用户，一个工作区

一件事可能在电脑上聊起，几天后才在手机上继续。小团运行在用户专属的云电脑上，对话和工作进度都保存在那里。无论从哪台设备接入，用户都能回到同一个工作区。

Hermes 提供智能体的运行循环和工具框架。小团在此基础上组织上下文，让助理在客户端断开后仍能继续工作。工作区的权限规则和用户授权共同决定助理可以采取哪些行动。

## 一条消息如何到达助理

| 层次 | 职责 | 代码入口 |
| --- | --- | --- |
| 客户端 | 接收用户输入，呈现工作区中的进展与结果 | [桌面](desktop/) · [网页](static/) · [Android](android/) |
| 接入网关 | 核验设备身份，将请求送到账号绑定的云电脑 | [xiaotuan-gateway](https://github.com/kingcrimson6666/xiaotuan-gateway) |
| 云端助理 | 判断消息属于哪项工作，结合上下文交给 Hermes 处理 | [会话调度](engine.py) · [Hermes 适配](hermes_backend.py) · [权限边界](security/) |

## 本地演示

在仓库根目录运行 `python -B demo.py`，按终端提示打开本机地址并输入临时令牌。演示使用临时工作区和脚本回复，无需模型密钥或网关。请使用虚构数据，按 `Ctrl+C` 退出。

演示与私人工作区相互独立。仓库不含内测安装包或访问凭据。

[展示用途与授权边界](LICENSE.md) · [安全说明](SECURITY.md) · [上游项目与第三方声明](THIRD_PARTY.md)
