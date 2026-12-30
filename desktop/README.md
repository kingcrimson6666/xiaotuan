# Windows 桌面端

小团沿用 Hermes Desktop 的 Electron 外壳、原生会话与工作区。这个目录包含渲染层补丁、React 组件、主进程适配和品牌资源。[设备接入代码](../platform/desktop)单独放在产品仓库中。

## 从固定上游版本构建渲染界面

使用独立的开发副本，准备 Git、Python 3.10+、Node.js 22+ 和 npm。以下命令从小团产品根目录开始，适用于 PowerShell。上游代码保存在相邻目录中，不修改正在使用的 Hermes 安装。

```powershell
$project = (Get-Location).Path
git clone --filter=blob:none --no-checkout https://github.com/NousResearch/hermes-agent.git ../hermes-source
git -C ../hermes-source checkout --detach 4d04303818b61bf3aa09278af48356315515965b
Set-Location ../hermes-source
npm ci
python -B "$project/platform/tools/mvp_renderer.py" apps/desktop apps/xiaotuan
Set-Location apps/xiaotuan
node ../../node_modules/typescript/bin/tsc --noEmit -p tsconfig.json
node ../../node_modules/vitest/vitest.mjs run --maxWorkers=3 src/app/cloud-
node ../../node_modules/vite/bin/vite.js build --outDir ../../dist-xiaotuan
```

保留上游 `apps/shared`、`tests/fixtures`、工作区依赖与桌面专属依赖。桌面专属的依赖若只安装在 `apps/desktop/node_modules`，请在渲染副本中提供同版本依赖。构建脚本会复制源码但跳过已安装的依赖和构建产物。目标目录必须是尚不存在的同级目录。如果需要重跑，选择另一个新的同级目录。

[构建脚本](../platform/tools/mvp_renderer.py)在副本中应用基础补丁，放入云端组件和共用样式，再应用小团界面补丁。遇到不匹配的源版本会退出。请从同一份固定版本归档执行类型检查、组件测试与 Vite 生产构建。

## 测试

运行完整 UI 套件时还需保留固定上游的语音样例、任务配置与接口定义。参见[完整环境准备和测试补丁](../docs/testing.md#云端模型选择与本机存储)。

使用上述生产构建，在产品根目录执行。可通过 `XT_BROWSER` 指向 Chromium 系浏览器。使用上游安装的 Playwright 和合成接口数据。

```powershell
node tests/ui/xiaotuan-layout.cjs ../hermes-source/dist-xiaotuan ../hermes-source/apps/xiaotuan/package.json
```

以下补充测试需要上游 Electron 可执行文件，以及包含 `electron-main.mjs` 和 `electron-preload.js` 的固定版本构建目录。用临时资料目录启动测试窗口，主进程补丁在临时副本中验证。

```powershell
$env:XT_ELECTRON = (Resolve-Path ../hermes-source/apps/desktop/node_modules/electron/dist/electron.exe).Path
$env:XT_HERMES_DESKTOP_DIST = (Resolve-Path ../hermes-source/apps/desktop/dist).Path
python -B -m unittest discover -s tests -p 'test_desktop_*.py' -v
```

## 可选的账号窗口

[登录会话](../platform/desktop/owner-session.mjs)使用已登记的设备身份和 Electron 安全存储。账号窗口由[独立的主进程模块](../platform/desktop/owner-window.mjs)管理。桌面包启用该模块后，侧栏头像打开账号与安全窗口，齿轮打开设置。未启用的构建显示品牌标识和齿轮。

- 在完整的上游副本中可以先执行 `node scripts/bundle-electron-main.mjs --dev`（工作目录为上游的 `apps/desktop`），生成原生适配测试需要的文件。
- [组装器](../platform/desktop/assemble.py)的 `--desktop-account` 选项要求 `--mvp --safe-tools --rcedit` 和受支持的基础包。旧版本标记是基础包兼容性检查的一部分。原生适配测试生成的两个文件本身不足以组装完整安装包。
- [首次绑定工具](../platform/desktop/BindOwner.cs)与日常登录分开。管理端预先配置可信 SSH 别名、身份文件与服务器主机密钥，再用 `XT_BIND_SSH_HOST` 指定别名。工具以标准输入调用固定的 `xt-owner-bind` 命令。服务器侧约定见[账号说明](https://github.com/kingcrimson6666/xiaotuan-gateway/tree/main/identity)。

## 原生能力与升级验证

参阅[原生功能入口、授权方式与验证边界](../docs/native-compatibility.md)。受管桌面保留小团主会话。设置、文件和技能等原生操作需要对应的云端服务以及已登记的桌面设备。Windows 专属能力在本机执行。

对于已经启用账号窗口、尚未启用原生管理的旧内测包，可使用 [upgrade_owner.py](../platform/desktop/upgrade_owner.py) 生成独立的候选包。依次提供原安装目录、新的空路径和渲染构建目录。运行前先核对基础包与渲染源码的来源。该过程不改动正在使用的安装目录。

全新组装和升级共用同一份账号模块清单。下面两条命令在仓库根目录核验会话模块、升级过程及清单中的文件摘要。升级测试会创建合成的旧版本，无需真实账号。

```sh
python -B -m unittest discover -s tests -p 'test_owner_upgrade.py' -v
npm test
```

## 分发范围

渲染产物还需要原生主进程、preload、已登记的设备身份与受支持的基础构建。打包代码保留了基础版本和文件摘要检查。本仓库不提供原内测安装器、已登记设备、可复用登录凭据或 Windows 发布签名。仅需理解会话分派时可直接运行 [Web 演示](../README.md#本地演示)。
