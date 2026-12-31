# 小团的长期记忆与主动助理

调研时间为 2026 年 12 月 30 日至 31 日。这里把厂商提供的功能说明、公开的工程实现和小团自己的选择分开。产品页可以证明用户能做什么，通常无法证明内部的向量库、模型、阈值或在线效果。下文的链接都指向对应的一手资料。

## 从一件事看两种记忆

假设用户周一说「我和同事说好了，周五下午三点前交预算」。周二，评审被提前到周四。周三，对方已经收到文件。

* 回顾过去时，应该能找出预算、负责人和两次变更，说明哪天发生、哪天得知。
* 处理未完成的委托时，要单独判断用户是否授权提醒、最新约定是哪次、事情是否已结束。即使聊天中反复出现周五，也不能继续按周五催办。
* 如果只说「我和同事说好了」，可以记录待确认事项。明确要求「提前半小时提醒我」后，才能设定确定的站内通知。已经交付就停止。任何情况下，代发预算还需要对应的独立授权。

这三条决定了小团的边界。记忆用来提供证据，事项账本负责跟进，执行权限由独立安全服务决定。

## 消费产品给出的设计线索

| 产品 | 官方资料能确认的行为 | 小团采用的判断 |
| --- | --- | --- |
| [Meta Muse 的隐私与数据控制](https://www.meta.com/help/superintelligence/1047255454427887/) | 用户能查看记忆文件，也可以要求查找并移除相关资料。授权的连接器可主动推送日历变更等信号。 | 把事件变更作为更新已有事项的输入。保留来源，撤销来源时清除派生索引和关联。 |
| [Muse 的公开安全设计](https://security.muse.ai/) | Muse 在专属环境中运行，独立组件 Sentinel 负责连接器和网络权限。 | 从历史或日历找出的文字始终当作资料。检索结果、计划、会议纪要不能授予执行权限。该文没有披露 Muse 的完整召回算法。 |
| [Grok Bot 概览](https://grok.com/help/products-and-models/what-is-grok-bot)与[工作方式](https://docs.grok.com/grok-bot/how-grok-bot-works) | 例程可以按计划运行，也可以被连接器事件触发。文档建议对会变化的业务数据回到来源核对。 | 到点、状态变更和用户询问分别处理。日历时间、余额、库存等易变化信息应附核实时间。没接入数据源时不声称已查实。 |
| [Grok Bot 的记忆边界](https://docs.grok.com/grok-bot/bots) | 重置对话与删除 Bot 对记忆的影响不同。 | 区分归档会话、停用来源、遗忘事实和结束跟进。某个会话被归档后，提醒不能擅自把它重新打开。 |
| [ChatGPT 的记忆控制](https://help.openai.com/en/articles/8590148-memory-in-chatgpt)与[Pulse 的发布说明](https://openai.com/index/introducing-chatgpt-pulse/) | 记忆可以随交互变化。保存的记忆和聊天历史具有不同删除语义。Pulse 发布时把个性化研究集中为每天一次的摘要，并提供反馈途径。 | 稳定偏好和一次性要求分开。对于低紧迫性的机会，优先在简报中合并呈现。明确的提醒保留独立时刻。 |
| [OpenAI Dots 入门](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot)与[隐私说明](https://help.openai.com/en/articles/20001529-dots-privacy-security-and-safety-faqs) | 已授权的连接器和会议记录可以支持主动跟进。断开来源和删除已取得的记忆是不同操作。 | 会议材料可产生待确认的准备建议。联动更新、取消与遗忘要能逐一验证。当前评测没有连接私人邮箱。 |
| [Claude 历史搜索和记忆](https://support.claude.com/en/articles/11817273-use-claude-s-chat-search-and-memory-to-build-on-previous-context) | 搜索过往对话和在新任务中使用记忆是两种能力，隐身对话不进入普通历史搜索。 | 使用小而明确的偏好与证据集合。检索前及返回时都检查来源。拒绝记忆的整条消息在分派后仍应生效。 |
| [Claude Cowork 的定时任务](https://support.claude.com/en/articles/13854387-schedule-recurring-tasks-in-claude-cowork)与[Microsoft Copilot Cowork 计划任务](https://support.microsoft.com/en-us/microsoft-365-copilot/cowork-manage-tasks-schedule-prompts) | 公开文档介绍了远程重复执行、查看计划与历史、暂停或取消等控制。微软的流程包括启用前确认。 | 持久化每次触发的状态。延后一次、修改日程和永久取消具有不同作用范围。设备离线时只保证服务端记录，不能据此认定手机已经收到。 |
| [Gemini Personal Intelligence](https://blog.google/innovation-and-ai/products/gemini-app/personal-intelligence/) | 用户可选择连接的应用，核对回答依据并纠正偏好。 | 让用户能追溯个人化回答。找不到可靠证据时保留未知，不凭关键词拼成结论。 |

名称容易混淆。[New Computer 的 Dot](https://new.computer/) 与 OpenAI 的 Dots 是不同产品。New Computer 已公开宣布停止运营。本文对会议、连接器和授权行为的结论仅来自对应产品的资料。

## 可以落到代码的机制

1. [Hermes 的记忆说明](https://github.com/NousResearch/hermes-agent/blob/main/apps/docs/content/en/user-guide/features/memory.md)和[记忆工具源码](https://github.com/NousResearch/hermes-agent/blob/main/tools/memory_tool.py)展示了用户资料、持久笔记与会话搜索的分工。小团在云端借用独立的只读记忆服务，把经授权的相关记录送入当前一轮。这样主会话、手动二级会话都能共享证据，且可以限制注入长度。
2. [Google Memory Bank 的生成与合并](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/generate-memories)、[检索](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/fetch-memories)和[档案修订](https://docs.cloud.google.com/gemini/platform/scale/memory-bank/profiles)明确区分身份范围、合并、冲突处理与字段修订。小团对住址、表达偏好及明确项目分工维护有效期。普通相似对话仍保留各自来源，避免把相似误当相同。
3. [Zep 的 Graphiti](https://github.com/getzep/graphiti)公开了语义、关键词与关系遍历相结合的思路。[时间知识图谱论文](https://arxiv.org/abs/2501.13956)讨论随时间变化的事实。小团只接受可复核的短关联，例如「项目负责人 → 此人的沟通偏好」，最多沿一条关系走一步。跨项目同名需要进一步核对，也不会把旧分工当成现在的分工。
4. [AWS AgentCore 情景记忆](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/episodic-memory-strategy.html)区分一次经历和从多次经历提炼的经验。小团优先记录用户明确反馈和完成状态。重复拒绝可用于减少同类建议，不能据此永久改变偏好、增加执行权限或自动安装技能。
5. [Meta Research 的 MemoProAgent](https://github.com/facebookresearch/Memo-Pro-Agent)在检索后判断证据是否支持此时干预，允许保持沉默。该研究使用视觉环境，不能推断 Muse 产品使用同样实现。小团用用户明确发来的消息和授权事项事件，不采集屏幕。只有未完成、可行动、尚未被拒绝且处于允许时段的事情才有资格主动出现。
6. [Mem0 开源文档](https://docs.mem0.ai/open-source/overview)把向量化、存储和重排分开配置。[Model2Vec](https://github.com/MinishLab/model2vec)和[静态词向量说明](https://huggingface.co/blog/static-embeddings)提供了低内存方案。小团可以从轻量的词典向量和关键词召回开始，再用本地句向量提高陌生话题的召回。词义依赖上下文，必须同时保留难例和无答案对照。

## 一条事实什么时候能用于回答

假设用户十一月才说「九月十五日起，春晓项目由小琴负责」，后来又把日期纠正为十月一日。回答「九月谁负责」时需要知道交接发生在哪天。展示来源时还要说明用户何时告诉小团这件事。两者不能互换。

| 公开资料 | 在小团里如何取舍 | 需要防止的误用 |
| --- | --- | --- |
| [Zep 的事实有效期](https://help.getzep.com/v4/facts)和[记录时间与发生时间](https://www.getzep.com/blog/context-graphs-two-timelines-every-fact/) | 在已有账本中按项目、职责和生效区间查询，保留最近核实时间。只改姓名时沿用原生效日期，明确更正日期时重新计算相邻版本。 | 撤回一个来源不代表前任重新上任。回填更早的记录也要遵守这道时间边界。小团没有实现完整的双时态数据库。 |
| [Mem0 的写入和检索](https://docs.mem0.ai/core-concepts/how-it-works)与[实体参与的混合检索](https://docs.mem0.ai/migration/oss-v2-to-v3) | 相似度帮助找候选，账号、对象、时间、来源状态和问题要求的细节决定能否引用。明确的项目分工可直接查时间索引。 | 即使两段话很像，也不能把另一个项目的金额或同名同事的偏好套过来。 |
| [Supermemory 文档](https://supermemory.ai/docs)介绍了事实、原文片段与混合搜索。[JustMem](https://arxiv.org/abs/2609.19877)把查找范围和读取的详细程度分开。 | 对照和合计可以从更多会话找证据。价格跟在购买记录后面时，仅在能确认对象和来源关系的情况下把两条自述一起交给模型。 | 不为找齐资料重新开放原始聊天。无关消息、无效来源、多个可能指代对象都要阻断关联。 |
| [LongMemEval](https://arxiv.org/abs/2410.10813)分别考查索引、检索和阅读 | 先定位事实是否已记录，再看入选了哪些会话及标注消息，最后通过客户端核对实际回答。 | 命中正确会话仍可能选错了句子。最近录入的消息也可能是对旧事的补充。 |

上述资料用于设计取舍。检索在用户自己的实例内执行，评测使用公开数据和合成场景。没有将用户的聊天或向量交给表中服务。

## 什么时候主动开口

同一场评审会有三类需求。会前要准备什么，提前多久提醒，会议进行中能否安排另一件事。这三类判断需要不同的证据和授权。

| 产品说明 | 对小团的启发 | 如何验证 |
| --- | --- | --- |
| [Todoist 的提醒设置](https://www.todoist.com/help/todoist/features/introduction-to-reminders-9PezfU)支持根据任务时间提前提醒，也允许关闭自动提醒。 | 将用户明确设置的通知与系统建议分开。保存相对提前量，时间变更时从最新约定重新计算。 | 将会议提前一天、再取消。核对旧时间不再投递，拒绝建议不影响另外设置的提醒。 |
| [Outlook 中的 Copilot 会前准备](https://support.microsoft.com/en-us/outlook/prepare-for-your-meeting-with-copilot)只汇总当前用户有权访问的相关内容。 | 会前建议必须能说明依据。来源停用或资料已补齐时，待发建议要重新判断。 | 用两个相似项目和不同账号构造材料，检查错误来源不会触发提醒或泄露内容。 |
| [Reclaim 对习惯、任务和专注时间的区分](https://help.reclaim.ai/en/articles/11325700-habits-vs-tasks-vs-focus-time-when-to-use-each-in-reclaim)把截止日期、优先级和预计用时用于安排任务。 | 小团先提供可信的时间范围。标为「按计划进行中」只说明已到预定时间，不代表用户实际参会。 | 测试改期、跨午夜和恰好到达结束时刻。缺少结束时间时，不推断仍在进行，也不自动占用日程。 |

这里列出的是设计依据和检验方式。自动代排日历、读取外部会议资料仍需要单独接入和授权。当前实验使用站内事项与合成记录。

## 哪些指标值得跟踪

| 能力 | 参考 | 小团的判定方式 |
| --- | --- | --- |
| 历史事实 | [LongMemEval](https://github.com/xiaowu0162/LongMemEval)与[LoCoMo](https://arxiv.org/abs/2402.17753) | 分开记录首条命中、前三命中、无答案时未召回、同名歧义、更新前后和跨会话关联。记忆检索命中与最终模型回答正确分别计量。 |
| 纠正与遗忘 | [MemoryAgentBench](https://arxiv.org/abs/2507.05257) | 在更正、遗忘、来源停用、历史回灌、索引重建及进程重启后检查旧事实能否复活。 |
| 应否提醒 | [PM-Bench](https://github.com/genglinliu/PMBench)与[ProactiveAgent](https://github.com/thunlp/ProactiveAgent/blob/main/eval/README.md) | 用受控时钟重放多天活动。计漏发、误发、重复、错误时刻、撤销后仍发以及错投会话。安静、暂停和过期场景必须检查实际投递表。 |
| 资源 | [BGE 中文模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5)与[ONNX Runtime 线程设置](https://onnxruntime.ai/docs/performance/tune-performance/threading.html) | 分开测冷启动、预热后查询、高频干扰记录和长文本。相似度阈值在本地评估，服务内存要覆盖运行库、分词器、缓存及同时请求。 |

这些公开评测提供设计参考。仓库中的中文合成样例不等于跑完了上述公开基准，也不能代替长期真实使用。最有价值的后续数据是用户明确反馈的漏提醒、错提醒、打扰和错误引用。统计可以保留类型与次数，默认无需复制聊天全文。
