# 云端服务的离线恢复检查

[检查程序](../deploy/recovery_check.py)读取一份独立的 systemd 快照、启动计划和可选的 SQLite 备份。它不会启停服务、修改开机配置、连接网络或覆盖线上账本。文件摘要用于发现副本不一致。快照、计划和校验程序应来自事先核验过的版本，并在部署主机上限制访问。摘要清单和副本一起被替换时，单靠清单无法验证来源。

## 准备私有副本

在私有目录中放置 `units/`、`manifest.json` 和 `plan.json`。将需要的服务、套接字、按需服务模板及其覆盖文件按原名保留在 `units/` 下。普通文件仅允许所有者写入，不接受链接。禁止把私有快照、令牌、配置内容和账本提交到仓库。

清单用相对文件名作键，包括每个单元和覆盖文件的 SHA-256。下方只展示单个条目的格式，检查时需要完整清单和真实摘要。

```json
{
  "agent.service": {"sha256": "<64 位十六进制摘要>"}
}
```

启动计划明确指定常驻、按需、套接字提供方和前后依赖。下面的例子允许基础服务就绪后再开放入口。每个常驻单元都需要显式列出依赖，即使依赖列表为空。

```json
{
  "active": ["db.service", "agent.service", "entry.socket"],
  "on_demand": ["entry@.service"],
  "providers": {"entry.socket": "entry@.service"},
  "after": {
    "db.service": [],
    "agent.service": ["db.service"],
    "entry.socket": ["agent.service"]
  }
}
```

```sh
python -B deploy/recovery_check.py "$SNAPSHOT" --backup "$FINISHED_COPY" --require-table records
python -B -m unittest discover -s tests -p 'test_recovery_check.py'
```

`FINISHED_COPY` 必须是已关闭、独立完整的 SQLite 备份。使用 SQLite 备份接口获取一致快照，禁止直接复制正在写入的主文件。工具检查表、快速完整性和外键关系，遇到旁边仍有 WAL、共享内存或回滚日志时停止。用真实备份做恢复演练时，应先在隔离目录打开恢复副本，核对摘要与业务表，不回写线上库。

## 放行的边界

- 文件校验覆盖缺件、额外文件、链接、摘要变化和缺少按需服务。依赖检查按显式计划分层并拒绝循环。仍需把计划与实际装载的单元、覆盖文件和脚本逐项核对。使用 [systemd-analyze verify](https://www.freedesktop.org/software/systemd/man/latest/systemd-analyze.html) 在独立的单元搜索目录中验证候选配置。
- [运行目录](https://manpages.ubuntu.com/manpages/noble/en/man7/file-hierarchy.7.html)的临时文件不能承担整机断电后的持久化。持久化准备还应覆盖服务身份、运行目录重建、挂载源、凭据引用、模型权重和私网隔离策略。敏感材料由原来的受限服务管理。
- 启动顺序只能说明先后关系。接入前还要核实数据库就绪、网关鉴权、Connector 归属、记忆服务模式、设备撤权和审批状态。私网转发、可访问的目标与公网监听范围应与授权一致。任何边界不明时保持外部入口关闭。
- `readiness` 可检查调用方采集的活动状态、套接字、一次性准备服务和进程信息。持续监控还需要独立的采样、报警和响应流程。离线检查不证明重启、断电、异机恢复或真实消息往返已通过。
