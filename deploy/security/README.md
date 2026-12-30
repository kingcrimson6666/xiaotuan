# 单用户云电脑的部署示例

这里的 systemd 单元展示进程如何分工，以及宿主机为各进程提供哪些路径和 Unix 套接字。仅运行[本地演示](../../README.md#本地演示)无需安装这些单元。

## 从哪看起

1. [example_layout.py](example_layout.py) 集中定义工作区生成器使用的示例目录、服务名和挂载关系。静态单元保留可读的示例值。修改布局时要同步检查工作目录、命名空间内的目标目录、用户组及配套的套接字。
2. [workspace_units.py](workspace_units.py) 按受信任的发布目录和独立服务身份生成工作进程与覆盖片段。未知的启动命令、错误的账号、未识别的挂载关系都应拒绝。原生中继的账号由操作者提供，生成覆盖片段时会核对或替换 `XT_OWNER_ID` 占位符。
3. [runtime_profile.py](runtime_profile.py) 只处理摘要匹配的上游工具注册表。模型访问经过[本地桥接](xt-model-bridge.service)与[代理](xt-model-proxy.service)。基础代理示例直接加载凭据，工作区覆盖片段清空这项设置并改为调用独立凭据服务。

## 云端身份

小团的名称和角色由专属运行目录内的 [SOUL.md 模板](xiaotuan-soul.md) 定义。用运行账号在空闲时指定小团专属的 `HERMES_HOME`，先检查、备份已有文件，再安装。不要对个人的 Hermes 目录运行。安装器只接受缺失的文件或已核对的出厂版本。遇到自定义内容时由维护者手动合并。

```sh
export HERMES_HOME=/var/lib/xiaotuan-runtime/hermes
python -B -m deploy.security.xiaotuan_identity --home "$HERMES_HOME"
python -B -m deploy.security.xiaotuan_identity --home "$HERMES_HOME" --apply
hermes sessions refresh-prompts --json
```

在与网关相同的运行环境中执行最后一行。已有会话在下次对话时重建一次提示，保留原有消息。若检查结果是 `current` 且此前已刷新，无需再次执行。分别在原有“其他”会话和新建会话中询问名字，再询问技术来源，核对产品身份与框架归属。回退时恢复原文件并重新请求刷新。

## 复核边界

从产品根目录运行下列检查。测试读取单元文件并生成内存中的配置，核对授权身份、模型代理、网络权限和挂载规则，不写入系统配置。

```sh
python -B -m unittest discover -s tests -p 'test_workspace_install.py' -v
python -B -m unittest discover -s tests -p 'test_security_egress.py' -v
python -B -m unittest discover -s tests -p 'test_xiaotuan_identity.py' -v
```

这些片段需要与宿主机配置配套。部署方须准备受保护的服务账号、只读发布目录、隔离根文件系统、匹配的 Hermes 运行环境、授权与产品服务，以及独立的证书、账号与凭据。浏览器示例还依赖相应的 Linux 运行库和沙箱策略。示例中的服务名、路径与资源限额只用于解释布局。请在隔离环境核对最终合并后的单元和实际权限。
