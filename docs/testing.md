# 验证手册

从仓库根目录运行。合成测试不需要生产域名、真实设备证书、模型密钥或私人邮箱。脚本演示只依赖 Python 标准库。Python 3.10 的 Linux 普通用户环境是此次完整后端验证的基线，SQLite 需要窗口函数和 JSON 支持。

## 快速检查

```sh
python -B -S demo.py --check
python -B -S -m unittest discover -s tests -p 'test_routing_paraphrases.py'
python -B -S -m unittest discover -s tests -p 'test_inbox*.py'
python -B -S -m unittest discover -s tests -p 'test_pa_memory.py'
python -B -S -m unittest discover -s tests -p 'test_weekly_topics.py'
```

路由回归包括 [60 条决策样例](../fixtures/semantic-holdout.tsv)和 [27 条改写样例](../fixtures/routing-paraphrases.tsv)。该测试临时清空模型路由配置。前一组严格核对六类判断，后一组为每个措辞建立独立账本，检查实际创建或复用的会话、特殊会话类型和消息落点。

## 完整后端和客户端

需要 Python 虚拟环境、Node.js 22+、npm 和 OpenSSL 命令行。Windows 可用 `OPENSSL_BIN` 指定测试用的 OpenSSL 可执行文件。下面使用 Bash。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
npm ci --ignore-scripts
python -m ruff check .
python -B -m unittest discover -s tests -p 'test_*.py'
npm test
```

Linux 专用测试涉及 Unix 套接字、内核对端身份、进程组和文件权限。请用普通用户在独立开发环境中执行。桌面桥接和打包的两项用例依赖指定版本的构建产物，默认跳过，见 [Windows 说明](../desktop/README.md)。Windows 上无法执行的 Linux 用例需要在 Linux 环境补测。

## Windows 原生管理回归

完整测试包含桌面账号升级、工具目录、权限校验、设置、文件、Git、MCP 和任务看板。若只修改了其中一个模块，可以先在仓库根目录运行相关子集。

```sh
python -B -m unittest discover -s tests -p 'test_native_*.py' -v
python -B -m unittest discover -s tests -p 'test_owner_upgrade.py' -v
python -B -m unittest discover -s tests -p 'test_workspace_install.py' -v
npm test
```

建议同时验证以下场景。

- 使用 Python 3.10 和当前云端版本分别请求无查询参数的接口。空查询应成功，缺少等号、重复字段和格式错误的查询仍须拒绝。
- 在 Git 2.34 和支持 NUL 分隔输出的新版 Git 中检查分支、中文工作树名和带空格的路径。测试只使用临时仓库，不执行远程推送。
- 对比基础工具与所有者授权后的工具目录。基础配置不能启用额外工具，扩展配置应完整、无重复，探测用工具不能出现在任何用户目录中。
- 使用[固定版本的桌面源码](../desktop/README.md)生成独立渲染目录，再执行界面回归。桌面升级测试使用合成的旧包，校验账号模块与构建清单。真实设备、厂商账号、计费和外部投递需单独验证。

界面入口与当前支持范围见[原生兼容性说明](native-compatibility.md)。

### 主会话回执与助手身份

按[桌面测试说明](../desktop/README.md#测试)运行打包后的界面测试。单独复查时将 `XT_CASES` 设为 `main-receipt`。用例先暂缓返回服务端回执，连续发送两条文字相同的消息，再依次确认。两条消息应各自保留请求编号和对应的回答入口。临时记录被服务端记录替换时，主会话不应出现「恢复检查点」。二级会话原有的编辑与分支功能仍由 Hermes 处理。

运行 `python -B -m unittest discover -s tests -p 'test_xiaotuan_identity.py' -v` 检查新建配置、出厂模板升级、重复安装和对自定义内容的保护。使用[专属运行目录](../deploy/security/README.md#云端身份)进行模型联验时，在已有的「其他」会话和新建会话中分别询问助手名称，再单独询问底层框架。核对产品名、框架和推理模型三者的区别。重新打开后，先前的消息应保持原文。

### 云端模型选择与本机存储

在已生成的桌面测试副本中运行 `node ../../node_modules/vitest/vitest.mjs run --project ui src/app/cloud-queued-turn.test.tsx`，检查排队问题转入聊天记录的时机。会话提交回执和 `message.start` 可能以任意顺序抵达。两者都到达时，按配置、会话和服务端的 `admission_id` 关联。检查已经出现的回答片段仍在问题之后，并且历史加载和重复通知不会再插入同一条问题。

在小团仓库根目录运行 `python -B -m unittest discover -s tests -p 'test_provider_compat.py' -v`。其中的 `QueuedModelSwitch` 使用临时模型目录和模拟上游，覆盖两项新请求都成功后，旧模型才返回额度错误的情况。检查新请求实际选用的服务商、模型、接口和调用次数。

渲染目录准备完成后，先用无头 Chromium 验证打包产物。在小团仓库根目录运行以下命令。第一个参数指向打包目录，第二个参数指向可解析 Playwright 的上游依赖清单。测试使用模拟接口，不会更改在线模型。

```sh
XT_CASES=cloud-model,cloud-model-dark,cloud-model-settings,quota,quota-child \
  node tests/ui/xiaotuan-layout.cjs /path/to/dist /path/to/package.json
```

重点核对二级会话恢复、已打开的「设置 → 模型」页面、跨设备刷新、未提交草稿和应答丢失后的读取。菜单勾选要同时匹配提供方和模型，读取失败时不得沿用旧值。再用有权限的客户端核对实际提供方回执，避免只验证界面文字。不要用用户的真实额度制造欠费。

原生 Vitest 套件还会读取上游仓库根目录中的下列文件。按[桌面构建说明](../desktop/README.md)保留固定版本源码。若只复制桌面子目录，缺少的样例和接口定义会导致测试无法加载。

| 测试内容 | 固定版本上游文件 |
| --- | --- |
| 会话恢复 | `tests/fixtures/session-resume-active-turn.json` |
| 语音文本归一化 | `tests/fixtures/identifier_speech_corpus.json` |
| 机器人任务超时与重试次数 | `hermes_cli/config_defaults.py`、`tools/bot_relay.py` |
| 消息字段与后端契约一致 | `tui_gateway/contracts/canonical_projections.py`，测试直接匹配源码，需保留 Git 中的 LF 换行 |

定时任务的参数测试会在本地调用 `sh` 并检查传给模拟命令的参数。在 Windows 上，若 `Get-Command sh.exe` 找不到程序，可在当前 PowerShell 测试窗口把已安装的 Git for Windows 的 `bin` 目录加入 `PATH`。不需要修改系统环境变量。

```powershell
$gitBin = Join-Path (Split-Path -Parent (Split-Path -Parent (Get-Command git.exe).Source)) 'bin'
if (!(Test-Path -LiteralPath (Join-Path $gitBin 'sh.exe'))) { throw '缺少 Git for Windows 的 sh.exe' }
$env:Path += ';' + $gitBin
sh.exe --version
```

在运行原生 Vitest 套件的**独立测试副本**中，先应用两份测试补丁。它们只改动 4 个上游测试文件，不改变客户端代码或打包内容。应用失败时检查上游版本。

- [存储故障模拟](../tests/ui/hermes-jsdom-storage.patch)适配部分 jsdom 版本将 `localStorage.setItem` 的覆盖当作普通存储项的行为。在原型方法和内存实现之间选择正确的拦截位置，保留原断言，并验证写入是否真的抛出异常。
- [定时任务时间方向](../tests/ui/hermes-cron-locale.patch)用系统语言对应的时间格式检查过去和未来各 7 小时的完整文案，并排除相反方向的标签。中文系统显示「7 小时前」时，原测试要求英文后缀 `ago` 会误报。

在新建的渲染测试副本下执行。请把示例路径换成小团源码目录。将 Git 的目录查找范围限制在此副本，避免父仓库忽略测试目录里的补丁。最后用反向检查确认补丁已经应用。

```sh
set -e
patches=/path/to/xiaotuan/tests/ui
export GIT_CEILING_DIRECTORIES="$(cd .. && pwd -P)"
git apply --check "$patches/hermes-jsdom-storage.patch" "$patches/hermes-cron-locale.patch"
git apply "$patches/hermes-jsdom-storage.patch" "$patches/hermes-cron-locale.patch"
git apply --check --reverse "$patches/hermes-jsdom-storage.patch" "$patches/hermes-cron-locale.patch"
node ../../node_modules/vitest/vitest.mjs run --project ui --maxWorkers=2
```

## 迁移与记忆评测

若要验证跨会话检索与主动提醒，请先看[中文检索对照与受控时钟回放](assistant-memory.md)。该组检查可以离线运行，和下面的长期试用评分分开统计。

[迁移回归](../tests/test_security_restore.py)在临时目录生成两个测试账号、一个继承隐私限制前的索引片段、提醒和待审批草稿。它调用实际的备份与迁移程序，再检查两次重启后的状态。合成的历史状态只能验证所覆盖的场景。完整旧版本迁移仍需单独保留受控的历史快照。

```sh
python -B -m unittest discover -s tests -p 'test_security_restore.py'
python -B -S -m evaluation.workspace_profile
```

用以下命令生成 90 天的合成记录并回放记忆与提醒组件。将输出保存在仓库外，清单含本机路径。

```sh
work=$(mktemp -d)
python -B -S -m evaluation.build_cases --split debug --days 90 --out "$work/data"
python -B -S -m evaluation.replay --dataset "$work/data" --out "$work/results" --variants component --runs 1
python -B -S -m evaluation.score --input "$work/results"
```

组件回放的最后一条命令会输出指标和 `NOT CERTIFIED`，退出码为 1。可查看本次生成的 `results/score.json`，确认仅有一轮 `component` 记录且无读取错误。[正式评分](../evaluation/score.py)还需要独立环境、保留集、三组各三轮记录和人工评审。模拟回放无法证明真实模型或长期试用效果。

## 浏览器

安装 Playwright 的 Chromium，或者让 `PA_BROWSER` 指向可用的 Chromium 系浏览器。测试只使用本机或模拟数据。保持所有指向已有服务的 `PA_TEST_*`、`PA_SECURITY_*` 变量为空。

```sh
npx --no-install playwright install chromium
python -B -S tests/ui/demo_browser.py
python -B -S tests/ui/local_http.py
npm run test:ui
python -B -S tests/ui/safe_work.py
```

重点检查两项任务的去向、追问归属和每次只清除一个已读点。审批测试需真正展开回执，检查跨设备状态、旧草稿失效和翻页后的结果。

## 与网关联验

在 Linux 普通用户环境中把两个仓库放在同一父目录。保留产品虚拟环境，安装 Go 1.26+。下列命令从产品根目录开始。

```sh
bin=$(mktemp -d)
(cd ../xiaotuan-gateway && go build -o "$bin/" ./cmd/...)
python -B platform/tools/reliability.py "$bin"
```

会依次启动真实网关、Connector、产品 HTTP 服务和 SQLite。任务回复与外发接收端为模拟实现。脚本核对回执丢失、相同请求重试、不同话题并行、同话题排队、重连、跨端已读、过期审批和重复审批。测试结束后可清理临时二进制目录。

## 存储基准

```sh
python -B -S tools/bench_store.py
```

脚本在临时目录建立 50 项双行任务和 800 个历史话题，另插入 12,000 条合成历史记录。每种操作预热后计时 11 次，输出中位数、读取 SQL 数量与结果摘要。每次新建数据库会生成新的标识及时间戳，跨版本内容比较需共用同一数据库快照。

| 操作 | 拆分前读取 SQL 数 | 当前读取 SQL 数 | 拆分前中位数，两轮 | 当前中位数，两轮 |
| --- | ---: | ---: | ---: | ---: |
| 主会话 100 行 | 303 | 5 | 3.647 / 3.376 ms | 3.125 / 2.995 ms |
| 正文匹配前 50 条 | 2 | 1 | 56.713 / 57.748 ms | 28.668 / 28.270 ms |
| 空关键词前 50 条 | 2 | 2 | 3.962 / 4.094 ms | 3.483 / 3.625 ms |

本次对照在同一 Windows 开发机、Python 3.10.4、同一合成数据库上交替执行两版代码，以上三项分别核对输出一致。数据仅反映该夹具的本地查询，不含 API 网络、页面渲染或模型推理。

## 一次本地验证记录

2026-12-21，产品 [cac0b95](https://github.com/kingcrimson6666/xiaotuan/commit/cac0b956b3866204934e5c49522ad56e4a5ee728) 与网关 [697c423](https://github.com/kingcrimson6666/xiaotuan-gateway/commit/697c42343480d7e7ea843b4c908f897dff3a1c17)。以下为开发机上的复核记录，GitHub Actions 的状态请以[对应工作流](https://github.com/kingcrimson6666/xiaotuan/actions/workflows/ci.yml)为准。

| 环境 | 检查与结果 |
| --- | --- |
| Ubuntu 22.04，Python 3.10.12 | 标准库演示和 Ruff 通过。554 条 Python 用例中 552 条通过，2 条需要原生桌面产物，已移到 Windows 补测 |
| Windows，Node.js 24 | 24 条 Node 用例通过。4 条桌面桥接与打包测试通过，包含 Linux 跳过的 2 条。用临时资料目录运行 Electron |
| [桌面渲染](../desktop/README.md) | 固定上游源码的类型检查、90 条组件测试、Vite 构建与 15 个布局场景通过。另验证了带账号窗口的临时包组装 |
| Chromium 内核浏览器 | 6 组本地流程通过，覆盖会话恢复、已读、记忆纠错与模拟审批 |
| [Android](../android/README.md)，JDK 17，SDK 35 | 19 条核心测试、调试构建、仪器测试包构建及 Lint 通过。额外构建模拟器版和测试证书版，地址与证书不符时构建按预期拒绝 |
| 两仓联验 | 通过提交后断线、同一请求重试、双话题并行、同话题排序、两设备回放与模拟审批去重 |

测试没有使用私人工作区、真实邮件或付费模型。Android 仪器测试包只进行了构建。本记录不涵盖实体手机、移动网络切换或长时间稳定性。
