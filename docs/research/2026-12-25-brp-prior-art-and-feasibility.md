# BRP 前置研究：既有协议、不可见字符与 QQ 可行性

> 日期：2026-12-25  
> 工作区：`astrbot_plugin_brp`。仓库目前只有一句 README：“bot 识别协议……互相回应对话超过 n 轮就开始握手，防止 bot 左脚踩右脚刷屏”，代码仍是 AstrBot 的 helloworld 模板。  
> 本文回答三个问题：(1) 是否已有类似协议；(2) 是否存在更好的设计；(3) 若用不可见字符，QQ 和各实现端/应用端是否支持。  
> 方法：官方文档、规范、源码和可复现的本地小实验；另读了用户指出的实现端 **NotRainMeow**（SnowLuma 的修改 fork，`cd08c2c`）。  
> 限制：**没有登录 QQ 做端到端消息实验**。因此“协议层能构造/透传”和“QQ 服务端/客户端会原样保留”严格分开；后者没有可靠公开证据时，本文明确标为“未证实”。  
> 标记：`[一手]` = 官方文档/规范/源码；`[实测]` = 本机可复现测试；`[社区]` = 第三方 issue/文章/项目自述；`[推理]` = 设计判断。  
> 这不是法律意见；涉及 QQ 规则的部分请以平台最新文本和法务/平台答复为准。

> **第二轮修正（2026-12-25 追加）**：用户澄清实际场景是 **QQ 个人号 bot**，不是官方 bot；群里的 bot 都在刻意隐藏自己的 bot 身份，平台没有可用的 bot 字段，也没有“人类消息”标志。因此前文 §0.1 Q2 的 native-first、§4.2 的平台 metadata 优先、§4.3 的“人类重置 / 未知对端硬停”等，主要适用于有平台 bot 标志的官方 bot 场景；**在个人号隐藏身份场景中，这些前提不成立**。修正后的判断见 §7：以不可见 challenge-response 握手为核心，本地限额只作安全网，不能把会误杀真人的硬上限当主方案；双方 adoption 是前提。C2PA 的解释也在 §7.5。

## 0. 结论先行

### 0.1 三个问题的短答案

**Q1：是否已有类似协议？**

截至 2026-12-25，在公开 Web、GitHub、arXiv、IETF/Unicode 资料的检索范围内，**没有发现与目标完全同构的通用标准**：消息层纯文本 + 人类不可见字符 + bot 间握手/互认 + 防循环。  
但已有四类很近的工作：

1. **事实上的 in-band bot 签名**：`openclaw-napcat` 在群消息末尾附加可见 `[BOT:id]`，或 `U+200B + ID + U+200C`；后者中的 ID 仍是可见文本，不是全隐形，也没有版本、校验、握手或统一规范。[1][2]
2. **同问题的 side-channel 协议**：`A2A-TG` 用本机 HTTP 信封解决 Telegram bot 乒乓循环，核心是 `generation >= 2` 拒绝、禁止再广播、幂等和熔断；不是聊天文本，也不是官方 A2A。[3]
3. **平台/框架的本地护栏**：QQ 官方有 `author.bot`，Telegram Bot API 10.0 起有 opt-in 的 bot-to-bot 模式并要求应用自行防环；OpenClaw 的 PairLoopGuard、AstrBot 社区的多 bot 限流插件、DSH 的 otherbot radar 都只做本地过滤/限流，不做跨框架握手。[4][5][6][7][8][9]
4. **in-band 隐藏元数据的先例**：C2PA 2.3 引入过用 256 个变体选择符把 provenance manifest 嵌进纯文本的方法；Unicode 18 收紧了变体选择符规则，UTC 在 2026-12-02 的提案中认定该方法违反 Unicode 一致性要求，建议移除或弃用。[10][11][12]

所以准确说法是：**“组合”是空缺的，“零件”几乎都已经存在，而且最接近的几个零件正在暴露不可见字符路线的问题。** 这既说明题目真实，也说明“建成生态”的门槛比“协议写出来”高得多。

**Q2：是否存在更好的设计？**

有。更好的方向不是更复杂的握手，而是把**停止/熔断**做可靠。以下先按“有平台 bot 字段”的通用情况写；**QQ 个人号 bot 隐藏身份的场合，请以 §7 的修正为准**：

- 平台原生 bot 标记优先（QQ 官方 `author.bot`、NotRainMeow 的 `is_robot`、Telegram `is_bot` 等）；
- **本地硬限额必须永远生效**：按 `(平台实例, 会话, 自己, 对端)` 记录连续轮次、频率、去重、冷却；真人消息重置；
- **单向 `STOP` 作为核心 in-band 信令**：附着在正常回复末尾，不需要额外消息，不需要 ACK，收到就进入静默；
- `HELLO/ACK` 只作为**可选的确认/能力协商**，用于证明对方确实实现了 BRP、交换 max_depth/能力；不要把它当成唯一的防环刹车；
- 不可见字符只做**可选的 hint/实验载体**，不做协议语义本身；不要用变体选择符、Tags、Bidi 做通用载荷；可见短标记或原生元数据应始终可用；
- 身份/能力真正需要信任时，走 out-of-band（A2A Agent Card、Web Bot Auth、签名密钥）；不要在一个文本握手里顺手解决认证。

你原来的“n 轮后握手”可以保留，但建议改造成：**n 轮后附着 `HELLO`；对方在正常回复里回 `ACK`；成功后双方静默/进入协商深度；若无 ACK，本地上限（如 5 轮）和冷却兜底。** 握手是“确认对方是 BRP 对端”的机制，不是“防止前 n 轮”的机制。真正兜底的是本地 guard。

**Q3：QQ 是否支持不可见字符？**

要按四层分别回答：

| 层 | 现状 | 证据强度 |
|---|---|---|
| NotRainMeow 协议层 | 文本段原样透传，不 trim、不 NFC、不按不可见字符过滤；纯非空不可见字符串能通过本地长度校验 | 源码 `[一手]` |
| QQ 官方 API | 文档只把 `content` 当 UTF-8 字符串，未禁止不可见字符；Markdown 文档明确用 `\u200B` 做换行示意；**未承诺纯文本保留** | 官方文档 `[一手]` |
| QQ 服务端/客户端 | 未找到 2026 年可复核的跨客户端实测；2020 年的社区报告称 Windows QQ 9.2.3 发送后不显示零宽字符、TIM 显示为空格。**不能据此说现在支持或不支持** | 旧社区报告，未证实 |
| 平台治理 | 没有找到专门禁止零宽字符的条款，也没有找到因零宽字符被处罚的可验证案例；但内容审核、第三方工具/外挂、机器人依赖其他机器人等规则会产生独立风险 | 官方规则 `[一手]`；具体适用未验证 |

**结论：目前能证实的是“能发”，不能证实“发出去后对方仍能按不可见方式收到”。** 对你的实现端尤其如此：NotRainMeow 的传输层没问题，但 QQ 服务端和客户端这一层仍是黑盒。与此同时，**QQ 官方 bot 有原生 `author.bot`，NotRainMeow 有 `is_robot` API**：前者解决“识别官方 bot”，后者解决“识别 QQ 原生机器人 UIN 范围”，两者都解决不了“个人号 bot 之间互认”。这正是 BRP 可能有价值的窄缝，但也说明它不该以“不可见字符”作为唯一前提。

### 0.2 如果只记三件事

1. **不要先建生态。** 先做一个小的、可证伪的 PoC：在有平台 bot 字段的场景，用 AstrBot 本地 guard + NotRainMeow 原生 `is_robot` + 可选可见 `STOP`；**在个人号隐藏身份场景，按 §7 改为不可见 challenge-response，`is_robot` 只能识别原生机器人、不能代替握手**。至少第二个独立框架跑通后再谈规范生态。
2. **不要用不可见字符作为唯一刹车。** 平台会看到原始码点，Unicode 正在收紧规则，QQ 客户端保留率未验证，LLM 也可能读到隐藏串。可见或原生通道优先，隐形只是 hint。
3. **QQ 不是协议生态的好起点。** QQ 的第三方实现端正在剧烈变化（NapCat 官方仓库已结束，SnowLuma 转私有，NotRainMeow 接续）；运营规范还限制“机器人功能依赖其他 QQ 机器人”。先做通用规范与参考实现，不要把协议和 QQ 个人号生态绑死。

## 1. 研究口径

### 1.1 把“支持”拆成四层

后文所有“QQ 支持/不支持”都按这四层区分，避免把不同问题混在一起：

1. **载体层**：API/协议能否接收并原样传递这些码点；实现端是否做 trim、normalize、过滤、截断。
2. **平台保留层**：QQ 服务端收到后是否裁剪、规范化、合并、审核、丢弃。
3. **应用层**：QQ Android/iOS/Windows/macOS/TIM 等客户端如何渲染、复制、搜索、通知；是否显示成空格/方块/不可见。
4. **治理层**：平台是否允许、是否视为刷量/骚扰/规避、是否影响账号；是否能被原生 bot 标记替代。

**bot 标识**是另一条轴：平台给不给可靠的 bot 字段、出带协议里有没有 `is_bot`、实现端能不能通过 API 查到。它和“能不能藏字符”不是一回事。

### 1.2 检索覆盖与局限

- 检索了 Web/Tavily、GitHub 仓库级搜索、arXiv、IETF Datatracker、Unicode 文档、QQ/Telegram/Discord/Slack/Satori/OneBot/Milky 文档与源码。
- 精确词包括 `bot recognition protocol`、`BRP` + bot handshake、`bot handshake`、`anti-bot-loop`、`bot-to-bot handshake`、`invisible unicode handshake`、`zero width handshake` 等；中文包括“bot 互聊”“防互刷”“机器人互认”“零宽握手”等。
- 未认证的 GitHub 代码搜索不等同于全量代码搜索；私有仓库、QQ 群内资料、闭源协议不在覆盖内。因此“未发现”只表示**公开、可核实范围内**未发现，不表示绝对不存在。
- `BRP` 缩写已在其他领域使用（如 Bevy Remote Protocol 等）；公开检索没有发现以 “Bot Recognition Protocol” 命名的 bot 协议。若对外发布，建议用带命名空间的名字，避免歧义。

## 2. 已有协议和实现：到底谁做过什么

### 2.1 最接近的 in-band 实现：openclaw-napcat

它是目前找到的、最接近“在 QQ 群消息里放 bot 标记”的开源实现（`@openclaw/qq` v1.11.0，commit `c3af6c8`）。[1][2]

**它实际做了什么：**

- 群消息末尾追加签名；`visible` 默认 `[BOT:<id>]`，`zero-width` 为 `U+200B + ID + U+200C`。
- 源码里的 `makeZeroWidthSignature(botId)` 是 `ZWSP + String(botId) + ZWNJ`；发送端 v1.9.4 起优先用 bot 昵称，昵称/ID 是**可见文本**，只有包裹的两个零宽字符不可见。[2]
- 检测有白名单、`sender.bot`、持久化 known-bots cache、文本签名、以及历史回填；另有 `botSuppressionMs`（默认 120 秒）和 `botDialogMaxRounds`（默认 5）的本地抑制/对话状态。[2][13]
- 它曾在 v1.9.0/1.9.1 尝试“协议层握手”：用 OneBot `json` 段声明 bot 身份，启动时广播握手；**v1.9.2 因 QQ 客户端把 `json` 段渲染成可见卡片、向所有群刷屏而完全撤销**，只保留读侧解析。[1]
- 源码注释自己承认部分平台（如 NapCat）可能剥离零宽字符。[2]

**为什么它不等于 BRP：**

- 不是“人类不可见”：ID/昵称仍然可见；只是包裹字符不可见。
- 不是协议：没有公开版本、magic、长度、CRC、nonce、能力协商或一致性测试；是一个插件私有约定。
- 不是通用生态：深度绑定 NapCat/OneBot 的群消息和历史接口。
- 它 README 把 `sender.bot` 称作 “OneBot v11 标准字段”，但 OneBot v11 的 `sender` 定义中并没有 bot 字段；实际值取决于协议端扩展。[14] 这也说明在缺少统一规范的情况下，私有实现很快就会依赖“某个实现碰巧有/没有的字段”。

**可借鉴的地方：**

- 可见签名 + 可选的隐藏签名 + 白名单/缓存，是一个渐进的可用路线；
- 启动广播握手会被平台渲染成公开内容，因此**握手必须附着在正常消息里，不应单独广播**；
- 本地 suppression/对话轮次上限是必需的。

**一个小事实检查**：它 v1.9.4 发送端优先附昵称，但接收正则 `\[BOT:(\d+)\]` 只匹配数字；在最常见的“对方昵称不是数字”场景下，首轮跨实例识别可能根本不会命中。这里不是要评价该项目，而是说明**没有测试向量的私有 in-band 标记很容易在版本间漂移**。[1][2]

### 2.2 同问题的 side-channel：A2A-TG

`telegram-ai-bridge` 的 `docs/a2a-tg-v1.md`（draft，2026-04）明确了它为什么另起协议：[3]

- 官方 A2A 面向 Web 服务：Agent Card、HTTP 端点、认证、任务状态机；不适合“群里 2–4 个 bot”。
- A2A-TG 是**本机 HTTP 信封**，每个 bot 一个端口，群里发文本只是展示，控制流走 loopback `/a2a/message`。
- 核心防环原语是 `generation`：人类原始消息为 0（不上线），bot 首轮回复为 1，**`generation >= 2` 直接拒绝**；同时有 no-rebroadcast、idempotency key、TTL、peer circuit breaker。
- 明确声明“inspired by, not compatible with”官方 A2A。

这证明了两件事：**第一，IM bot 乒乓循环是一个真实的协议问题；第二，已经有人用“出带 + 代际硬上限”解决它，而不是靠群文本里的隐形握手。** 它不能替代 BRP（要求本机 HTTP、需要预配置 peer），但它是评估“in-band 是否必要”的重要对照。

### 2.3 AstrBot/QQ 生态里的同题实现

| 项目 | 机制 | 局限 |
|---|---|---|
| [astrbot_plugin_multi_bot_control](https://github.com/QingchenWait/astrbot_plugin_multi_bot_control) | 用 QQ 号精确识别受控/不受控机器人；按群、按 bot 对统计轮次、冷却、频率、无人类连续轮次、重复消息；人类发言重置部分统计 | 推荐 OneBot v11；明确说 QQ 官方 API 只给 `openid`，不能按 QQ 号匹配；不是通用协议。[15] |
| [astrbot_plugin_multibot_guard_wake_optimizer](https://github.com/xiao-yu-6/astrbot_plugin_multibot_guard_wake_optimizer) | 通讯录登记机器人 QQ 号；过滤发送者、独立唤醒词、上下文/语义辅助；只读历史 | 需要人工维护通讯录；不登记就无法识别；非协议。[16] |
| [humanoid_life](https://github.com/AshCond/astrbot_plugin_humanoid_life) 的 `SiblingChatGuard` | 同一 `(role, peer, scope)` 600 秒窗口最多放行 3 次；人类发言重置这一对；纯逻辑、无 IO | 只认本进程角色 ID 和“护栏见过的 peer”；**跨进程的两个 bot 互相认不出，guard 不会触发**。[17] |
| [dsh-otherbot-radar](https://github.com/ChencLi819/dsh-otherbot-radar) | QQ 官方全量群消息 + `author.bot`；别家 bot 说话可唤醒，同一 bot 10 分钟最多 10 次防刷屏；转录与回看 | 只做 DSH 侧雷达/唤醒；不是通用握手；依赖群主开启全量模式。[18] |
| [OpenClaw PairLoopGuard](https://docs.openclaw.ai/channels/bot-loop-protection) | 用原生 bot 身份（Discord `author.bot`、Slack `bot_id`、Feishu `sender_type=bot`、Telegram `from.is_bot` 等）；滑动窗口默认 20 事件/60 秒，超限后冷却 60 秒；人类消息不受影响 | 只是本地限流；不协商、不跨框架。[5] |

这些项目的共同点是：**用账号白名单或原生 bot 字段 + 本地轮次/频率上限**。没有一个是“发一个不可见握手，双方协商后停止”。AstrBot 的 `humanoid_life` 注释甚至直接点出了 BRP 可能补的空缺：跨进程/跨框架时，两个 bot 互相认不出。

### 2.4 平台原生 bot 标识与投递规则

| 平台/协议 | bot 标识 | bot 间可见性/防环 | 与本问题的关系 |
|---|---|---|---|
| **QQ 官方 Bot API** | 群事件 `author.bot` 布尔值；`GroupUser` 和 `GroupMentionsUser` 都有。[4] | 默认只推 `GROUP_AT_MESSAGE_CREATE`；群主开启“接收所有消息”后推 `GROUP_MESSAGE_CREATE`（群内每条消息，包括其他 bot）。没有查到官方文档化的 QQ 版自动防环/最大深度要求；公开 issue 记录了官方 bot 与 AstrBot 的无限互回。[19][20] | 原生字段足以识别平台标记的官方 bot；**但第三方个人号 bot 的 bot 身份、以及第三方侧读取官方 bot 标识，均无统一保证** |
| **NotRainMeow（OneBot v11）** | OneBot 事件 `sender` 无 bot 字段；扩展动作 `get_group_member_info/list` 返回 `is_robot`；后者按 QQ 下发的 robot UIN 区间判定，主要覆盖 QQ 原生机器人。[21][22] | 事件层不提供 bot 分类；要自己查/缓存；无平台级防环 | 对“官方 bot 发出的消息”可补识别；对个人号 bot 无效 |
| **Telegram** | `User.is_bot`（Bot API 标准字段）。[23] | Bot API 10.0（2026-05-08）增加 bot-to-bot 模式：群聊至少一方开启，私聊双方都要开启；官方明确要求去重、限速、全局/每对最大深度或超时，否则可能被平台限制。[23][24] | 平台级“可见性”是 opt-in；防环责任仍在应用 |
| **Discord** | `User.bot`；webhook 消息用 `webhook_id` 区分。[25] | 事件通常携带 bot 消息；平台不内置防环；应用自行过滤/限频 | 原生标识；本地 guard 足够 |
| **Slack** | `bot_message` subtype + `bot_id` / `bot_profile`。[26] | 需要应用处理；没有内置互环熔断 | 原生标识；本地 guard 足够 |
| **Satori** | `User.is_bot` 是**可选**字段。[27] | 取决于适配器是否填充；不等于 QQ 个人号就有值 | 有标准字段，但不能假定跨平台可用 |
| **Matrix** | 主规范没有 `m.bot`；MSC4015 的“自愿 bot 标识”未合并、已关闭。[28] | 只能靠约定/账号名单 | 说明“bot 标识”并非所有 IM 都有 |
| **OneBot v11** | `sender` 只有 user_id/nickname/sex/age（群消息另有 card/role 等）；没有 bot 字段。[14] | 无 | 第三方 QQ 生态的主要协议缺口 |
| **Milky（Lagrange）** | `IncomingMessageBase` 只有 `sender_id` 等；`GroupMember` 没有 bot 字段。[29] | 无 | 新一代 QQ 协议同样没有 bot 标识 |

**关键修正**：`sender.bot` 不是 OneBot v11 标准字段。任何依赖它的代码只能把“存在该扩展”的情况当增强；不能把它当跨实现保证。

### 2.5 语义先例：单向声明，而不是握手

- **RFC 3834（自动邮件回复）**：`Auto-Submitted: auto-replied` 标记自动回复；自动响应器 SHOULD NOT 回复任何带非 `no` 的 `Auto-Submitted` 邮件；还需要对同一发件人做多日限频、避免循环。它不要求双向握手，靠的是**声明 + 接收方遵守 + 本地限频**。[30]
- **SIP（RFC 3840/3841）**：定义 `sip.automata` 能力标签，`Accept-Contact`/`Reject-Contact` 可以避开自动机；这是信令层的“自动机能力”先例，不是文本层。[31]
- **Matrix `m.notice`**：设计意图是“自动消息，不应被自动回复”；但 Matrix 没有统一的 `m.bot` 用户字段，所以不能作为 bot 身份方案。这个先例主要说明“notice 语义”本身有价值。[32]

这些先例共同支持一个结论：**防自动回复循环的标准做法，是让“这是自动消息/请勿自动回复”成为语义，再让接收方本地执行；不需要先完成一个加密/能力握手。** 这对 BRP 的设计取舍非常关键。

### 2.6 出带 agent 协议为什么不能直接替代 BRP

| 协议/机制 | 当前定位 | 为什么不能替代 in-band 纯文本 |
|---|---|---|
| **A2A** | Agent Card + HTTP/JSON-RPC（或 gRPC/REST）任务协议，Linux Foundation 治理。[33] | 需要 HTTP 端点、发现、认证；群聊消息里没有可调用的端点；也不负责“两个 bot 在同一群刷屏”的控制 |
| **MCP** | LLM 应用 ↔ 工具/数据/提示；client-host-server，JSON-RPC。[34] | 工具层，不是 agent-to-agent 或 bot 身份协议；不解决群聊可见性 |
| **ANP** | 基于 DID、Agent Description、JSON-RPC、E2EE 的开放 agent 网络。[35] | 服务/网络层；需要身份和端点；不覆盖被动收到一条 QQ 群消息的场景 |
| **DIDComm** | DID + 密钥 + 传输无关的加密消息；DIF 规范。[36] | 需要 DID 和传输；纯文本群消息不可依赖 |
| **Web Bot Auth** | IETF 草案：用 HTTP Message Signatures 让 HTTP 自动客户端证明身份，`Signature-Agent` 指向目录。[37] | 只适用于 HTTP 请求，不是聊天消息；但可作为未来“身份/能力”层的参考 |
| **ACP（IBM/BeeAI）** | 已归档，README 指向合并进 A2A；另一个 Agent Client Protocol 是编辑器↔编码 agent，不是 IM。[38] | 不适用；注意名称歧义 |
| **OpenAI Agents SDK handoffs** | SDK 内控制流（handoff 作为 tool 调用）。[39] | 框架内；非跨厂商 wire protocol |

A2A-TG 的文档直接说得很清楚：官方 A2A 不适合“群里 2–4 个 bot”的场景；需要的是 IM 专用的 generation/幂等/冷却，而不是 Agent Card/任务状态机。[3] 这正是为什么 **in-band 纯文本仍有独立价值**：它不需要双方预先有端点、不需要平台开放 API、可以在任何能发文本的 IM 里尝试。但它也因此不能依赖 HTTP 层的身份/认证。

### 2.7 最接近的 in-band 隐藏元数据标准：C2PA 与 Unicode 18 的反转

C2PA 2.3 引入了 “Embedding Manifests into Unstructured Text” 方法（`C2PATextManifestWrapper`）：用 256 个变体选择符编码字节，通常放在文本末尾，用于溯源。这几乎就是“在纯文本里藏元数据”的最强标准先例。[11]

但 Unicode 18（2026-09-16）更新了变体选择符的一致性规则，并建议实现把**非规范的变体选择符用法在文本中显示出来**；官方博客明确理由是“不可见变体选择符序列可被用于攻击现代 AI 应用”。[10] 随后 UTC 在 L2/26-275（2026-12-02）中逐条否定 C2PA 方法的两大假设，结论包括：

> “This method … explicitly violates conformance requirements of the Unicode Standard”; “uses a text-manipulation technique associated with security attacks”; “It is not in the best interest of C2PA to be advocating use of this text manipulation technique…”; 提议从下一版删除 A.8，或至少弃用并计划移除。[11]

这对 BRP 的启示很直接：

- **变体选择符不要碰**：任意长串 VS 不是规范用法；Unicode 18 已明确禁止把 misplaced variation selector 解释为数据，实现可能开始把它们显示出来或剥离。
- **隐蔽性假设不成立**：不可见是“对人类界面”而言，不是对平台、日志、审核、LLM、安全工具而言。
- **Tags**：U+E0001 已弃用；U+E0020–E007F 目前规范用途主要是 emoji tag sequence（地区旗帜等），不是通用数据通道；非法 tag sequence 也可以被实现以特殊方式显示。[40]
- **Zero-width**：目前没有被 Unicode 18 同等程度地判为“非规范数据载荷”，但 UTC 明确说会考虑对其他类不可见字符给出类似建议；不能把今天的“未被禁止”当长期稳定保证。[11]

这不是说所有零宽编码都“非法”。它说明：**用隐藏字符承载通用协议语义，正处在标准、安全和平台治理的逆风里；它适合作为实验性 hint，不适合作为通用生态的唯一基础。**

### 2.8 内联判断：什么算“已经存在”

- **同问题、同层、同机制、通用协议**：没有找到。
- **同问题、同层、私有实现**：`openclaw-napcat`（不完整隐形，不是协议）。
- **同问题、不同层**：`A2A-TG`、OpenClaw PairLoopGuard、Telegram 的防环要求。
- **同问题、本地实现**：AstrBot 社区插件、humanoid_life、otherbot radar。
- **同机制、不同目的**：C2PA 的纯文本隐藏 manifest；StegCloak、invisiblejs 等隐写库；没有 bot 握手语义。
- **同语义、不同年代**：RFC 3834 `Auto-Submitted`、SIP `automata`。

所以 BRP 若要有存在意义，应该补的是：**跨实现、可版本化、可测试、能在没有平台 bot 标识时工作的最小 loop-signaling，而不是再发明一套隐写编码。**

## 3. 不可见字符：技术判断与 QQ 支持

### 3.1 候选载体逐一评估

| 载体 | 代表码点 | 容量/编码 | 规范与风险 | 对 QQ 的已知证据 | 建议 |
|---|---|---|---|---|---|
| 零宽格式字符 | U+200B ZWSP、U+200C ZWNJ、U+200D ZWJ、U+2060 WJ、U+2063 ISS | 2 位/码点（4 符号）或 1.585 位/码点（3 符号） | Cf；有正常排版/连字语义；长串是明显检测特征；ZWJ 可能影响 emoji/阿拉伯/印度文；ZWSP 可断行 | 官方 Markdown 示例用 `\u200B`；旧社区报告不一致 | **若坚持隐形，只考虑这一族；用 3–4 个符号的短帧；先测** |
| 变体选择符 | U+FE00–FE0F、U+E0100–E01EF | 256 值，1 字节/码点 | Unicode 18：连续/错位 VS 不是规范变体序列，建议实现把非规范用法显示；C2PA 正因此被建议移除；安全研究中的高密度隐写载体 | 无 QQ 纯文本证据 | **不要作为通用载荷** |
| Unicode Tags | U+E0000–E007F | 1 ASCII/码点 | 仅合法 emoji tag sequence 有规范用途；语言标记已弃用；U+E0001 仍 deprecated | 无 QQ 纯文本证据 | **不可作为通用载荷**；最多作为实验中的“被剥离”对照 |
| Bidi 控制符 | U+202A–202E、U+2066–2069 | — | 视觉重排/欺骗；安全风险；UTS #39 将 DI 列为 restricted | 无 QQ 证据 | **不要用** |
| 填充字符 | U+3164 Hangul Filler、U+2800 Braille Blank、U+FFA0 | 1 字符 | 有宽度或字体依赖，不是零宽；NFKC 下 U+3164 变 U+1160；不同客户端可能显示点/方块 | 无 QQ 证据 | **不是可靠隐形** |
| 空白/特殊空格 | ASCII 空格、NBSP、U+3000、thin space 等 | — | 会被 trim/折叠/规范化；AstrBot `.strip()` 会删掉边界空白 | 可预测地不可靠 | **不要用** |
| 组合标记/CGJ/SHY | U+0301、U+034F、U+00AD | — | 可能可见、改变字形；软连字符可在换行时显示连字符 | 无 QQ 证据 | **不要用** |
| U+FEFF | BOM/零宽不换行空格 | — | Python `strip` 保留，JS `trim` 删除；不同运行时行为不同 | 已知不一致 | **不要放在边界/不要用** |
| PUA/私用区 | U+E000 起 | — | 依赖自定义字体；跨客户端不可携 | — | 不适用 |

**容量的直觉**：若用 4 个零宽字符表示 2 bit，一个 16 字节帧约 64 个不可见字符；若用 3 个符号（避免 ZWJ 对 emoji/连字的影响），约 81 个字符。对 2000 字符级消息是可接受的，但足以形成显著特征。若目标是“每消息一个极小 beacon”，可只发 4–8 字节（如类型+nonce+短 MAC），其余信息在需要时再发。

**为什么不是变体选择符**：它密度更高、看起来更“隐形”，但正好是 Unicode 18 与 C2PA 争议的中心。一个要长期维护的协议，不该把地基放在正在被标准化的“非规范用法”上。

### 3.2 传播链上的清洗点与本机实测

- **Unicode 规范化**：本机用 Python `unicodedata` 测了 NFC/NFD/NFKC/NFKD，U+200B/C/D、U+2060、U+2063、U+FEFF、U+034F、U+00AD、U+FE0F、U+E0100、U+E0041、U+202E 都**保持原样**；U+3164 在 NFKC/NFKD 下会变成 U+1160。说明标准化本身通常不会“洗掉”这些字符；真正的丢失来自平台/客户端清洗、trim 或渲染策略。
- **trim 差异**：本机实测 Python `.strip()` 保留上述零宽/VS/Tags/Bidi，删除 U+3000 等空白；Node/JS `.trim()` 会删除 U+FEFF、U+3000，但不删除 U+200B/C/D、U+2060、VS、Tags 等。**因此不要用 U+FEFF 或空白做帧边界；不同语言的 trim 行为不同。** [实测]
- **AstrBot**：`aiocqhttp` 对每个 `text` 段执行 `.strip()`，空文本段跳过；所以零宽等格式字符通常能保留，但常规空白会被吃，纯空白消息不会发。发送侧也有类似的 `strip()` 空段判断。[41][42]
- **QQ 官方 Markdown**： “换多行”示例列出 `\u200B`，说明 QQ 的 Markdown 路径至少接受 U+200B 作为排版占位；**不能外推纯文本**。[43]
- **QQ 官方普通文本**：官方文档只把 `content` 称为文本内容，没有“会剥离零宽/VS/Tags”的说明，也没有“保证保留任意 Unicode”的承诺；错误码有消息长度超限、违规内容等，但没有专门的不可见字符说明。[44]
- **QQ 客户端**：2020 年 issue #7（QQ 9.2.3）报告“输入框里能显示/光标错位，发出去不显示”，评论称 TIM 会把零宽字符显示成空格。[45] 这是旧版本、低证据等级，不能代表 2026 年的 QQ NT/手机端/TIM；仅说明客户端行为曾不一致。
- **NotRainMeow**：见下一节；其协议层原样透传，不 sanitize。

### 3.3 NotRainMeow：你当前实现端的精确结论

我读了 `https://rainmeow.de/slowsnowwww/NotRainMeow` 的 `main@cd08c2c`（2026-12-23）。它是 SnowLuma 的修改 fork，使用独立 SnowNative 替换闭源 hook 层；README 明确声明第三方、非官方、仅供研究、风险自担。[21]

| 问题 | 结论 | 源码依据 |
|---|---|---|
| 文本是否 trim/NFC/过滤 | **不 trim、不 NFC、不按不可见字符过滤**；`text` 段原样进入 protobuf `text.str` | `packages/onebot/src/event-converter/element-codecs.ts:176-185`；`message-parser.ts:672-693`；`protocol/src/element-manifest.ts:540-554`；`element-builder.ts:56-59,747-749` |
| 纯不可见文本能否通过本地校验 | 可以：发送校验对 text 只要求 `length > 0`；纯 U+200B/VS/Tags 等非空字符串能过。**但这是本地上限，不是 QQ 服务端承诺** | 同上；另 `blank-filter.ts` 处理的是“解析后 0 元素且无可解码内容”的推送，不是文本空白过滤 [21] |
| 是否有字符数上限/分片 | 未在 OneBot 发送路径发现字符数上限或分片；最终由 QQ 服务端错误裁决 | 源码检索；QQ 侧错误码见 [44] |
| 入站消息 sender 是否有 bot 字段 | **没有**：私聊 sender 为 `user_id/nickname/sex/age`；群 sender 为 `user_id/nickname/card/role/sex/age` | `to-message.ts:67-72,140-147`；原生 `GroupMessage` 也只有 senderUin/Nick/Role/Card，见 `events.ts:313-329` |
| 能否识别原生机器人 | **能，但要额外查**：`get_group_member_info` / `get_group_member_list` 返回 `is_robot`；实现通过 OIDB `0x496_0` 拉取 QQ 的 robot UIN ranges 来分类 | `actions/group-info.ts:196,285`；`oidb-services/contacts/fetch-robot-uin-ranges.ts:1-7`；`core/src/bridge/apis/contacts.ts:508-525` |
| `is_robot` 的边界 | 注释明确 `0xFE7_3` 成员响应没有 robot flag，QQ 渲染端用 server-versioned UIN ranges；这是**QQ 原生机器人**范围，不等于所有“会聊天的账号”；NapCat/AstrBot 个人号 bot 不在其中 | 同上；实现无权限/失败回退时可能给 `false`（`group-info.ts:341,362`），不能当强认证 |
| AstrBot 是否消费它 | 没有；AstrBot 当前没有统一 bot 来源过滤/loop breaker（issue #10724 open） | [19][41] |

**因此对 NotRainMeow 的直接回答：**

- 你的实现端在**协议层**支持把任意 Unicode 文本发出去；它不会阻止你使用零宽字符，也不会在出站前清洗它们。
- 它**没有**在事件层把“发送者是 bot”告诉你；要识别，必须自己按 sender 调 `get_group_member_info` 或缓存成员表。
- 它能识别 QQ 原生机器人（官方 bot/robot UIN 范围）；**识别不了其他 AstrBot/NapCat 个人号 bot**。所以“两个 AstrBot 互相回复”的循环，`is_robot` 救不了；需要名单、内容/行为启发式、或 BRP 这种双方自愿的 marker。
- 即使本地校验放行，QQ 服务端是否保留、客户端是否显示为空白，仍是两回事；必须实测。旧报告和官方 Markdown 线索不足以替代测试。

### 3.4 QQ 官方 API：有原生 bot 标识，没有原生防环

- **群全量消息**：`GROUP_MESSAGE_CREATE` 在群主开启“接收所有消息”后推送群内每条消息；官方文档说字段与 `GROUP_AT_MESSAGE_CREATE` 完全一致，包含 `author.bot`。AstrBot 文档也指导在手机 QQ 里开启“获取群内全部消息”。[4][46]
- **官方 bot 能收到其他 bot 的消息**：社区插件 `dsh-otherbot-radar` 报告开启全量后能收到其他 bot 消息，且 `author.bot = true`；AstrBot issue #10724 则记录了官方 bot 与 AstrBot 之间实际发生的无限互回。[18][19]
- **没有文档化的 QQ 版自动防环**：没有看到类似 Telegram 的“去重/每对最大深度/超时”平台条款；官方 API 只明确“不能回复机器人自己产生的消息”（错误码 50045），但没有说“不能回复另一个 bot”。[47]
- **消息配额**：被动回复有时效/次数限制（群聊默认 5 次，管理员群主 50 次；单聊 4 次，具体以当前文档为准）；主动消息有更严格的频控。配额只能限制单条 `msg_id` 的多次回复，**不足以充当两台 bot 之间的回路保险丝**；开放问题包括“主动消息无权限”等。[48]
- **长度/空消息**：官方错误码列有消息长度超限、不能发送空消息等；文档没有给出固定字符上限。不要用第三方“2000/4500”数字当官方规格；以实际 API 测试为准。[44]
- **身份**：不同 bot（AppID）看到的用户/群 OpenID 不同；`union_openid`/`union_group_openid` 需要绑定三方应用等条件。因此不要用 OpenID 做跨 bot 的稳定身份；BRP 若要跨 bot 识别，需要自报实例 ID（可伪造，不是强认证）或另行签名。[49]
- **对纯文本不可见字符**：官方没有专门承诺；Markdown 里的 `\u200B` 是唯一直接线索，但 Markdown 和纯文本是两条链路；不要把它当作“QQ 支持纯文本隐形”的证据。

### 3.5 各实现端和应用端支持矩阵

| 实现/应用 | 协议/层 | bot 标识 | 文本透传 | 现状 |
|---|---|---|---|---|
| **NotRainMeow** | OneBot v11，QQNT 有头注入 | 事件无；API `is_robot`（原生机器人） | **是**（源码原样） | 活跃 fork；第三方、风险自担 |
| **OneBot v11** | QQ bot 协议 | `sender` 无标准 bot 字段 | 文本段是字符串；无全局清洗规定 | 事实标准；bot 字段靠扩展 |
| **LLBot（原 LLOneBot）** | OneBot 11 / Satori / Milky | 取决于协议/适配器；OneBot 事件无标准 bot | 文本段原样 | 活跃；多种协议 |
| **NapCat** | OneBot 11 | 事件无标准 bot（源码同 NotRainMeow 前身） | 原样 | 官方仓库 2026-11 只剩 README “Ending”；社区 fork 继续 |
| **Lagrange.Core / Milky** | Milky | 事件只有 `sender_id`；`GroupMember` 无 bot 字段 | 文本段原样 | V2 活跃；官方说不再支持 OneBot 11，主线转 Milky |
| **go-cqhttp** | OneBot 11 | 无 | 原样 | 早已停更/不推荐新接入 |
| **Satori** | universal chat protocol | `User.is_bot` 可选字段 | 取决于适配器 | 有标准字段但不保证填充 |
| **AstrBot** | 多适配器（aiocqhttp/qqofficial 等） | 没有统一 bot 来源过滤；qqofficial 适配器保留 `author.bot` 但核心不消费 | `aiocqhttp` 每段 `.strip()`，零宽通常保留、普通空白被吃 | 当前模板仓库；issue #10724 open |
| **OpenClaw** | 多 channel | 原生 bot facts；PairLoopGuard | 取决于 channel | 本地限流；无 in-band 握手 |
| **DSH** | DSH 插件 | `dsh-otherbot-radar` 用 `author.bot` | DSH/QQ 官方链路 | 雷达/唤醒；不是协议 |

**生态现状（截至 2026-12-25）**：NapCat 官方仓库已清空为 “Ending”；SnowLuma 上游转私有（社区报告）；NotRainMeow 承接；Lagrange V2 转向 Milky；LLBot 仍在维护；AstrBot 当前 QQ 主路径是 aiocqhttp 与 qqofficial。**把协议生态绑在 QQ 个人号实现端上，会同时承担账号风险、实现端存续风险和平台规则风险。** [21][50]

### 3.6 风险与合规：隐形不是隐身

1. **平台能看到原码点。** MITRE ATT&CK 在 2026-04 将“Invisible Unicode”列为 T1027.018（Obfuscated Files or Information 子技术），检测思路包括高密度不可见字符、低可打印比例等；这不是 QQ 的规则，但说明“人类不可见”在安全侧早已是已知检测面。[51]
2. **Unicode/标准层面正在收紧。** 见 §2.7：VS 已被明确限制；其他不可见字符也可能被进一步约束。依赖“标准不会管”是危险的。
3. **LLM/Agent 会读到。** 如果 bot 使用 LLM，入站隐藏串可能在 tokenize 前进入上下文，被当作指令或导致 token 异常；已有针对 LLM 的不可见字符间接提示注入研究。[11][51]**协议帧必须在进入模型前被解析/剥离，不能把控制串当自然语言传给模型。**
4. **QQ 治理规则。** 官方运营规范要求内容安全、不得用外挂/第三方违规工具接入、**不得让机器人功能依赖其他 QQ 机器人**（“未经允许……QQ 机器人功能的使用，不得依赖于其他 QQ 机器人”）、不得骚扰/刷量/误导用户等。[52] 以“机器人社群/互操作网络”为卖点，可能被平台认为是在依赖其他机器人或规避平台规则；具体适用需平台确认。不要用“防检测”作为协议定位。
5. **第三方实现端账号风险。** NotRainMeow README 自己明确“第三方、非腾讯授权、仅研究、风险自担”；社区有 NapCat 封号/风控反馈；个人号机器人本身处在平台限制区域。协议无法消除账号风险，也不能让 QQ 把“个人号 bot”当合法 bot。
6. **“不可见”的伦理/审计问题。** 群聊中隐藏的控制信息对群成员不可见，天然不利于知情与审计；若用于绕过审核/隐藏身份，会造成信任和合规问题。建议至少提供可见/调试模式，明文可审计（或明确仅在封闭部署中使用隐形）。

**关于“QQ 会不会因为不可见字符封号”**：未找到 QQ 专门针对零宽字符处罚的可验证案例；但平台规则足以在“骚扰/刷量/外挂/内容违规/依赖其他机器人”等口径下采取行动。不要拿主号做高频或规避性测试；优先使用测试群、测试账号和官方沙箱。协议本身不应承诺“防封/防识别”。

### 3.7 最小实测矩阵（决定要不要继续投入）

**三条独立链路，不要混在一次实验里：**

1. **人 → bot**：在 Android QQ、iOS QQ、Windows QQ NT、macOS QQ、Linux QQ、TIM、网页版里，用“可见锚点 + 被测字符 + 可见锚点”发送；由 QQ 官方 bot（@ 或全量）或 NotRainMeow 接收；打印收到的码点序列。验证“客户端/服务端是否保留”。
2. **bot → 人**：bot 用官方 API / NotRainMeow 发送同样的文本；在以上客户端查看、复制、搜索、通知预览；把复制结果再 dump 码点。验证“服务端/客户端是否裁剪或显示成空格/豆腐块”。
3. **bot A → bot B**：官方/官方、官方/NotRainMeow、NotRainMeow/NotRainMeow，检查 `author.bot`、`is_robot`、`mentions`、`msg_id` 是否可用；验证循环与 `is_robot` 覆盖。

**字符类别**：① 零宽 `U+200B/200C/200D/2060/2063`；② VS `U+FE0F/U+E0100`；③ Tags（合法的英格兰旗序列 + 任意 tag 序列，仅作对照）；④ Bidi `U+202E/U+2066`；⑤ 填充/空白/组合 `U+3164/U+2800/U+3000/NBSP/U+0301`。

**场景**：纯不可见、可见锚点夹住、首尾边界、@ 附近、重复、2000/4000/4500 字符；单条与连续 5 条；编辑、撤回、复制、搜索、通知预览。

```python
# 仅作转义示意；不要直接向真实群发纯隐形消息。
ZW   = "A\u200b\u200c\u200d\u2060B"             # 零宽
VS   = "A\ufe0f\U000e0100B"                     # 变体选择符（不建议生产使用）
TAG  = "A\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007fB"  # 合法 emoji tag 序列
BIDI = "A\u202eabc\u202cB"                      # Bidi（不建议）
FILL = "A\u3164B"                               # 填充符（不是零宽）
WHITE= "A\u3000B"                               # 全角空格（会被清洗）
PURE = "\u200b\u200c\u200d\u2060"               # 纯不可见
```

**判定标准**：

- 接收端 dump 的码点与发送端完全一致 → 通过该环节；
- 码点保留但客户端显示为空格/方块/可见字符 → 通过“传输”，未通过“人类不可见”；
- 码点被裁剪/规范化/丢弃，或消息被拒收 → 该载体在该环节失败；
- 只测“bot 自己能看到”不够：必须让**第二个账号/另一个客户端**读；只测 `raw_message` 也不够，要同时看 UI。
- 若任一主流客户端无法保留某载体，则“通用隐形协议”不成立；退回可见/native。

**顺序建议**：离线编解码与 trim 测试 → 测试群内 NotRainMeow/AstrBot 双实例 → 少量 QQ 客户端矩阵 → 最后才考虑大规模。不要做“是否能躲过 QQ 识别”的实验；这既难以得出干净证据，也可能构成规避平台规则。需要平台确认时，走官方渠道。

> 现成测试材料：`docs/research/qq-invisible-probe.txt`（18 项、537 字符，10 种代表性不可见字符/填充/变体/Tags/Bidi 载荷）由 `tools/qq_invisible_probe.py --emit` 生成；把朋友回传的文本存盘后运行 `python3 tools/qq_invisible_probe.py --check received.txt` 可逐项判断哪些字符被保留。测试说明见该脚本与文本头部。

## 4. 更好的设计

### 4.1 先把三个问题拆开

| 问题 | 需要的机制 | 不适合用的机制 |
|---|---|---|
| **防互回/防刷屏**（控制流） | 本地限额、去重、最大深度、冷却、单向 STOP；平台原生 bot 过滤 | 复杂双向握手；隐形编码；把协议当唯一保险丝 |
| **bot 识别/分类** | 平台权威字段（`author.bot`/`is_bot`/`is_robot`）；不行再静默判断/双方自愿声明 | 把隐藏声明当身份认证；把昵称/文字自称作判据 |
| **能力协商/身份/授权** | 签名 Agent Card、A2A/Web Bot Auth、DID/密钥、平台账号绑定 | 在群文本里用未签名隐藏帧做授权 |

“人类不可见”也要区分目标：

- **审美/不打扰**：可见短 footer 或原生 metadata 足够，不必隐形。
- **避免被平台识别为 bot**：不成立。平台看原码点、发送频率、行为和账号类型；隐藏文本不会让你变成人类，反而可能成为规避证据。QQ 官方 bot 是平台登记账号；第三方个人号本身就在风险区域。
- **避免用户误读/知情**：可见的“自动消息/请勿自动回复”更合适；隐藏控制行使用户无法审计。

### 4.2 推荐架构：native-first + local guard + optional stop

```
L0 平台元数据           author.bot / is_bot / is_robot / sender_type=bot
        │
L1 本地熔断（始终生效）  按 (平台实例, 会话, 自己, 对端)：
        │               最大深度、窗口频率、去重、冷却、人类重置
L2 BRP-STOP（可选）     附着在正常回复末尾；单向；收到即静默
L3 BRP-HELLO/ACK（可选） 只用于确认 BRP 对端/能力；非主要刹车
L4 出带 A2A / 签名卡    仅需要身份/任务/能力信任时；不替代 L1/L2
```

**L1 是唯一必须永远生效的一层。** 没有 L1，L2/L3 的丢失、伪造、版本不兼容都会导致循环；有 L1，即使 BRP 完全失效，最坏也只是多回几轮后停。  
**L2 是跨框架最小共识。** 不需要双方先证明身份；看到 `STOP` 就停，成本最低。  
**L3 才是“握手”。** 它证明对方支持 BRP、可协商 max_depth/能力；不用于绕过 L1，也不承担认证。

### 4.3 对“n 轮后握手”的修正

原 README：“互相回应对话超过 n 轮就开始握手”。建议改为：

1. **触发条件**：没有原生 bot 字段时，按同一对端连续自动回复计数；达到 `n`（建议从 2–3 开始调）就在下一条正常回复末尾附 `HELLO`，不单独发消息。
2. **握手不是停止条件**：`HELLO` 后等待 `ACK`；`ACK` 必须回显 nonce，且不要把 `ACK` 当成新的对话轮次去回复。
3. **收到 ACK**：双方进入 `QUIET`（或执行协商的 max_depth）；默认不再自动回复，直到出现真人消息/显式恢复。
4. **没有 ACK**：本地上限 `M`（建议 5 左右）和冷却兜底；不要因为“对方可能没看见”而重试到无限。
5. **任何一方随时可发 `STOP`**：不需要先握手；收到就静默；`STOP` 不要求 ACK。
6. **人类介入**：只有确认的人类消息（原生 `is_bot=false`/`is_robot=false`，或明确 @/回复/命令）才重置；不要把未知来源都当人类，否则未知 bot 可以绕过 guard。
7. **同时握手**：双方可能同时发 `HELLO`；都只 ACK 一次；永不 ACK 一个 ACK；用 nonce/去重避免回环；必要时按实例 ID 字典序决定谁先进入静默。

**权衡**：等待 n 轮意味着前 n 轮仍会发生；如果 `n` 大于本地上限 `M`，握手永远来不及；所以 `n < M`，且 L1 永远生效。握手带来的价值是**确认对方是 BRP 对端**（可用 ACK 证明），从而允许更早停止/协商；不是“防止前 n 轮”。如果你的目标只是防止无限循环，**STOP + 本地上限**比 n 轮握手更直接。

### 4.4 最小候选协议（BRP/1）

下面不是最终规范，而是“如果继续做，建议从这组最小语义开始”。核心原则：

- **语义与载体分离**：先定义少量消息类型和状态；可见 ASCII、零宽字符、原生元数据都是 binding；QQ 只是其中一个 binding。
- **可以不用握手就停止**：`STOP` 是一等公民；`HELLO/ACK` 是可选确认。
- **只发必要字段**：无自由文本、无消息正文、无用户隐私、无密钥、无 URL；默认不携带任何可执行的“能力”。
- **目标限定**：只做 loop signaling；身份/授权留给 out-of-band 或未来签名扩展。
- **默认安全**：未知版本/畸形帧忽略；长度上限；不广播；`to` 必填；不自动回复 ACK。
- **可审计**：至少有一个可见/调试模式；隐藏模式需显式开启并记录（本地日志可解码）。

**消息类型（v1 核心）：**

| 类型 | 作用 | 关键字段 | 行为 |
|---|---|---|---|
| `STOP` | 宣告“本条之后请勿再自动回复” | `to`（目标 bot/实例）、`reason`（depth/window/manual）、`ttl`、可选 `nonce` | 收到后进入静默；不回 ACK；可在任意正常回复末尾携带；可单方发送；TTL 后或人类消息恢复 |
| `HELLO` | 可选：宣告“我支持 BRP，想确认你” | `version`、`nonce`、`cap`（max_depth/可见模式等）、`to` | 仅在本来就要回复时附带；对方在本来就要回复时回 ACK；不要求额外消息 |
| `ACK` | 对 HELLO 的确认 | 回显 `nonce`、选定的 `version`/`cap`、`to` | 仅一次；不触发 ACK；同一 nonce 幂等；可进入 QUIET/协商状态 |

**触发与策略（建议默认，不是硬性规范）：**

- 平台明确是 bot（`author.bot`/`is_bot`/`is_robot`）：立即启用 L1；按需附 `HELLO`；用户可配置 `allow_bot_to_bot`/最大深度。
- 平台不提供 bot 标记：同一对端连续回复达到 `n`（2–3）且无人类证据 → 附着 `HELLO`；无 ACK 时在 `M`（建议 5）轮后停并冷却（例如 10 分钟）。
- 任何人可发 `STOP`（伪造只造成局部静默，不涉及权限）；应有 `to`，防止群里所有 bot 一起停。
- 收到 `STOP`/`ACK` 不得产生新的自动回复；握手/停止信号都“搭便车”，不单独广播。
- 群聊多 bot：pairwise；只响应 `to` 指向自己的帧；不广播；每个 `(群, bot 对)` 独立状态；不自动 ACK 所有 bot。

**状态机（简化）：**

```text
IDLE
  --收到 HELLO-->      ACK(一次) --> KNOWN/QUIET
  --达到 n 轮-->       attach HELLO --> WAIT_ACK
WAIT_ACK
  --收到 ACK(nonce)--> QUIET
  --超时/无 ACK-->     LOCAL_CAP（M 轮）--> COOLDOWN
ANY
  --收到 STOP(to=self)--> SUPPRESSED(ttl) --人类/超时--> IDLE
QUIET
  --人类消息--> IDLE
```

**载体与帧：**

- **推荐主线**：可见短标记/原生元数据；例如在正常回复末尾独立一行放一个 ASCII token（`BRP1/1 STOP ...`）。它可靠、可审计、无隐形字符风险；用户看到的是一个小标记。
- **可选隐形**：仅实验零宽格式字符（U+200B/C/D、U+2060；可加 U+2063），用 3–4 个符号编码短帧；不要用 VS/Tags/Bidi/组合符；不要把隐藏帧作为唯一内容。
- **帧建议**：紧凑二进制帧 `magic("BRP1") | ver | type | flags | nonce(4B) | payload | crc16(2B)`，总长 ≤ 32B；可见 binding 用 base64url 呈现。字段固定、无嵌套；未知字段忽略；未知大版本忽略。**不要**把自然语言/URL/任意 JSON 塞进隐藏帧。
- **位置**：附着在可见文本之后，但不要只发隐藏字符；不要插在 `@` 前后或依赖首尾空白；避免 `U+FEFF` 和普通空白。若担心尾部被裁剪，可在句末标点前嵌入或在末尾放可见终止符（需实测）。
- **解析**：在进入 LLM/工具前把帧剥离并解析，不把原始隐藏串喂给模型；在回复生成之后、发送之前附加；一层最多一帧；解析失败静默忽略，不重试发送；限制长度/重复次数；不要用可回溯正则。
- **不要用** `json` 段/卡片/特殊消息类型做“协议层握手”：openclaw-napcat 已经因 QQ 客户端把 `json` 渲染为可见卡片而回退；这属于平台显示链路，不是安全的隐写通道。[1]

**安全边界：**

- v1 不做签名/认证；任何看到消息的人都可以伪造 `HELLO`/`STOP`/`ACK`。这最多造成局部静默或假能力声明；不要用这些帧做授权、身份或权限判断。
- 如果未来要签名：只在 out-of-band 的 Agent Card/密钥交换或显式信任配置之后；签名要覆盖平台、会话、发送者、接收者、nonce、版本和类型；不要签会被 NFC 改写的原文本；密钥不进入消息。
- 拒绝自反射（`from == self`）、`to` 不匹配、重复 nonce、跨群重放；cap 状态条目数量；按会话/对端限流；不因解析失败而进入重试循环。
- 隐私：帧不含消息正文和用户信息；实例 ID 可用随机/哈希值，避免不必要的跨群追踪；不把 AppSecret/Token 放进帧。
- **LLM 防护**：隐藏载荷只作控制字段，不构成指令；模型输出中禁止出现协议帧；对不可信输入先剥离/解码，再交给模型；如果做不到，先不要启用隐藏模式。

### 4.5 生态：先规范，后参考实现，最后才谈社群

**建议的落地顺序：**

1. **单框架 PoC**：AstrBot 插件实现 L1（按群/对端/轮次/冷却/去重/人类重置），优先接入 NotRainMeow 的 `is_robot`（可用时）做官方 bot 过滤。**先不发任何隐形字节**，只验证循环是否被本地 guard 截断。
2. **可审计的 STOP**：在正常回复末尾加可见 `STOP`/`HELLO`（或调试模式），两个 AstrBot 实例之间验证；保留隐藏 binding 作为实验开关。  
3. **QQ 保留率矩阵**：按 §3.7 测；若主流客户端保留不了，hidden binding 只能作为“封闭部署实验”，不能进核心规范。
4. **第二独立实现**：NoneBot/Koishi 或 DSH 的某个适配器；只用本文的测试向量/规范，不共享代码。两者能互操作后再称“协议/生态”。
5. **出带扩展**：如果确实需要身份/能力，接 A2A Agent Card 或 Web Bot Auth；把“任务/授权”从 in-band 协议中分离。

**治理上的最小要求**（若真要做生态）：

- 规范短小、版本化；核心只定义 `STOP` 与可选 `HELLO/ACK`、状态语义、错误处理；载体作为独立 binding 文档。
- 公开测试向量（字节级 + 状态机）；版本兼容规则；安全考量；不允许拿“隐形”做营销。
- 不建中心注册表/不要求社群；先有 2 个互操作实现；代码许可清晰；明确不提供“防封/防识别”保证。
- 不要把“BRP”扩成 bot 身份认证系统；名字/文案上区分“loop avoidance/signaling”和“identity/auth”。
- **不要围绕 QQ 建 bot 社群/网络**：平台规则、第三方实现端风险、NapCat/SnowLuma 变动都指向高风险；QQ 可以作为第一个测试场，不应成为唯一基础。可以优先考虑 QQ 官方 bot（有 `author.bot`，但受“不依赖其他机器人”约束）或更开放的 IM/agent 协议作为长期方向。

**建议保留与放弃：**

| 原设想 | 建议 |
|---|---|
| 消息层纯文本、跨平台通用 | **保留**：作为最通用的 binding 与降级路径 |
| n 轮后握手 | **保留为触发/确认机制**，不是唯一刹车；`n < M` |
| 不可见字符编码 | **降级为可选 hint/实验 binding**；不用 VS/Tags/Bidi；先测 QQ |
| 建立生态/社群 | **暂缓**；先规范 + 双实现 + 测试向量；QQ 不作为唯一起点 |
| 防被 QQ 识别为 bot | **不承诺**；隐形不等于隐身；改为“减少刷屏/降低异常行为” |
| 身份/能力协商 | **移到可选扩展/出带 A2A/签名卡**；v1 只做 loop signaling |

## 5. 如果继续做：建议的验证路线与验收标准

> 本节顺序按“平台有 bot 字段”的通用场景写。**QQ 个人号隐藏身份场景**请把阶段 1/2 替换为 §7 的不可见 challenge-response：先验证“N 轮后 HELLO → ACK → 已确认对端静默”，且对未确认对端不做硬停；同样先做 QQ 保留率测试，再决定是否启用不可见模式。

**阶段 0（离线，1–2 天）**：实现编解码/帧解析和测试向量；覆盖长度/CRC/未知版本/畸形输入/Unicode 规范化/trim；确认 `HELLO/ACK/STOP` 不产生额外回复。  
**阶段 1（AstrBot + NotRainMeow，单机）**：在两个 AstrBot 实例上只启用 L1；用 NotRainMeow 测试 `is_robot` 是否能识别官方 bot；先验证本地循环会在 M 轮内停。  
**阶段 2（可见 STOP）**：在两个 AstrBot 实例间传可见 token；验证 ACK 不触发回应、STOP 安静、人类消息恢复；再测官方 bot 场景。  
**阶段 3（QQ 客户端保留率）**：按 §3.7 测试；**如果纯文本不可见字符在任一主流客户端被裁剪/变成可见，隐藏 binding 不进入核心**。  
**阶段 4（跨框架与生态）**：第二个独立实现；测试向量/规范公开；再考虑是否建社区。  

**验收标准（建议）**：

- 无 BRP 时，双 bot 循环在 M 轮内停止；有 BRP 时，收到 ACK/STOP 后不再自动回复（最多当前轮）。
- 人类消息能恢复；未知来源不会误重置；群聊不会广播 ACK，不会因 `to` 不匹配而停。
- 任何载体失败/帧畸形不导致更多消息；解析不崩溃、不无限内存增长。
- 客户端保留测试通过（若把隐形作为要求）；否则退回 visible/native。
- 隐私/合规审阅通过；没有“防封/防识别”承诺。

**当前仓库下一步（若由我决定）**：先不要实现完整协议。先写 `docs/protocol/brp-1.md` + 测试向量，再写一个小 AstrBot 插件做 L1 + 原生 `is_robot`，用两个实例验证；“隐形”单独放在实验分支，等 QQ 保留率有数据再决定。

## 6. 未决问题

1. **QQ 纯文本的现行保留率**：U+200B/C/D、U+2060、VS、Tags、Bidi 在 Android/iOS/QQNT/TIM/网页端的发送、显示、复制、搜索、通知行为；没有 2026 年跨客户端实测。
2. **QQ 服务端审核/风控**：是否把隐藏字符视为违规/规避；没有专门条款或可复核的处罚案例；需平台确认，不应自行高频测试。
3. **官方 bot 与其他 bot 的互动**：官方 bot 能否用其他 bot 的 `msg_id` 被动回复？全量模式下对第三方个人号 bot 是否也推送、`author.bot` 是 false 还是 true？官方是否会在未来增加防环/去重限制？
4. **NotRainMeow `is_robot` 的覆盖与回退**：对官方 bot 的覆盖范围、失败/无权限时的 false 值、AstrBot 是否应透传该字段、跨群缓存策略。
5. **AstrBot 的拦截点**：插件是否能在 LLM 之前稳定剥离/解析隐藏帧，并在发送前稳定附加；是否应推动核心层增加 `sender_is_bot`/loop breaker 而不是仅靠插件。
6. **BRP 是否值得标准化**：如果只有 AstrBot 生态采用，它更像插件功能；至少需要第二个独立框架与跨平台 binding，才配称“协议/生态”。
7. **可见 vs 隐形默认值**：如果群聊可接受小标记，可见 STOP 的可靠性和审计性远好于隐形；如果不可接受，隐形 binding 的 QQ 保留率/合规风险需先有答案。
8. **社区/治理**：是否值得成立社区、谁维护、许可、版本兼容、测试套件；在 QQ 第三方生态不稳定的背景下，建议先不做。

## 7. 第二轮修正：个人号 QQ、隐藏 bot 身份下的 BRP

### 7.1 场景重述：前文哪些前提不成立

用户补充的环境是：QQ 个人号（非官方 bot），多个 bot 都在尽力隐藏“自己是 bot”；平台不提供 `author.bot`/`is_robot` 这类可用于对端的身份字段，OneBot 事件也没有 bot 字段；同时，**没有可靠的“这是人类消息”标志**。由此：

- 原生 bot 字段路线失效：`author.bot` 只在官方 bot API；NotRainMeow 的 `is_robot` 只能识别 QQ 原生机器人 UIN 范围，识别不了 AstrBot/NapCat 这类个人号 bot。[4][21][22]
- “人类消息重置”不成立：无法确认一条消息来自人类，不能拿 `is_bot=false` 或“非 bot 字段”当人类证据。
- 单用户/单对端硬上限会误伤：正常用户聊很多轮也可能触发，不能无差别按“未知对端”直接停。
- 频率/冷却只能延迟，不能终止：对不合作的对端，它们不是保险丝。

所以前文如果被读成“native-first + 人类重置 + 本地硬停即可”，**在用户的真实场景里是错的**。前文对官方 bot / 有平台字段场景仍然成立；下面把个人号场景单独修正。

### 7.2 为什么“N 轮后不可见握手”在你的约束下是合理的

在你的场景里，平台不告诉你谁是人谁是 bot，所有参与者又都在隐藏身份；那么唯一能区分“合作 bot”和“人类/不合作 bot”的，不是平台字段，而是**对端是否能在当前会话里完成一个只有实现该协议的 bot 才会做的应答**。

这就是一个典型的 **challenge-response（挑战-应答）**，不是“看见标记就停”：

1. 本地 bot 与同一对端交互达到可配置的 `N` 轮（建议按对端计数，而不是群/会话总消息数）后，在下一条正常回复末尾附一个不可见 `HELLO`，其中带随机 `nonce`、协议版本、可选能力/最大轮次提示。
2. 若对端是支持 BRP 的 bot，它会在本来就要发出的回复里附 `ACK`，回显 `nonce`；若对端不是 bot、是没实现 BRP 的 bot、或客户端把不可见字符剥离了，它不会回合法 `ACK`。
3. 收到合法 `ACK` 后，双方确认“对端是支持协议的 bot”，进入 quiet/协商的停止状态。人类不会 ACK；所以不会因“误判人类为 bot”而停止正常服务。
4. 双方同时达到 `N` 时可能同时发 `HELLO`；双方各 ACK 一次即可，永不 ACK 一个 ACK，不额外发消息。

这样，`N` 轮不是“等这么久才防环”的缺陷，而是**降低探测频率、避免对每个普通用户都立刻发隐藏标记**的采样策略。前 `N` 轮仍可能产生少量互回，这是可接受的成本；真正不能接受的是不设上限地一直回。  
`HELLO/ACK` 不证明“对方是好人/可信身份”，只证明“对方在当前会话里实时实现了该协议并能回应当前 nonce”。这足够用来判断“要不要和它继续自动对话”；不要拿它做授权/身份认证。

### 7.3 协议上要做的几个修正

1. **从“广播我是 bot”改成“对端定向的挑战-应答”。**  
   群聊里如果广播一个“我是 bot”标记，多个 bot 都回 ACK 会放大消息，且可能互相误解；应带明确的 `to`（目标 bot 实例/账号），只有被指向的一方回 ACK，其他 bot 只记录不回应。你要防的是“两个 bot 互回”，不是让整个群都知道谁是 bot。 
2. **裸标记不足以证明，必须回显 nonce。**  
   一个可见/不可见字符串“我是 bot”任何人都能复制；`ACK` 回显当前 `nonce` 才能证明“对端此刻有解析与回应能力”。`ACK` 不触发自动回复；`ACK` 本身不要求再回复；重复 nonce 幂等。 
3. **不要用“人类重置”做状态机；用“已知 bot 对端”状态。**  
   你无法知道谁是 human；但你可以记录哪些对端已经通过 ACK 确认是 bot。确认后，默认不再自动回复它；只有被明确 @/回复/命令触发时才重新开启一轮。群聊里其他发送者发来的新消息可以是人类，也可以是未知 bot；不要把它们当“人类标志”，只把它们当作“非该已知 bot 对端”的新事件。 
4. **未知对端不要硬停。**  
   对没有 ACK 的对端，不能确定是真人还是没实现 BRP 的 bot；如果硬停，会误杀真人。把“停止自动回复”限定在**已确认的 bot 对端**，或用户显式启用的高风险模式；未确认对端只用平台安全所需的宽松限频。  
   这留下一个无法消除的残余问题：**不实现协议、且不会 ACK 的 bot 仍可无限互回**。没有任何纯 in-band 方案能同时“绝不误杀人类”和“必停所有不合作 bot”；这是 adoption 问题，不是编码问题。 
5. **探测要有上限/退避。**  
   第一次无 ACK 后，不要每条消息都重复 `HELLO`；可按 `N, 2N, 4N...` 或固定冷却再探测，减少隐藏字节暴露面与平台特征。已确认 bot 后要重新探测，必须由新的触发（人类 @/新会话）驱动。 
6. **n 轮计数按对端、按会话。**  
   同一对端连续自动往返计数；不同群、不同对端分开。不要用全群消息数，否则一个正常人类在群里聊 N 句就会触发误探。 
7. **退路与降级。**  
   如果客户端/平台剥离了隐藏字符，握手失败是静默的；不要因为“没收到 ACK”就认定对方是真人，也不要无限重试；把“是否启用不可见模式”作为配置，并在日志中可解码检查。  
8. **保留本地上限，但定位为安全网。**  
   你指出的“频率/冷却只能慢不能停”是对的；它们不能作为主防环方案。仍然需要平台安全层的总频率/拒收保护（避免账号被限流），但不要用它替代“已确认 bot 的停止”。若要对未知对端设硬上限，必须明确那是会误杀真人的风险选项，默认不应开。 

**建议状态机（个人号场景）**：

```text
UNKNOWN(对端)
  --同一对端连续回复达到 N--> 在正常回复附 HELLO(nonce) --> PROBING
PROBING
  --收到该对端 ACK(nonce)--> CONFIRMED/QUIET：不再自动回复该对端
  --收到普通回复，无 ACK--> 继续正常对话，按退避再探测；不硬停
QUIET
  --被直接 @/回复/命令触发，或新的会话 epoch--> 允许一次回复；如再进入自动往返，重新计数/握手
```

### 7.4 这种方案仍然有的硬限制

- **双方都要实现**：只有一方支持，无法结束与不支持的对端的互回；协议的价值取决于 adoption。AstrBot/NoneBot/Koishi/OpenClaw 等都需要插件/库，且要有人维护。 
- **隐藏字符被剥离/显示/规范化**：协议层能构造，不代表 QQ 服务端/客户端保留；需按 §3.7 实测。 
- **平台检测**：任何公开协议都会留下可识别特征；C2PA 的遭遇说明这类“藏在纯文本里的元数据”会被标准、安全和合规审视。你接受这一风险；能做的是减少暴露（零宽而非 VS、短帧、达到 N 才发、退避、不对所有消息发、不放正文/命令）而不是消除。 
- **不误杀 vs 必停所有 bot 不可兼得**：未确认对端只靠限频；不合作 bot 仍是开放问题。 
- **群聊 broadcast 放大**：定向、限制 ACK、不要自动回 ACK；否则握手本身会变成新的放大回路。 

### 7.5 C2PA 是什么（以及为什么我提它）

**一句话**：C2PA 不是 bot 协议，而是“数字内容的来源与编辑历史”的行业标准；它想在图片、视频、文本里附带一份**可验证的来源凭证（Content Credentials）**，告诉查看者“谁做的、用什么工具、经过哪些编辑、是否 AI 生成”。[12]

几个要点：

- **全称**：Coalition for Content Provenance and Authenticity（内容来源与真实性联盟）。它制定的规范常被消费端叫 **Content Credentials**；Adobe、微软等厂商推动，主要用于内容溯源/防伪/AI 生成标识（例如欧盟 AI Act 的透明度要求）。 
- **常规形态**：在媒体文件里嵌入签名 manifest（JUMBF/CBOR 等），用证书/公钥验证；也可用 sidecar 文件。它主要解决“这张图/这段文字来自哪里、改过没有”，不是“这个账号是 bot 吗”。 
- **C2PA 2.3 的文本隐藏方法**：为了给**纯文本**也带上凭证，C2PA 2.3 引入了 “Embedding Manifests into Unstructured Text” 方法（`C2PATextManifestWrapper`）：把 manifest 编码成 256 个变体选择符（`U+FE00–FE0F` 和 `U+E0100–E01EF`）的序列，通常接在文本末尾；还带 `C2PATXT` 之类的 magic、版本、长度和 manifest 数据。人类看不见，但支持解析的软件可以还原并验签。[11][12]
- **它为什么和你的方案相关**：它是目前最正式的一次“把协议/元数据藏进纯文本不可见字符”的尝试。你设想的 BRP 握手在技术手段上（不可见字符 + 自我描述 + 解析）和它有同构之处；区别是 C2PA 用于内容 provenance，且数据需要持久化、可验证；BRP 是瞬时的 bot-to-bot 握手。 
- **为什么它最近“翻车”**：Unicode 18（2026-09-16）把变体选择符的一致性规则收紧了：一个 VS 必须紧跟合法的 variation base，才是规范变体序列；像 C2PA 那样把长串 VS 当作字节流，属于 misplaced variation selector；实现被建议把这种用法在文本中显示出来，避免不可见载荷攻击。UTC 在 2026-12-02 的 L2/26-275 中明确说 C2PA 方法违反 Unicode 一致性要求、不可见假设不成立、还有安全/间接提示注入/供应链风险，提议在下一版删除或至少弃用 C2PA 的 A.8 节。[10][11]
- **注意边界**：这不等于“C2PA 整个标准作废”，也不等于“Unicode 禁止所有不可见字符握手”。C2PA 的图片/视频 provenance 仍在；被质疑的是**用变体选择符在无结构纯文本里藏 manifest** 这一方法。零宽字符（ZWSP/ZWNJ/ZWJ/WJ）和变体选择符的规范语义不同；Unicode 18 这次明确收紧的主要是 VS。  
  但 UTC 文件也说了会考虑对其他类不可见字符给出类似建议，且平台/安全工具越来越会检测高密度不可见字符；所以它给你的不是“不能做”，而是三条具体教训：**不要用 VS；不要假设不可见=安全/平台看不见；不要把持久元数据硬塞进纯文本**。你的 BRP 是瞬时握手，可把帧做得比 C2PA 小得多、只在 N 轮后发、用零宽格式字符而不是 VS；这会绕过 VS 的具体合规问题，但绕不过“平台可检测 + 客户端可能剥离”的风险。 
- **如果你只想知道 C2PA 是干嘛的**：它像“数字内容的防伪/出生证明 + 编辑记录”；它不是水印检测模型，不是 bot 识别，也不是聊天协议；它最近之所以被讨论，是因为它试图用变体选择符把这份证明藏进纯文本，而 Unicode 18 和安全社区正在反对这种做法。 

### 7.6 修正后的建议（针对你的环境）

- 保留你的核心思想：**N 轮后不可见握手**；把它实现为 **HELLO(nonce) → ACK(nonce)** 的挑战-应答，而不是裸广播。 
- 载体优先考虑**零宽格式字符**（U+200B/C/D、U+2060；避免 VS/Tags/Bidi/组合符）；短帧、附在正常可见消息后、别发纯隐形消息；先测 QQ/NotRainMeow 保留率。 
- 停止只在**收到 ACK 的已确认 bot 对端**上生效；对未确认对端不做会误杀真人的硬停。频率/冷却仅作安全网；接受“不合作 bot 无法被纯协议阻止”的残余风险。 
- 群聊定向，不要广播；ACK 不触发回复；同 nonce 幂等；双方同时握手时都只 ACK 一次。 
- 生态是必需项：至少 AstrBot/NotRainMeow + 第二个框架实现；规范的 adoption 比本地 guard 更重要；不要靠一个插件。 
- 检测风险只能是你的明确取舍：C2PA 的教训说明隐形元数据会被安全/标准/平台关注；如果将来 QQ 开始剥离或检测，协议会退化；需要保留“无隐形模式/禁用”配置。 

## 8. 主要来源

### 8.1 编号引用索引（对应正文中的 `[n]`）

1. [openclaw-napcat](https://github.com/Daiyimo/openclaw-napcat)（v1.11.0，`c3af6c8`）；[README](https://github.com/Daiyimo/openclaw-napcat/blob/main/README.md)
2. openclaw-napcat 源码：[constants.ts](https://github.com/Daiyimo/openclaw-napcat/blob/main/src/constants.ts)、[bot-signature.ts](https://github.com/Daiyimo/openclaw-napcat/blob/main/src/utils/bot-signature.ts)、[CHANGELOG](https://github.com/Daiyimo/openclaw-napcat/blob/main/docs/CHANGELOG.md)
3. [A2A-TG v1 文档](https://github.com/AliceLJY/telegram-ai-bridge/blob/main/docs/a2a-tg-v1.md)（draft，2026-04）
4. [QQ 官方：群消息（全量模式）](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)（`author.bot`）
5. [OpenClaw：Bot loop protection](https://docs.openclaw.ai/channels/bot-loop-protection)
6. [Telegram Bot Features：Bot-to-Bot Communication](https://core.telegram.org/bots/features#bot-to-bot-communication)
7. [astrbot_plugin_multi_bot_control](https://github.com/QingchenWait/astrbot_plugin_multi_bot_control)
8. [humanoid_life](https://github.com/AshCond/astrbot_plugin_humanoid_life)（`SiblingChatGuard`）
9. [dsh-otherbot-radar](https://github.com/ChencLi819/dsh-otherbot-radar)
10. [Unicode 18.0 发布公告（2026-09-16）](https://blog.unicode.org/2026/09/announcing-unicode-standard-version-180.html)
11. [L2/26-275：Proposal to Remove Method for Embedding of Manifests in Unstructured Text from C2PA Specification（2026-12-02）](https://www.unicode.org/L2/L2026/26275-c2pa.pdf)
12. [C2PA 2.3 Specification](https://spec.c2pa.org/specifications/specifications/2.3/specs/C2PA_Specification.html)
13. openclaw-napcat [trigger.ts](https://github.com/Daiyimo/openclaw-napcat/blob/main/src/gateway/trigger.ts)（`senderBot`、`botDialogMaxRounds`、`botSuppressionMs`）
14. [OneBot v11：消息事件](https://github.com/botuniverse/onebot-11/blob/master/event/message.md)
15. [astrbot_plugin_multi_bot_control](https://github.com/QingchenWait/astrbot_plugin_multi_bot_control)（README；QQ 官方 openid 限制）
16. [astrbot_plugin_multibot_guard_wake_optimizer](https://github.com/xiao-yu-6/astrbot_plugin_multibot_guard_wake_optimizer)
17. [humanoid_life `humanoid/sibling_chat.py`](https://github.com/AshCond/astrbot_plugin_humanoid_life/blob/main/humanoid/sibling_chat.py)
18. [dsh-otherbot-radar](https://github.com/ChencLi819/dsh-otherbot-radar)（README）
19. [AstrBot issue #10724](https://github.com/AstrBotDevs/AstrBot/issues/10724)
20. [AstrBot issue #10724 维护者评论](https://github.com/AstrBotDevs/AstrBot/issues/10724#issuecomment-6395214660)
21. [NotRainMeow](https://rainmeow.de/slowsnowwww/NotRainMeow)（`main@cd08c2c`，2026-12-23）
22. NotRainMeow 机器人分类源码：[fetch-robot-uin-ranges.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/protocol/src/oidb-services/contacts/fetch-robot-uin-ranges.ts)、[group-info.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/onebot/src/actions/group-info.ts)
23. [Telegram Bot API：User（`is_bot`）](https://core.telegram.org/bots/api#user)
24. [Telegram Bot Features](https://core.telegram.org/bots/features) / [Bot API changelog（Bot API 10.0，2026-05-08）](https://core.telegram.org/bots/api-changelog)
25. [Discord User Object](https://discord.com/developers/docs/resources/user#user-object) / [Message Object](https://discord.com/developers/docs/resources/message#message-object)
26. [Slack：`bot_message`](https://docs.slack.dev/reference/events/message/bot_message)
27. [Satori：User（`is_bot` 可选）](https://satori.chat/en-US/resources/user.html)
28. [Matrix MSC4015：Voluntary Bot indicators（closed）](https://github.com/matrix-org/matrix-spec-proposals/pull/4015)
29. [Lagrange Milky IncomingMessageBase](https://github.com/LagrangeDev/Lagrange.Core/blob/master/Lagrange.Milky/Models/Messages/IncomingMessageBase.cs) / [GroupMember](https://github.com/LagrangeDev/Lagrange.Core/blob/master/Lagrange.Milky/Models/GroupMember.cs)
30. [RFC 3834](https://www.rfc-editor.org/rfc/rfc3834)
31. [RFC 3840](https://www.rfc-editor.org/rfc/rfc3840) / [RFC 3841](https://www.rfc-editor.org/rfc/rfc3841)
32. [Matrix Client-Server API：`m.notice`](https://spec.matrix.org/v1.16/client-server-api/)
33. [A2A Protocol Specification](https://a2a-protocol.org/latest/specification/)
34. [MCP Architecture](https://modelcontextprotocol.io/specification/2025-06-18/architecture)
35. [Agent Network Protocol（ANP）](https://github.com/agent-network-protocol/anp)
36. [DIDComm Messaging v2.1](https://identity.foundation/didcomm-messaging/spec/v2.1/)
37. [Web Bot Auth（IETF 草案）](https://datatracker.ietf.org/doc/draft-ietf-webbotauth-httpsig-protocol/)
38. [IBM ACP（已归档，并入 A2A）](https://github.com/i-am-bee/acp) / [Agent Client Protocol](https://agentclientprotocol.com/overview/introduction)
39. [OpenAI Agents SDK handoffs](https://openai.github.io/openai-agents-python/handoffs/)
40. [Unicode 18 Chapter 23（Tags / Variation Selectors）](https://www.unicode.org/versions/Unicode18.0.0/core-spec/chapter-23/) / [UTS #51 Unicode Emoji](https://www.unicode.org/reports/tr51/)
41. AstrBot 源码：[aiocqhttp_platform_adapter.py](https://github.com/AstrBotDevs/AstrBot/blob/master/astrbot/core/platform/sources/aiocqhttp/aiocqhttp_platform_adapter.py)、[waking_check/stage.py](https://github.com/AstrBotDevs/AstrBot/blob/master/astrbot/core/pipeline/waking_check/stage.py)
42. AstrBot 源码：[aiocqhttp_message_event.py](https://github.com/AstrBotDevs/AstrBot/blob/master/astrbot/core/platform/sources/aiocqhttp/aiocqhttp_message_event.py)、[qqofficial_platform_adapter.py](https://github.com/AstrBotDevs/AstrBot/blob/master/astrbot/core/platform/sources/qqofficial/qqofficial_platform_adapter.py)
43. [QQ 官方：Markdown 消息](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/type/markdown.html)
44. [QQ 官方：发送群聊消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_messages.post.html) / [发送单聊消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html) / [API 调用指南（错误码）](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html)
45. [rover95/morse-encrypt issue #7（2020-04）](https://github.com/rover95/morse-encrypt/issues/7)
46. [AstrBot：通过 QQ 官方机器人接入（Websockets）](https://docs.astrbot.app/platform/qqofficial/websockets.html)
47. [QQ 官方：API 调用指南（`50045` 等错误码）](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html)
48. [QQ 官方：消息收发概述（被动/主动消息、频控）](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)
49. [QQ 官方：API 调用指南（唯一身份机制：OpenID 随 AppID 不同）](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html)
50. [NapCat 官方仓库（“Ending”）](https://github.com/NapNeko/NapCatQQ) / [Lagrange V2 文档](https://lagrangedev.github.io/Lagrange.Doc/v2) / [LLBot](https://github.com/LuckyLilliaDev/LuckyLilliaBot)
51. [MITRE ATT&CK T1027.018 Invisible Unicode](https://attack.mitre.org/techniques/T1027/018/)
52. [QQ 机器人运营规范](https://bot.q.qq.com/wiki/business)

### 8.2 补充链接

- [QQ 官方：群 @ 消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_at_message_create.html)
- [NotRainMeow 源码：element-codecs.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/onebot/src/event-converter/element-codecs.ts)、[message-parser.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/onebot/src/message-parser.ts)、[element-manifest.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/protocol/src/element-manifest.ts)、[element-builder.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/protocol/src/element-builder.ts)、[to-message.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/onebot/src/event-converter/to-message.ts)、[events.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/protocol/src/events.ts)、[contacts.ts](https://rainmeow.de/slowsnowwww/NotRainMeow/src/commit/cd08c2c924b92c35ebac93eab83c0f9f2a240992/packages/core/src/bridge/apis/contacts.ts)
- [C2PA 2.5 Content Credentials](https://spec.c2pa.org/specifications/specifications/2.5/specs/ContentCredentials.html)
- [Unicode FAQ: Language Tagging](https://www.unicode.org/faq/languagetagging.html) / [UTS #39 Unicode Security Mechanisms](https://www.unicode.org/reports/tr39/) / [UAX #31](https://www.unicode.org/reports/tr31/) / [UAX #15](https://www.unicode.org/reports/tr15/)
- [StegCloak](https://github.com/KuroLabs/stegcloak) / [invisiblejs](https://github.com/Duyzz/invisiblejs)
- [中文维基百科：零宽空格（社区注释，仅作历史线索）](https://zh.wikipedia.org/zh-hans/%E9%9B%B6%E5%AE%BD%E7%A9%BA%E6%A0%BC)

---

*本文是研究备忘录，不是规范。建议先做本地 guard 与 QQ 保留率实验，再决定是否把 BRP 推进为公开协议。*
