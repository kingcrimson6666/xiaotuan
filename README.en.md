# Xiaotuan · Personal Agent

[简体中文](README.md) · [Architecture](docs/architecture.md) · [Verification](docs/testing.md)

A cloud personal assistant built on Hermes. One inbox accepts several requests without waiting for a reply. Independent topics can run in parallel, while follow-ups queue behind earlier work on the same topic. The main inbox shows previews and read markers. Each conversation retains its full answer.

![Windows renderer with two parallel tasks and unread state, using synthetic data](docs/images/desktop.png)

## Run an isolated demo

Python 3.10+ with SQLite is sufficient. The demo uses a temporary database, a random loopback port and a temporary login token. It needs no model account, private VM or Go installation.

```sh
python -B demo.py
```

Open the address printed by the process and paste its temporary token. Send these messages in order.

1. `准备明天的评审提纲，另列周末骑行清单` — Prepare tomorrow's review outline and a weekend cycling checklist.
2. `给评审加一条风险检查` — Add a risk check to the review.

Look for two destinations, then a follow-up on the review. Open just one conversation and check which unread marker remains. Stop with Ctrl+C. Run `python -B demo.py --check` for an automated HTTP check.

Routing and replies are scripted in the demo. The HTTP service, scheduler, persistence, read receipts and interface exercise product code.

## What lives here

- [Task scheduler](engine.py), [conversation ledger](store.py) and [Hermes adapter](hermes_backend.py).
- [Memory, follow-ups, quiet hours and digests](assistant), including provenance, corrections and forgetting.
- [Permission checks, controlled tools, credentials and approval receipts](security).
- [Windows renderer and patches](desktop), [Web UI](static) and [Android client](android).
- [Cross-repository exercise](platform/tools/reliability.py) with the standalone `xiaotuan-gateway` project.

The complete deployment uses a Go gateway and a cloud-side Connector. The gateway selects a registered workspace. The product selects a conversation. This is a single-user pilot. Mobile hardware validation, live external delivery and production-scale qualification remain open.

The desktop extension targets a [pinned Hermes revision](https://github.com/NousResearch/hermes-agent/tree/4d04303818b61bf3aa09278af48356315515965b). See [third-party notices](THIRD_PARTY.md) and [security notes](SECURITY.md).
