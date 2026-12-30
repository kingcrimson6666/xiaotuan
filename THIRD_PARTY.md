# 来源和使用范围

## Hermes

小团基于 [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) 扩展。桌面补丁对应提交 [4d04303818](https://github.com/NousResearch/hermes-agent/tree/4d04303818b61bf3aa09278af48356315515965b)。上游版权及许可全文保留在 [third_party/hermes-agent/LICENSE](third_party/hermes-agent/LICENSE)。

Hermes 提供原生运行循环、工具框架、会话和桌面外壳。小团增量包括主会话分派与多端工作区、记忆与事项、权限与审批、网关接入和 Android 客户端。桌面界面通过补丁及附加组件构建。

## 工具链

- [Gradle Wrapper](android/gradle/wrapper) 的 JAR 与 Gradle 8.11.1 发行包中内嵌的 Wrapper 一致，目录内保留了 [Gradle 许可](android/gradle/wrapper/GRADLE-LICENSE.txt) 和 [NOTICE](android/gradle/wrapper/GRADLE-NOTICE.txt)。
- [Android 构建文件](android/app/build.gradle)、[npm 锁文件](package-lock.json)和 [Python 测试依赖](requirements-test.txt) 记录使用的第三方组件。Android SDK、完整 Hermes 源码与运行时、浏览器以及打包后的应用不随本项目分发。
- 仓库中的界面预览使用合成内容。打包分发前请单独核对所含运行时、字体、品牌和第三方组件的许可与署名要求。

## 可选的中文检索与外部评测

- 本地模型来自 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 和 [Xenova 的 ONNX 转换版](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)。构建脚本仅接受指定摘要的模型和分词器，运行时使用 [ONNX Runtime](https://github.com/microsoft/onnxruntime)、[NumPy](https://github.com/numpy/numpy) 和 [Tokenizers](https://github.com/huggingface/tokenizers)。
- 轻量词表提取自 [jieba 词典](https://github.com/fxsjy/jieba/tree/67fa2e36e72f69d9134b8a1037b83fbb070b9775/jieba)。构建产物的元数据保留[原许可全文](https://github.com/fxsjy/jieba/blob/67fa2e36e72f69d9134b8a1037b83fbb070b9775/LICENSE)。
- 外部检索诊断使用 [LongMemEval](https://github.com/xiaowu0162/LongMemEval) 的[第三方中文译本](https://huggingface.co/datasets/justis-xu/memory-eval-zh)。评测数据、模型、词表及第三方运行库均不随本项目分发。版本和指标见[记忆与提醒验证说明](docs/assistant-memory.md)。

第三方许可仅对应相应组件。项目原创代码及品牌未在此另行授予开源许可。

原创部分的使用范围见[作品展示与权利声明](LICENSE.md)。
