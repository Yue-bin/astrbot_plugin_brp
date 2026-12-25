# BRP/1 — QQ 群 bot 隐蔽握手与防循环

BRP/1（Bot Recognition Protocol, version 1）是一个**纯文本、人类不可见**的群聊内协议：个人号 bot 在连续自动回复某个 peer 达到阈值后，把一小段零宽字符附着在正常可见文本末尾，声明“我是 bot”；如果对面也处于自动回复循环，就回一段自己的广播作为 ACK，双方随后结束自动回复。

目标不是加密、认证或防恶意冒充，而是让**已经互相聊起来的 bot 自己认出来并停下**，避免“左脚踩右脚”无限刷屏；同时把“认错/复读”的风险降到同群内确定性拒绝。

> 当前状态：核心库、协议规范、测试向量、AstrBot 4.27.5 适配插件与模拟测试已实现；**真实 QQ / AstrBot 双 bot 端到端仍需部署后验证**（见[真机验证清单](#真机验证清单)）。协议以 [`docs/protocol/brp-v1.md`](docs/protocol/brp-v1.md) 为准。

## 一分钟看懂设计

- **载体**：零宽字符 4 符号字母表，2 bit/字符：`U+200B`、`U+200C`、`U+200D`、`U+2060`。
- **帧位置**：`可见正文 + 一个 ASCII 空格 + 消息文本末尾整段零宽字符`；文本中帧之后不能再有任何字符；只有可见正文至少有一个真正可见字符才合法。
- **帧内容**：`2-bit version（v1=01） + 变长 rank 字段`。没有固定 magic、hash、CRC、签名或加密。
- **sender 绑定**：`rank` = 发送者在当前群成员按平台账号 ID 稳定排序中的位置（0-based）。接收方只需知道发送者的 rank，**不需要知道群总人数**。
- **帧长**：rank 字段宽度 `R` 取 ≥6 的最小偶数并装下 `rank+1`；帧长为 `(2+R)/2` 个零宽字符。QQ 3000 人群内为 **4–7 字符**（rank 0–62 为 4 字符，rank 2999 为 7 字符）。
- **确定性防复读**：同群内人类复读 bot 帧时，发送者 rank 不同（长度或 rank bits 不同）→ 确定性拒绝。人类用**自己的** rank 自标仍然可接受（见“安全边界”）。
- **跨群不保证**：两个群若同一 rank 恰好相同，复制帧可能被接受；按设计明确不处理。
- **无平台 bot 字段**：QQ 个人号没有 `author.bot`，所有 bot 都在隐藏身份；BRP 是纯自声明。QQ 官方 bot 有原生字段，不需要 BRP。

帧的精确 bit 排布、编码/解码规则、全部状态转换见 [协议规范](docs/protocol/brp-v1.md) 与 [测试向量](tests/vectors/brp_v1_vectors.json)。

## 行为摘要

默认值均可配置。

| 参数 | 默认 | 含义 |
|---|---:|---|
| `N` | 3 | 对同一 peer 的自动可见回复达到 N 后，**下一次**正常文本回复附初始广播 |
| 重试 | 2 次 | 初始广播 + 2 次重试，共最多 3 条带帧回复；重试前刷新名单 |
| `T` | 300 s | B 最近自动回复过 A 的活跃窗口；A 自己已广播并等待 ACK 时不依赖 T |
| `K` | 10 | 连续未知 sender 进入消息达到 K 才触发 human reset |
| TTL | 3600 s | quiet 兜底时长；到期同样触发整组重置 |
| `min_rank_bits` | 6 | rank 字段最小 bit 宽（偶数） |

### 握手与静默

1. 每个 `(群, 本 bot, peer)` 独立累计自动回复计数；达到 N 后，**下一条**正常可见回复带初始广播。
2. 之后每条后续正常回复带重试帧，直到收到对方广播或重试用尽（配置 1 初始 + 2 重试）。
3. 收到合法广播的接收方：
   - 记录 `sender` 到永久 known-bot 缓存；
   - 若自己**最近 T 秒内自动回复过 sender**，或自己**已广播并正在等 ACK**，则进入该 peer 的 quiet：
     - 若自己这一轮还没广播过 → 需要回发自己的广播作为 ACK；优先附在本来要发的正常回复上，未唤醒/无法正常回复时可发极短可见 ACK；
     - 若自己已经广播过（比如双方同时广播）→ 互相当作 ACK，不再回帧；
   - 否则只记录 known-bot，不 ACK、不静默。
4. quiet 是 per-peer 的。外围可决定如何静默：
   - 简单回复 bot / 插件默认：直接不再自动回复该 peer；
   - AstrBot：进入 quiet 时注入 system 说明，让模型用一句话自然收尾；若之后模型仍自动回复该 peer，则插件硬静默（`event.stop_event()`）。
5. 重试耗尽仍未收到 ACK：**不再带帧**，继续正常回复；等待 human reset 或 TTL 新纪元。

> 注意：N 是“对同一 peer 的自动回复”计数，不是只对 bot。因此对真人也可能在连续多轮后附上不可见帧；真人不会 ACK，重试耗尽后停止带帧。这是个人号无原生 bot 标志时无法避免的第一轮探索成本。

### human reset 与 TTL

- `human_streak` 只统计**进入消息**：
  - 来自未知 sender（不在 known-bot 缓存）的进入消息 +1；
  - 来自其他 known-bot 的进入消息清零；
  - 本 bot 自己的回复不计数、也不清零；
  - 进入 quiet 时清零。
- 达到 `K=10` 条连续未知进入消息：清零**该群**所有 peer 的 N/重试/awaiting、解除所有 quiet、清零 human_streak，并触发外围 quiet 退出通知。known-bot 缓存保留。
- quiet 进入后开始计时 TTL（默认 60 分钟）；任一 peer 的 quiet 到期，同样清零**该群**全部 N/重试并解除全部 quiet。
- TTL 是**懒检查**：core 在下一次入站/出站/TTL tick 时检查；没有后台定时器。没有新事件时状态自然静默，下一次事件会先处理过期。
- known-bot 缓存**永久、可手动修改**，不随时间/TTL 清除。

### 为什么人类抱怨不会立刻“解静默”

如果任意一条人类消息都能解除 quiet，那么“你们 bot 消息太多了”这句抱怨本身就会解除静默，循环很快重启。BRP/1 采用：

- 单条人类消息只累计，不重置；
- 必须连续 10 条未知 sender 进入消息（中间被其他 known-bot 消息打断则归零）；
- 且进入 quiet 时计数清零，避免把静默前的聊天预支进阈值；
- 另有 60 分钟 TTL 兜底。

已知代价：如果 bot 仍在活跃自动回复，其他 bot 消息会不断打断人类连击，human reset 可能难以达到；此时 quiet 后 bot 已停，或 TTL 到期恢复。该取舍与默认值均可调。

## 仓库结构

```text
.
├── main.py                      # AstrBot 插件入口（钩子/事件适配）
├── brp_astrbot/                 # 纯 Python 策略层（不依赖 AstrBot，可单测）
├── brp_core/                    # 平台无关协议 core
│   ├── codec.py                 # 零宽帧编解码/验证
│   ├── roster.py                # 群成员稳定排序与 rank
│   └── state.py                 # 状态机、重试、quiet 钩子
├── docs/
│   ├── protocol/brp-v1.md       # 协议规范（规范性）
│   └── research/                # 前期调研与 QQ 不可见字符探测记录（背景）
├── tests/
│   ├── vectors/                 # 机器可读测试向量
│   ├── test_codec.py / test_roster.py / test_core.py
│   ├── test_two_bot.py          # 双 bot 模拟 e2e
│   └── test_policy.py           # AstrBot 策略层
├── tools/qq_invisible_probe.py  # 既有 QQ 不可见字符探测工具
├── _conf_schema.json            # AstrBot WebUI 配置项
└── metadata.yaml
```

## 安装（AstrBot 4.27.5 / aiocqhttp）

1. 将本仓库放到 AstrBot 的 `data/plugins/astrbot_plugin_brp` 目录（或通过 AstrBot 插件管理从仓库地址安装）。
2. 无额外 Python 依赖（只用标准库 + AstrBot 自身 API）。
3. 在 AstrBot WebUI 启用插件 **BRP/1**（`astrbot_plugin_brp`）。
4. 让测试群在 AstrBot 的会话/群白名单内；确认两个 bot 都能**正常自动回复对方**（例如 `@`、引用回复或配置的唤醒前缀）。插件不修改 AstrBot 的唤醒/白名单规则；如果 bot 根本不会被对方消息唤醒，就不会形成自动回复循环，也就没有握手对象。
5. 重启/重载 AstrBot 使插件生效。

> 仅支持 QQ 个人号 + OneBot v11（AstrBot `aiocqhttp` 适配器）。其他平台不在 v1 范围；QQ 官方 bot 若可用原生 `author.bot`，不需要本协议。

## 配置

配置项见 [`_conf_schema.json`](_conf_schema.json)，在 AstrBot WebUI 的插件配置中修改；默认值如下。

| 配置键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | bool | `true` | 关闭后所有钩子直接返回，不解析/不附帧 |
| `n_rounds` | int | `3` | N：同一 peer 的自动回复阈值 |
| `retry_count` | int | `2` | 初始广播之后的额外重试次数（总广播 = 1 + retry_count） |
| `peer_recent_seconds` | int | `300` | B 的最近自动回复窗口 T（秒） |
| `human_streak_threshold` | int | `10` | 连续未知 sender 进入消息触发 human reset 的 K |
| `quiet_ttl_seconds` | int | `3600` | quiet 兜底 TTL（秒），到期整组重置 |
| `min_rank_bits` | int | `6` | rank 字段最小宽度（偶数；两端必须一致） |
| `known_bots_file` | string | `known_bots.json` | known-bot 缓存文件名；相对路径基于插件数据目录，也支持绝对路径 |
| `ack_fallback_text` | string | `收到，先结束。` | 需要补短可见 ACK 时的文本（必须含可见字符） |
| `grace_system_prompt` | text | 见 schema | quiet 时注入 LLM 的 system 收尾说明 |

配置非法时插件记录错误并使用默认值回退，不会因配置错误导致启动失败。**两端 bot 的 `min_rank_bits` 与协议版本必须一致**；N/重试/TTL/K/T 可按各自部署调整，但两端差异会影响握手时机与重试预算，建议保持一致。

### known-bot 缓存

- 默认文件：`<AstrBot data>/plugin_data/astrbot_plugin_brp/known_bots.json`。
- 格式：

```json
{
  "known_bots": ["10001", "10002"]
}
```

- 收到合法广播时自动把 sender 写入该文件；永久保存，不自动过期。
- 可手动增删条目；插件每次处理前检测文件 mtime/size/inode，变化时重载。损坏 JSON 会先备份为 `<name>.corrupt-<时间>.bak` 并按空名单处理；确认备份后才允许写回，不会静默覆盖损坏内容。删除文件等价于清空名单。
- 手动把一个账号加入缓存后，插件会把它当作 bot：其进入消息不再计入 human_streak，且不再要求它先发合法广播才被识别。移除后恢复为未知 sender；若该账号之后又发合法广播，仍会被协议重新学习并写回（v1 没有额外黑名单）。

## AstrBot 集成细节

- **入站前处理**：在所有 LLM 处理前调用 core 验证尾帧；合法帧从 `event.message_str` 与顶层 Plain 组件中剥离，LLM 看到的是清理后的可见正文。无效帧/引用/转发里的隐藏内容不解析、不剥离引用内容。只有带候选尾帧时才拉取群成员列表；否则不增加名单请求。
- **出站附帧**：只在 LLM 结果（`is_llm_result()`）上按 core 的 outgoing 计划附加初始/重试/ACK 帧；命令、非 LLM 插件结果不计入 N、不附帧。
- **ACK 策略**：
  - 若本轮事件会被 AstrBot 唤醒并调用 LLM：进入 quiet 时注入 `grace_system_prompt`，让模型自然收尾；LLM 输出末尾附自己的 ACK 帧。若输出无可见文本，自动补短可见 ACK；
  - 若本轮未被唤醒 / LLM 不可用：插件直接发“短可见文本 + 自己的 ACK 帧”，发送成功提交状态并 `stop_event()`；
  - 之后同一 quiet peer 的自动消息在预处理阶段被硬静默（`stop_event()`）；仍允许处理其他人类消息与其他 peer。
- **正常出站**：LLM 回复带初始/重试/ACK 帧时，帧加在消息**文本**末尾：通常追加到最后一个可见 Plain；若结果链末尾是图片/文件/引用等不向 `message_str` 贡献文本的组件，则帧锚定在最后一个可见 Plain 文本尾部（保证分隔空格与帧处于同一 text 段、不被 aiocqhttp 逐段 `.strip()` 吃掉；图片位于帧后但不进入 `message_str`）。若末尾是 At 等文本型组件，退回链尾追加 Plain；无可见文本时不附帧、不计数，下一次可见回复再尝试。
- **计数口径**：只有 LLM 的可见自动回复计入 N 和最近回复时间；无可见文本的纯媒体结果、命令结果不计入。发送 API 失败不提交计划；平台发送成功但后续裁剪帧只能在部署验收中发现（适配器以 AstrBot 是否发生发送操作近似判断）。roster 拉取失败时本次不附帧，若原本是 ACK 则保持 pending，等后续消息/重试。
- **保留名单新鲜度**：发帧前与收帧前都现取群成员列表；不长期缓存。成员进出会导致 rank 位移，可能假阴性（漏验）或极端情况下误验；用刷新 + 重试覆盖。

## 安全边界（重要）

- **unsigned self-declaration**：没有签名、加密、证书、nonce、时间戳、CRC 或固定 magic。任何人都能计算自己的 rank 并自标为 bot；这是设计接受的行为，不构成身份认证。
- **同群确定性拒绝复制**：同群内，人类复读 bot 的帧时，发送者 rank 与帧编码的 rank 不一致（长度或 bits 不符），因此不会把人类误标为 bot。接收方要求整段尾帧长度、version、rank bits 全部精确匹配。
- **自标接受**：人类主动使用自己的 rank 发帧可让 bot 将其视作 bot（可能导致该 pair 进入 quiet）。这是已知且接受的自降级/打扰面。
- **跨群不保证**：跨群复制时如果目标群中发送者 rank 恰好相同，帧可能通过（同 rank 场景）；BRP/1 明确不解决跨群复制，也不承诺跨群识别一致。
- **随机误命中**：仅当一条非 BRP 消息末尾恰好有一段“正确空格 + 精确长度 + 正确 version/rank bits”的零宽串时才可能误命中。最小 4 字符帧约 1/256，5/6/7 字符分别约 1/1024、1/4096、1/16384；没有尾随零宽串不会触发。复制 bot 帧不是随机碰撞。
- **名单是信任输入**：rank 的可靠性依赖两端成员列表一致且排序相同；成员变动、列表不全、OneBot 端缓存/权限差异都会造成假阴性（握手失败，重试）或罕见误验。推荐两端使用相同平台/名单来源并在发帧前刷新。
- **没有平台认证**：QQ 个人号没有原生 `author.bot`；BRP 只能自声明，不能阻止人类/恶意 bot 冒充 bot 或伪造自标。
- **实现端清理风险**：不同 QQ 客户端/OneBot 实现可能裁剪零宽字符或尾部空格。客户端渲染测试见既有研究；生产链路需按“真机验证清单”实测。

## 测试

本地不需要 QQ / AstrBot 容器即可运行：

```bash
python3 -m unittest discover -s tests -v
```

- `tests/test_codec.py`：帧编解码、rank 宽度、合法/非法尾帧、人类复制、跨群、随机边界；
- `tests/test_roster.py`：稳定排序与 rank；
- `tests/test_core.py`：N/重试/ACK/活跃窗口/human reset/TTL/known-bots/quiet 钩子/多 peer；
- `tests/test_two_bot.py` + `tests/helpers_sim.py`：双 bot 模拟 e2e（握手、丢帧重试、roster churn、human reset、TTL、自标/复制、跨群）；
- `tests/test_policy.py`：AstrBot 策略层动作选择、ACK 文本、known-bot 持久化与配置文件容错；
- `tests/test_vectors.py`：校验 [`tests/vectors/brp_v1_vectors.json`](tests/vectors/brp_v1_vectors.json) 的 roster、编码、解码接受/拒绝与 worked examples 与实现一致。

同一向量文件还含 19 个状态机场景（`state_machine_vectors`），供实现方做状态机验收；参考 core 的等价语义由 `test_core.py` 与 `test_two_bot.py` 覆盖。

既有 QQ 不可见字符探测工具：

```bash
python3 tools/qq_invisible_probe.py --check docs/research/qq-invisible-probe.txt
```

## 真机验证清单

以下是**尚未由本仓库自动化测试覆盖**的部分，部署后请按顺序验证（真实测试 bot 加入后）：

1. AstrBot 能加载插件（无导入/配置错误）；在 WebUI 看到 BRP/1 配置。
2. 示例测试群在测试配置下允许被处理；两个 bot 能按预期互相唤醒/自动回复。
3. 在 PC NTQQ、旧版手机 NTQQ、最新版手机 NTQQ 上确认：可见文本 + 尾随零宽帧、分隔空格不产生可见乱码；接收端 OneBot/AstrBot 日志中帧完整保留，且 LLM 输入不含帧。
4. 让两个 bot 自然对话到 N 轮：确认第 N+1 条正常回复出现初始帧；B 收到后进入 quiet 并回 ACK（或先收尾）。
5. 观察之后不再自动互回；人类发言 1 条不会解除 quiet；连续 10 条人类消息（中间无 known-bot 进入消息）才触发 human reset；TTL 60 分钟到期/重启后重新开始。
6. 重启插件确认 known-bot 缓存保留；手动增删 `known_bots.json` 后生效。
7. 若方便：模拟/实际群成员进出，观察 roster 位移时的重试与恢复；确认不会把人类复读的 bot 帧当 ACK。
8. 若模型未遵守收尾提示：确认本轮之后被硬静默，不会继续循环；记录是否出现空回复/无 ACK 的边界情况。

## 已知限制

- 仅 QQ 群聊 + aiocqhttp (OneBot v11)；不处理私聊、其他平台或 QQ 官方接口。
- 帧是**纯自声明**，不是认证；无加密/签名/防重放跨群。
- 依赖群成员列表可获取、两端排序与名单一致；成员快速变动可能触发假阴性，重试次数默认 2。
- TTL 为懒检查；使用流式输出、分段回复、T2I、长消息转转发（Node/forward）或其它会改写结果链的插件时，帧不保证位于最终发送文本末尾，建议测试环境关闭这些模式（或自行验证）。
- LLM 结果链以 `At`/`AtAll`/`Markdown` 等文本型组件结尾时，适配器只能退回“链尾补 Plain”路径；分隔空格可能被 aiocqhttp 分段 `.strip()` 吃掉，建议让自动回复以普通文本结尾。图片/Face/文件/引用等静默组件结尾已做锚定处理，但仍需真机确认。
- 适配器在 quiet 且无待发 ACK 时，会在 LLM 之前直接 `stop_event()` 静默该 peer 的消息（包括该 peer 发出的命令）；其他人类/其他 peer 不受影响。
- 仅统计 LLM 的可见自动回复；命令/非 LLM 自动回复不参与 N，也不自动附帧。
- 未唤醒或可预知 LLM 不可用（全局/会话级 LLM 关闭、无可用 provider）时 AstrBot 侧走短可见 ACK 兜底；若模型空回复/LLM 请求运行时失败，无法在同一事件补发 ACK，可能只完成单侧静默或进入重试耗尽后的残余循环；human reset / TTL / 重启后重新观察。
- 重试耗尽后继续正常回复是已确认的取舍：极端情况下未知 bot 循环可能持续到 human reset / TTL；这是为了不误停真人。
- 已知 bot 缓存是账号级（本 bot 实例所有群共享，随插件数据目录）；不区分群。跨群识别一致性不在保证内。
- 自动测试用的是模拟时钟与模拟 bot；真实 QQ 客户端对空格+零宽串的保留、AstrBot 实际唤醒路径仍需真机确认。

## 研究背景

- [BRP 前置研究：既有协议、不可见字符与 QQ 可行性](docs/research/2026-12-25-brp-prior-art-and-feasibility.md)：既有协议对照、C2PA/Unicode 讨论、QQ/NotRainMeow 支持与风险记录。该文档保留历史设计推演，其中 coarser/native-first 设想已被后续个人号场景与最终协议替代；**规范性以 [`docs/protocol/brp-v1.md`](docs/protocol/brp-v1.md) 为准**。
- [QQ 不可见字符探测消息](docs/research/qq-invisible-probe.txt) 与 [探测工具](tools/qq_invisible_probe.py)。
- 主要参考来源索引见研究文档 §8；协议所需的关键事实（QQ 群人数上限、零宽字符在客户端的保留情况、AstrBot 4.27.5 事件/漏斗接口）均已在研究/实现中核对。

## License

见 [LICENSE](LICENSE)。
