# 小团 Android

Kotlin、Jetpack Compose、Room 和 Android Keystore。最低 Android 10，编译目标 API 35。客户端支持会话、工作区、审批、设备登记和离线恢复。已有模拟器结果，实体手机与真实移动网络仍待验。

## 构建

从完整产品仓库的 `android/` 目录运行。需要 JDK 17 与 Android SDK 35，在环境中设置 `ANDROID_HOME`。品牌图从 [桌面品牌目录](../desktop/brand)生成，不需要维护第二份 PNG。Windows 可使用 `gradlew.bat`。

```sh
./gradlew --no-daemon :core:test :app:assembleDebug :app:assembleDebugAndroidTest :app:lintDebug
```

本地的 Gradle Wrapper 固定为 8.11.1，下载包的校验值见 [gradle-wrapper.properties](gradle/wrapper/gradle-wrapper.properties)。仅复核核心逻辑时可以执行 `./gradlew -PcoreOnly :core:test`。

## 可选的账号登录

[账号登录页](app/src/main/kotlin/dev/xiaotuan/app/AccountLogin.kt)对应网关的[账号核对与签发接口](https://github.com/kingcrimson6666/xiaotuan-gateway/tree/main/identity)。构建时通过 `-PxtOwnerPinsFile` 或环境变量 `XT_OWNER_PUBLIC_PINS` 指向仓库外的 JSON 文件，同时提供 `-PxtVpnPrefix`。未配置时保留授权文件登记流程。模拟器专用的 `-PxtLab` 会忽略账号配置。

文件仅包含 `ip`、`cert` 和 `signer` 三个字段，分别是登录端 IPv4 地址、含该 IP 的 X.509 证书（DER 的 Base64）、设备签发方的 P-256 公钥（SPKI 的 Base64）。它们会被打包进应用。不要写入密码、令牌或私钥。构建会拒绝登录地址与证书不匹配的配置。首次登录需要运营方事先完成账号绑定和授权服务部署。

## 运行边界

默认调试包可以打开设备登记页，没有内置的登记公钥。导入授权材料前必须配置可信登记方。空公钥不能确认任何授权。调试、模拟器与正式包使用不同的应用身份。仓库不含工作区地址、客户端授权、正式签名文件或生产私钥。

- **本机模拟器**　用 `-PxtLab` 构建独立的 `.lab` 测试包。它只接受明确标为开发用途的模拟账号配置，连接模拟器宿主机。测试用例见 [LabValidation.kt](app/src/androidTest/kotlin/dev/xiaotuan/app/LabValidation.kt)。
- **设备验证公钥**　`-PxtEnrollerFile=/absolute/path/to/enroller.txt` 指向仓库外部的单行 Base64 编码 P-256 SPKI 公钥文件。仅传入公钥。Windows 调试可用 [provision.ps1](tools/provision.ps1) 在仓库外的独立目录初始化测试签发方并对明确核对过的测试请求签名。
- **非模拟器私网**　通过 `-PxtVpnPrefix` 设置由三个十进制字节组成的私网前缀，限定在 10/8 中。接入配置需要对应的可信签发和服务端授权。手机端只为本应用路由目标主机。
- **隔离测试服务**　[lab.py](tools/lab.py) 读取模拟设备的签名公钥请求，在本机临时目录构建 HTTP、TLS、云端会话和模拟回复。它生成的测试私钥和临时数据库只能保存在仓库外。测试完成后停止服务并清理测试材料。

当前构建验证覆盖默认调试包、模拟器配置包、仪器测试包、核心单测和 Lint。生成测试包不能证明实体设备锁屏、网络切换、系统回收和真实推理已通过。
