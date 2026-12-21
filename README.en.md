<p align="center">
  <img src="desktop/brand/xiaotuan.png" width="96" alt="Xiaotuan">
</p>

<h1 align="center">Xiaotuan · 小团</h1>

<p align="center">A cloud-based personal assistant built on <a href="https://github.com/NousResearch/hermes-agent">Hermes Agent</a></p>

<p align="center">
  <a href="README.md">简体中文</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/engineering.md">Recovery case (Chinese)</a> ·
  <a href="docs/testing.md">Testing</a> ·
  <a href="https://github.com/kingcrimson6666/xiaotuan-gateway/blob/main/README.en.md">Gateway</a>
</p>

## One workspace per person

A conversation might start on a laptop and continue on a phone days later. Xiaotuan runs on a cloud computer dedicated to each user and keeps conversations and work in progress there. Every device connects to the same personal workspace.

Hermes provides the agent loop and tool framework. Xiaotuan manages context around that loop so work can continue after a client disconnects. Workspace policies and user authorization govern which actions the assistant can take.

## How a message reaches the assistant

| Layer | Responsibility | Code |
| --- | --- | --- |
| Client | Accepts input and displays progress and results from the workspace. | [Desktop](desktop/) · [Web](static/) · [Android](android/) |
| Gateway | Verifies the device and routes the request to the cloud computer assigned to the account. | [xiaotuan-gateway](https://github.com/kingcrimson6666/xiaotuan-gateway) |
| Assistant | Identifies the relevant conversation and passes its context to Hermes. | [Scheduling](engine.py) · [Hermes adapter](hermes_backend.py) · [Permissions](security/) |

## Local demo

Run `python -B demo.py` from the repository root. Open the local URL and enter the temporary token printed in the terminal. The demo uses a temporary workspace and scripted replies, so it needs neither a model key nor a gateway. Use fictional data and press `Ctrl+C` to exit.

This repository excludes private workspace credentials and pilot installers.

[Portfolio use and rights](LICENSE.md) · [Security](SECURITY.md) · [Upstream and third-party notices](THIRD_PARTY.md)
