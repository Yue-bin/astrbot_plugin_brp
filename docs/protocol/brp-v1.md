# BRP/1 协议规范（Bot Recognition Protocol, version 1）

> 状态：v1 定稿（2026-12-25）  
> 适用：QQ 群聊（QQ 个人号 bot 场景），同一群内两个实现了 BRP/1 的 bot。  
> 权威依据：`.sleeeeep/plan.md` 的已确认设计 + 任务补充的精确语义；研究背景见 `docs/research/2026-12-25-brp-prior-art-and-feasibility.md`（研究文档不是规范）。  
> 机器可读测试向量：`tests/vectors/brp_v1_vectors.json`。  
> 规范用词：**MUST / MUST NOT** 为强制要求，**SHOULD / SHOULD NOT** 为推荐要求，**MAY** 为可选。实现若偏离 MUST，即不符合 BRP/1。

---

## 1. 范围、目标与非目标

### 1.1 目标

BRP/1 是一个**纯文本、带内（in-band）、无签名**的循环信号协议：

1. 两个 bot 在同一 QQ 群内连续自动回复时，通过“正常可见回复末尾附带零宽帧”的方式，声明“这条消息来自某个可被本次名单排序定位的账号”。
2. 双方在满足条件时把对方视为循环对端：记录为 known-bot、进入 per-peer quiet（静默），并通过互发合法帧（ACK）确认彼此已收到；之后由外围（AstrBot 插件）停止自动回复。
3. 人类介入（连续未知发送者消息）或 quiet TTL 到期时，按群全局重置循环计数与 quiet，开启新纪元；known-bot 缓存永久保留。
4. 协议足够简单：4 个零宽字符、2 bit/字符、2 bit version + 变长 rank 字段；**没有** magic、hash、CRC、nonce、时间戳、签名、证书或加密。

### 1.2 非目标与明确不保证

- **不提供身份认证**：帧是 unsigned self-declaration；任何人只要知道自己在群成员名单中的 rank，就能生成合法帧（见 §7.2）。
- **不做加密、签名、证书、nonce、时间戳、CRC、magic、hash**；v1 不定义能力协商。
- **不处理 QQ 以外平台**；不定义跨平台 binding。
- **不保证跨群**：帧在另一个群是否被接受取决于该群名单下 sender 的 rank 是否恰好匹配；跨群复制不是协议保证的场景（§6.6、§7.3）。
- **不使用群总人数**：帧中不编码群大小；接收方只需要 sender 在当前 roster 中的 rank。完整 roster 仍是计算 rank 的必要输入（§4）。
- **不尝试防止人类自标**：人类自行计算自己的 rank 并附帧时，协议会接受（§7.2）。
- **不阻止不合作 bot**：没有实现 BRP、不发帧的对端不会被本协议直接停止；只有 human reset 启发式作为安全网。
- **不保证 QQ 服务端/客户端保留零宽字符与空格**：这是部署验证项（§9.10、§12）。
- **不处理引用/转发内的隐藏帧**：只解析当前消息顶层可见正文的尾部（§6.1）。
- **不承诺防封、防识别或“隐身”**：零宽序列对平台、日志、审核与 LLM 都是可见的；协议只用于减少 bot 互刷，不用于规避平台识别。
- 不解决非 LLM 插件回复的循环；v1 以“正常可见自动回复”为计数与附帧对象。

---

## 2. 术语

| 术语 | 含义 |
|---|---|
| bot / self | 本协议实现实例；`self_id` 是本 bot 的平台账号 ID（字符串） |
| peer | 同一群内的另一个账号（通常是对端 bot；也可能是自行自标的人类账号） |
| group | QQ 群；所有循环状态、human_streak、quiet、重置按群隔离 |
| roster | 同一群的全部成员平台账号 ID 集合经排序后的名单（含 self、peer 与普通群成员） |
| rank | sender 在 roster 排序结果中的 0-based 位置 |
| frame | 消息末尾的零宽帧：2 bit version + `R` bit rank 字段，映射为 `(2+R)/2` 个零宽字符 |
| visible text / 可见正文 | 消息中帧与分隔空格之前的正文；MUST 至少含一个可见字符（§3.5） |
| separator | 可见正文与帧之间**恰好一个** ASCII 空格 `U+0020` |
| run | 消息末尾整段连续的零宽字母表字符；整段即帧，不允许截取子串 |
| broadcast | 携带合法帧的一次发送；线上只有一种帧格式，初始/重试/ACK 是状态机角色，不是不同帧类型 |
| initial / retry | 本 bot 主动发起的初始广播 / 后续重试广播；都携带本 bot rank 的帧 |
| ACK | 对端广播的确认；就是本 bot 的一个合法帧（附着在正常可见回复或短可见 ACK 上） |
| quiet | per-`(group, self, peer)` 的静默状态；表示本 bot 已确认与 peer 处于循环，外围应停止自动回复 |
| ack_pending | 接收方进入 quiet 时若尚未广播过，需回发 ACK 的标记 |
| awaiting_ack | 本 bot 已广播、尚未收到对端合法帧的标记 |
| active window / T | 接收方“最近 T 秒内自动回复过该 peer”的窗口；默认 300s |
| human_streak | 群级连续未知发送者进入消息计数；默认阈值 K=10 |
| human reset / TTL reset | 群全局重置的两种触发；清空 N 计数、广播尝试、awaiting、ack_pending、quiet、human_streak |
| epoch | 群重置代数；用于防止重置前生成的发送计划在重置后被错误提交（实现细节，非线上字段） |
| known-bot | 永久缓存的已见合法广播发送者集合；bot 级，不因时间/重置自动删除，可手动编辑 |
| N / n_rounds | 自动回复计数阈值；默认 3；第 N+1 次正常回复携带初始广播 |
| retry_count | 初始广播后的重试次数；默认 2（共 3 次广播） |
| R | rank 字段位宽；满足 `R >= max(6, bit_length(rank+1))` 的最小偶数 |

---

## 3. 帧格式

### 3.1 消息布局

一条携带 BRP 帧的消息 MUST 具有如下形式：

```text
可见正文 + U+0020 + 零宽帧
```

- 可见正文 MUST 至少包含一个可见字符（判定见 §3.5）；不得是空串、纯空白、纯零宽/格式/组合不可见字符。
- 发送方 MUST 在可见正文后追加**恰好一个** ASCII 空格 `U+0020`，再追加隐藏帧。
- 零宽帧 MUST 是消息末尾**整段连续**的零宽字母表字符（§3.2）；帧之后 MUST NOT 有任何字符，包括其他零宽字符。
- 同一条消息 MUST 最多携带一个帧；帧 MUST NOT 独立成消息、MUST NOT 出现在引用/转发/卡片等非顶层正文中，也 MUST NOT 只以纯隐藏形式发送。
- 初始广播、重试广播与 ACK 帧 MUST 附着在正常可见文本或短可见 ACK 文本上（§8.5、§9）。
- 可见正文内部是否含其他零宽字符：协议不禁止（只要仍含至少一个可见字符），但发送方 SHOULD 避免；解码只剥离“分隔空格 + 末尾 run”，正文中更早的零宽字符原样保留在 cleaned text 中（§6.5）。

```text
┌───────────────────────┬────────────┬─────────────────────────────┐
│ visible text          │ U+0020     │ zero-width frame (trailing) │
│ ≥1 visible char       │ 恰好 1 个  │ 连续字母表字符，之后无任何字符 │
└───────────────────────┴────────────┴─────────────────────────────┘
```

### 3.2 零宽字母表与比特顺序

字母表固定为 4 个字符；2 bit/字符，**MSB 先**（每 2 bit 按下表映射为一个字符）：

| 2-bit 值 | 码点 | 字符 | 名称 | Unicode 类别 |
|---|---|---|---|---|
| `00` | U+200B | `ZWSP` | ZERO WIDTH SPACE | Cf |
| `01` | U+200C | `ZWNJ` | ZERO WIDTH NON-JOINER | Cf |
| `10` | U+200D | `ZWJ` | ZERO WIDTH JOINER | Cf |
| `11` | U+2060 | `WJ` | WORD JOINER | Cf |

- 不在该字母表中的字符（包括 U+FEFF、U+00AD、U+2063、变体选择符、Tags、Bidi 控制符等）**不是**帧字符。
- 由于 version v1 固定为 `01`，**任何合法 v1 帧的第一个字符恒为 U+200C（ZWNJ）**。
- 字母表字符全部为 Unicode `Cf`，不满足可见字符判定。

### 3.3 比特布局、version 与 rank 字段

帧比特串按发送顺序为：

```text
[ version: 2 bits ][ rank field: R bits ]
```

- **version**：v1 固定为 `01`。解码时 version 不是 `01` 必须拒绝（`UNSUPPORTED_VERSION`）；v1 不定义 `00`、`10`、`11`。
- **rank field**：编码 `rank + 1`，位宽 `R` 位，左侧补零，MSB 先。
- **R 的计算**：

  ```text
  R = smallest even integer >= max(min_rank_bits, bit_length(rank + 1))
  min_rank_bits = 6  (v1 默认，也是互通基准)
  ```

  等价伪代码（Python）：

  ```python
  def expected_R(rank, min_rank_bits=6):
      value = rank + 1
      r = max(min_rank_bits, value.bit_length())   # bit_length(0) == 0；rank>=0 => value>=1
      return r if r % 2 == 0 else r + 1
  ```

- **帧总比特数** = `2 + R`；**帧字符数** = `(2 + R) / 2`，恒为整数。
- 帧内无字节对齐、无填充、无结束符、无 CRC/hash/magic/nonce；`R` 由 **sender 的 rank** 唯一决定，因此帧长度本身参与验证。
- `rank` 必须是非负整数；`min_rank_bits` 必须是 ≥2 的偶数。v1 互通基准为 6；若配置为非 6 值，两端 MUST 使用相同值，否则不保证互通。

### 3.4 帧长与 rank 边界表

由 §3.3 公式推导（`bit_length(rank+1)` 是边界的关键，**不是** `rank` 本身）：

| R | version+rank 总比特 | 帧字符数 | rank 范围 | 说明 |
|---|---|---|---|---|
| 6 | 8 | **4** | 0..62 | 最小帧；`rank+1` ≤ 63 |
| 8 | 10 | **5** | 63..254 | rank 63 起升为 5 字符；`rank 128` 仍为 5 字符 |
| 10 | 12 | **6** | 255..1022 | rank 255 起升为 6 字符 |
| 12 | 14 | **7** | 1023..4094 | rank 1023 起升为 7 字符；QQ 3000 人群最高到此（rank 2999） |
| 14 | 16 | **8** | 4095..16382 | 仅当 roster 至少 4096 人（rank ≥ 4095）才出现；超出 QQ 3000 人群范围 |

- **QQ 3000 人群**：roster 至多 3000 人，rank 至多 2999，因此帧长只会是 4–7 字符。v1 实现 MUST 至少完整支持 4–7 字符（rank 0..4094）。
- **8 字符**：同一公式的自然扩展，仅用于 roster > 4095 人的未来场景；v1 QQ 部署不会出现。实现 MAY 支持 8 字符（测试向量提供 extension 边界 rank 4094/4095）；若声明不支持，遇到 sender rank ≥ 4095 时必须显式拒绝，不得静默错配。
- 常见误算提醒：
  - `rank 128` 仍是 5 字符（`129.bit_length() == 8` → R=8）；
  - `rank 254` 是最后一个 5 字符 rank；`rank 255` 才是首个 6 字符 rank；
  - `rank 1022` 是最后一个 6 字符 rank；`rank 1023` 才是首个 7 字符 rank；
  - `rank 4094` 是最后一个 7 字符 rank；`rank 4095` 才是首个 8 字符 rank。
- 测试向量显式覆盖：0、62、63、64、127、128、254、255、500、1022、1023、1024、2999、4094，以及 extension 的 4095。

### 3.5 可见正文判定

“可见正文至少含一个可见字符”。v1 的判定必须按下列规则（与 `brp_core.codec.has_visible_text` 一致；跨语言实现按 Unicode 属性等价实现）：

```python
import unicodedata

EXTRA_INVISIBLE = frozenset({
    "\u00ad",  # SOFT HYPHEN
    "\u034f",  # COMBINING GRAPHEME JOINER
    "\u115f",  # HANGUL CHOSEONG FILLER
    "\u1160",  # HANGUL JUNGSEONG FILLER
    "\u17b4",  # KHMER VOWEL INHERENT AQ
    "\u17b5",  # KHMER VOWEL INHERENT AA
    "\u180e",  # MONGOLIAN VOWEL SEPARATOR
    "\u2800",  # BRAILLE PATTERN BLANK
    "\u3164",  # HANGUL FILLER
    "\ufeff",  # ZERO WIDTH NO-BREAK SPACE / BOM
})
INVISIBLE_CATEGORIES = frozenset({
    "Cf",  # format
    "Cc",  # control
    "Cs",  # surrogate
    "Cn",  # unassigned
    "Mn",  # nonspacing mark（组合不可见）
    "Me",  # enclosing mark（组合不可见）
    "Zl",  # line separator
    "Zp",  # paragraph separator
    "Zs",  # space separator
})

def is_visible_char(ch: str) -> bool:
    if ch in EXTRA_INVISIBLE:
        return False
    if ch.isspace():            # 空白（含 Unicode White_Space 与常见控制空白）
        return False
    if unicodedata.category(ch) in INVISIBLE_CATEGORIES:
        return False
    return True

def has_visible_text(text: str) -> bool:
    return any(is_visible_char(c) for c in text)
```

说明：

- 空白（空格、NBSP、全角空格、制表/换行等）、格式/控制字符、组合不可见标记（Mn/Me）、私有/未分配/代理码点、以及常见 filler/占位（如上表）都不算可见。
- 组合标记与可见基字组合（如 `e` + U+0301、emoji + U+FE0F）时，正文由基字符满足“可见”。
- 间距组合标记（Mc）算可见；Emoji、CJK、标点算可见。
- 该判定是**必要条件**，不是充分条件：发送方 MUST 保证正文对用户实际可见、非空白/非占位；不得用“技术上通过判定”的不可读字符充数。
- 该判定用于：(a) 编码时拒绝无可见正文的广播/ACK；(b) 解码时拒绝 `空格前正文` 无可见字符的候选；(c) 结构预检查 `has_frame_candidate`。

### 3.6 规范形式（发送方要求）

对一条携带帧的消息：

1. 可见正文 MUST 含至少一个可见字符；SHOULD 不以空白开头/结尾，以避免解码时“分隔空格 vs 正文空格”的歧义（解码仍按 §6 精确去掉一个分隔空格）。
2. 发送方 MUST 追加刚好一个 `U+0020`，随后追加帧；`message == visible_text + " " + frame`。
3. 帧 MUST 为 `encode_frame(self_rank)` 的完整结果；不得添加额外零宽字符、换行或其他后缀。
4. 帧作成前 MUST 使用当前 roster（发送前刷新，见 §4.3）；roster 不可用/自身不在 roster 时 MUST NOT 生成帧，按 §5.4 降级。
5. 帧只允许附着在正常可见自动回复、或（仅 ACK）短可见 ACK 上；命令响应、纯媒体、空文本、纯零宽文本 MUST NOT 附帧。
6. 初始/重试广播 MUST NOT 裸隐发送（不得只发零宽帧）；若这条正常回复没有可见文本（纯媒体/空），MUST 不附帧，等待下一次可见回复再触发（§8.5）。

### 3.7 示例

`roster_g1 = ["10001","10002","10003","10004","10005"]`（rank 依次 0..4），self=`"10001"`（rank 0）：

```text
visible_text = "你好，世界！"
frame        = U+200C U+200B U+200B U+200C
message      = "你好，世界！ " + U+200C U+200B U+200B U+200C
```

- rank 0：R=6，rank+1=1=`000001`，帧比特 `01 000001` → `01|00|00|01` → ZWNJ, ZWSP, ZWSP, ZWNJ。
- rank 63：R=8，rank+1=64=`01000000`，帧比特 `01 01000000` → `01|01|00|00|00` → ZWNJ, ZWNJ, ZWSP, ZWSP, ZWSP。
- rank 2999：R=12，rank+1=3000=`101110111000`，帧比特 `01 101110111000` → `01|10|11|10|11|10|00` → ZWNJ, ZWJ, WJ, ZWJ, WJ, ZWJ, ZWSP。
- 完整逐步推导见测试向量 `worked_examples`（rank 0、63、2999）。

---

## 4. Rank 与 Roster

### 4.1 roster 定义

- roster 是**同一群全部成员**的平台账号 ID 列表（包含 self、peer 以及普通群成员）。
- 账号 ID 以平台原始字符串表示（QQ 为十进制账号字符串）。规范化规则：
  1. 转成字符串；去除首尾空白（QQ 账号 ID 不含空白）；忽略空串；
  2. **按字符串精确去重**（相同 ID 只保留一个）；
  3. 按 §4.2 排序；
  4. 排序后的下标（0-based）即 rank。
- 两端 MUST 使用同一份排序后的名单（同一组成员集合、同一规范化规则、同一排序规则）。任一方使用不完整/过期的成员表都会导致 rank 偏移。
- **帧中不携带群总人数**；接收方只需知道 sender 的 rank 即可验证。计算 sender rank 仍需要完整 roster；roster 不可用时不能验证帧（§6）。
- 成员变动（入群/退群）会改变所有排名在其后的成员 rank。两端 SHOULD 在发送帧前、接收验证前刷新 roster；重试机制用于吸收短时不一致（§4.3、§8）。

### 4.2 排序规则

排序键（确定性）：

1. **纯 ASCII 数字 ID**（非空且全部字符在 `'0'..'9'`）排在前面：
   - 按整数值升序；
   - 整数值相同（例如 `"001"` 与 `"1"`，QQ 实际不会出现）时按原始字符串码点序升序决出先后（仅为确定性；QQ 账号 ID 无前导零）。
2. **非纯数字 ID**（含字母、符号、非 ASCII 数字、空串已忽略）排在纯数字 ID 之后：
   - 按字符串码点（Unicode code point）字典序升序；对 ASCII ID 即字节序。
3. 纯数字 ID 全部先于非纯数字 ID。

参考实现（Python）：

```python
def is_ascii_digits(s: str) -> bool:
    return bool(s) and all('0' <= c <= '9' for c in s)

def sort_roster(member_ids):
    ids = {str(m).strip() for m in member_ids if str(m).strip()}
    numeric = sorted((s for s in ids if is_ascii_digits(s)), key=lambda s: (int(s), s))
    others = sorted(s for s in ids if not is_ascii_digits(s))
    return numeric + others            # rank = index in this tuple

def rank_of(sorted_members, sender_id: str):
    # 返回 0-based rank；sender 不在名单中返回 None
    try:
        return sorted_members.index(str(sender_id).strip())
    except ValueError:
        return None
```

示例：

| 输入成员 ID（含重复/乱序） | 排序后 roster | rank |
|---|---|---|
| `["20002","alice","10001","bob","10002","20001","alice","10001"]` | `["10001","10002","20001","20002","alice","bob"]` | 10001→0, 10002→1, 20001→2, 20002→3, alice→4, bob→5 |
| `["10","2","001","1","abc","10"]` | `["001","1","2","10","abc"]` | 001→0, 1→1, 2→2, 10→3, abc→4 |
| `["1000000", ..., "1000061", "zzz"]`（62 个数字 + zzz） | 数字在前、`zzz` 在后 | `zzz`→62 |
| `["1000000", ..., "1000062", "zzz"]`（63 个数字 + zzz） | 数字在前、`zzz` 在后 | `zzz`→63 |

### 4.3 一致性、刷新与失败处理

- 发送方在生成初始/重试/ACK 帧前 SHOULD 刷新 roster，并使用刷新结果计算 self rank；接收方在验证帧前 SHOULD 刷新 roster，并使用刷新结果计算 sender rank。
- 若发送前 roster 拉取失败，或 self 不在 roster 中：MUST NOT 生成帧（不得猜测 rank）；可见回复/短 ACK 的正常可见部分仍可发送但不带帧；**不推进 broadcast_attempts、不清除 ack_pending**；等下一次刷新/回复再试（§8.5、§8.6）。
- 若接收时 roster 不可用或 sender 不在 roster 中：帧不能被验证，按“无合法帧/未验证”处理（§6.3）；消息文本不变，不据此进入 quiet/记录 known-bot/ACK。
- roster 不一致/成员变动造成的典型结果是**假阴性**（帧被拒 → 重试；重试前刷新，见向量 `sm_roster_churn_false_negative_recovered_by_retry`）；**罕见假阳性**仅在 sender 在接收方 roster 中的 rank 恰好等于另一个 roster 中的旧 rank 时发生（跨群或严重不一致）；依靠刷新、重试上限、human reset/TTL 与外围策略兜底。
- 重试/发送前刷新 roster 是 MUST（在能刷新时）；接收验证前刷新是 SHOULD（可用短缓存，但缓存过期会引入假阴性）。

---

## 5. 编码算法（发送方）

### 5.1 输入与前置条件

- `visible_text`：本条正常可见回复的正文（或 ACK 的短可见文本）；MUST 满足 `has_visible_text(visible_text)`。
- `self_rank`：本 bot 在当前群 roster 中的 0-based rank；由刷新后的 roster 计算。
- `version = 1`，`min_rank_bits = 6`（互通基准）。
- 若本条回复是命令响应或纯媒体（无可见正文）：不进入编码流程，不附帧，不计 N（§8.5）。

### 5.2 步骤与伪代码

```python
FRAME_SYMBOLS = ("\u200b", "\u200c", "\u200d", "\u2060")  # bit value 0..3 -> char
VERSION_V1 = 1

def encode_frame(rank: int, min_rank_bits: int = 6, version: int = VERSION_V1) -> str:
    if rank < 0: raise ValueError
    if version != 1: raise ValueError          # v1 只生成 version=01；测试扩展可参数化
    R = expected_R(rank, min_rank_bits)
    bits = format(version, "02b") + format(rank + 1, f"0{R}b")
    assert len(bits) == 2 + R
    return "".join(FRAME_SYMBOLS[int(bits[i:i+2], 2)] for i in range(0, len(bits), 2))

def encode_message(visible_text: str, rank: int, min_rank_bits: int = 6) -> str:
    if not has_visible_text(visible_text):
        raise ValueError("广播/ACK 必须附着在至少含一个可见字符的正文上")
    return visible_text + "\u0020" + encode_frame(rank, min_rank_bits)
```

### 5.3 不变量

1. `message == visible_text + " " + frame`；分隔符恰好一个 ASCII 空格。
2. `len(frame) == (2 + expected_R(rank)) // 2`；`frame` 中每个字符属于 4 字符字母表。
3. 帧的第一个字符恒为 U+200C；帧后无任何字符。
4. `frame` 是 `rank` 的最小宽度编码：`R >= max(6, bit_length(rank+1))` 且为最小偶数；不得用更宽字段编码同一 rank（发送方）。
5. 可见正文至少一个可见字符；`frame` 不贡献可见性。
6. 一次发送至多一个帧；初始/重试/ACK 同格式，仅由状态机决定角色。

### 5.4 失败降级

- **roster 不可用 / self 不在 roster**：不能得到 `self_rank` → MUST NOT 生成帧；正常可见回复仍可发送（不带帧，不附加尾随空格），不计 broadcast_attempts；若该回复属于正常可见自动回复且不在 quiet，则仍计入 `auto_reply_count` 并更新 `last_auto_reply_at`（§8.5）。ACK 待发时保持 `ack_pending=true`，等后续回复/短 ACK 再试；若无法生成 ACK 帧，不得用无帧的短文本冒充 ACK。
- **本次发送失败（平台/传输错误）**：不提交任何状态：不增加 `auto_reply_count`、不更新 `last_auto_reply_at`、不推进 `broadcast_attempts`、不清除 `ack_pending`；下一次成功发送时按当时状态重新规划（可能仍是 initial/retry/ACK）。
- **正常回复没有可见文本（纯媒体/空）**：不附帧；不推进 attempts；若处于可触发初始广播的状态，等下一次正常可见回复再触发；ack_pending 保持，外围可用短可见 ACK 兜底（§8.6、§9.7）。

---

## 6. 解码与验证（接收方）

### 6.1 输入范围

- 输入是**当前这条消息的顶层可见正文文本**（字符串）。引用、回复预览、转发、卡片、合并转发等内部的文本 MUST NOT 参与解析；只解析本消息顶层正文的尾部。
- 不搜索消息中间的零宽串；不做正则回溯式搜索；不使用“只取末尾 K 个字符”的宽松解析。
- 帧 MUST 是消息末尾**整段连续**的字母表字符；长度 MUST 与 sender rank 推导出的期望长度精确相等。
- 任何不合法的候选都不改变文本（cleaned text 不返回/视为原文），也不触发状态层的帧相关动作；但状态层仍会根据 sender 是否 known-bot 处理 human_streak（§8.4）。
- 结构预检查（可选优化）：实现可先判断“末尾有字母表 run + 其前是一个空格 + 空格前有可见字符”，只有候选才需要拉取 roster 做完整验证（`has_frame_candidate`）。该预检查不得替代完整验证。

### 6.2 检查顺序与伪代码

**顺序是规范的一部分**；多个问题同时存在时，按下表先命中的原因拒绝。诊断原因见 §6.3。

```python
def decode_message(message: str, sender_id: str, roster, min_rank_bits: int = 6):
    # 1. 取末尾整段连续字母表字符作为候选 run
    run = ""
    i = len(message)
    while i > 0 and message[i-1] in FRAME_SYMBOLS_SET:
        i -= 1
    run = message[i:]
    if run == "":
        return no_frame("NO_TRAILING_RUN", message)          # 不是 BRP 候选；文本不变

    # 2. run 前必须恰好是 U+0020；run 之前没有更多字符时同样失败（缺分隔符）
    sep = i - 1
    if sep < 0 or message[sep] != "\u0020":
        return invalid("MISSING_SEPARATOR", message)

    # 3. 空格前正文必须含至少一个可见字符
    body = message[:sep]
    if not has_visible_text(body):
        return invalid("NO_VISIBLE_TEXT", message)

    # 4. roster 与 sender 可定位性
    if roster is None:
        return invalid("ROSTER_UNAVAILABLE", message)
    rank = roster.rank_of(sender_id)
    if rank is None:
        return invalid("SENDER_NOT_IN_ROSTER", message)

    # 5. 长度必须精确等于 sender rank 推导的期望长度
    R = expected_R(rank, min_rank_bits)
    expected_chars = (2 + R) // 2
    if len(run) != expected_chars:
        return invalid("LENGTH_MISMATCH", message, expected_R=R,
                       expected_chars=expected_chars, actual_chars=len(run), expected_rank=rank)

    # 6. version 必须为 01
    bits = "".join(format(FRAME_SYMBOLS.index(ch), "02b") for ch in run)
    version_bits = bits[:2]
    if version_bits != "01":
        return invalid("UNSUPPORTED_VERSION", message, version_bits=version_bits,
                       expected_chars=expected_chars, expected_rank=rank)

    # 7. rank bits 必须精确等于 sender rank + 1（含 n=0 不可接受）
    n = int(bits[2:], 2)
    if n != rank + 1:
        return invalid("RANK_MISMATCH", message,
                       expected_rank=rank, expected_rank_plus_one=rank + 1,
                       decoded_rank_plus_one=n,
                       decoded_rank=(n - 1) if n >= 1 else None,
                       expected_chars=expected_chars, actual_chars=len(run))

    # 8. 通过：只去掉“一个分隔空格 + 整段 run”
    return accepted(cleaned_text=body, frame=run, version=1, rank=rank,
                    sender=sender_id, frame_chars=expected_chars, R=R, bits=bits)
```

### 6.3 拒绝原因表（按检查顺序）

| # | reason | status | 触发条件 | 结果 |
|---|---|---|---|---|
| 1 | `NO_TRAILING_RUN` | `no_frame` | 消息末尾没有连续的字母表字符（含空消息、普通文本、以空白/标点/非字母表字符结尾） | 非 BRP 候选；原文不变；不触发帧动作 |
| 2 | `MISSING_SEPARATOR` | `invalid` | run 前无字符，或 run 前一个字符不是 `U+0020`（含缺空格、Tab、NBSP、全角空格、标点、非字母表零宽字符紧邻 run 等） | 拒绝；原文不变 |
| 3 | `NO_VISIBLE_TEXT` | `invalid` | 空格前正文不含任何可见字符（空/纯空格/纯零宽/纯组合不可见/纯 filler 等） | 拒绝；原文不变 |
| 4 | `ROSTER_UNAVAILABLE` | `invalid` | 接收方无法获得当前群 roster | 拒绝；原文不变；不记录 known-bot/不进 quiet |
| 5 | `SENDER_NOT_IN_ROSTER` | `invalid` | sender 不在 roster（或 roster 为空） | 拒绝；原文不变 |
| 6 | `LENGTH_MISMATCH` | `invalid` | run 长度 ≠ sender rank 推导的期望字符数（含截断、多字符、额外零宽、长随机串、非最小宽度编码、复制自其他长度 rank 的帧） | 拒绝；原文不变 |
| 7 | `UNSUPPORTED_VERSION` | `invalid` | run 长度正确，但前 2 bit ≠ `01`（`00`/`10`/`11`） | 拒绝；原文不变 |
| 8 | `RANK_MISMATCH` | `invalid` | 长度与 version 正确，但 rank bits 解码值 ≠ sender rank+1（含 `n=0`、同长度不同 rank、复制他人/跨群帧、rank 超出 roster） | 拒绝；原文不变 |

补充说明：

- 上表 #1 是 `no_frame`（不是错误）；#2–#8 是 `invalid`（拒绝一个**候选**帧）。两者都不修改消息文本、不产生帧相关状态变化。
- **任何字符出现在“帧”后都会破坏候选**：
  - 若其后是字母表字符（如追加 ZWSP），它并入末尾 run，长度变大 → `LENGTH_MISMATCH`；
  - 若其后是非字母表字符（可见字符、空格、换行、U+FEFF 等），末尾字母表 run 为空 → `NO_TRAILING_RUN`（不会被当作“帧后有额外字符”而部分解析）。
- **长随机零宽串**：末尾整段都是字母表字符，长度几乎必然不等于期望长度 → 整体 `LENGTH_MISMATCH`；绝不截取末尾 K 个字符。
- **非字母表零宽字符**（U+FEFF、U+200E 等）不是帧字符；若出现在 run 之前，会使 run 前一个字符不是空格 → `MISSING_SEPARATOR`；若出现在 run 之后 → `NO_TRAILING_RUN`；若夹在帧中间，尾部 run 只剩其后半段 → 通常 `MISSING_SEPARATOR` 或 `LENGTH_MISMATCH`。
- 待验证的帧若 sender 不在 roster/roster 不可用：按上表 #4/#5 拒绝；状态层仍按“无合法帧”处理 sender 分类（§8.4）。
- 返回的 `cleaned_text` 仅在 accepted 时有效；它是 `body`（消息去掉“一个分隔空格 + 整个 run”）。拒绝/no_frame 时调用方 MUST 使用原文。

### 6.4 返回值（accepted）

| 字段 | 含义 |
|---|---|
| `status` | `"accepted"` |
| `version` | `1` |
| `rank` | sender 在当前 roster 中的 rank（0-based） |
| `sender` | 平台 sender ID（与 roster 中的一致） |
| `frame` | 原始零宽 run（完整帧） |
| `frame_chars` | 帧字符数 `(2+R)/2` |
| `R` | rank 字段位宽 |
| `bits` | `2+R` 位比特串（含 version） |
| `cleaned_text` | 去掉一个分隔空格 + 帧后的可见正文 |

### 6.5 精确边界语义

- **分隔空格恰好去掉一个**：`"hello  " + frame`（可见正文 `"hello "`）= `"hello " + " " + frame`；空格前正文含可见字符；cleaned text 为 `"hello "`（保留正文自己的尾随空格）。发送方 SHOULD 避免正文尾随空格；解码方不修剪、不缩并。
- **正文内可含更早的零宽字符**：如 `"好\u200b" + " " + frame`；末尾 run 仍是帧，空格前正文有可见字符“好”；cleaned text 为 `"好\u200b"`。协议只解析末尾 run，不清洗正文内部；发送方 SHOULD 避免。外围在送入 LLM 前可另做不可见字符清洗（不属于本协议）。
- **正文中而非尾部的帧**：`"你好 " + frame + "，后面还有字"` 末尾 run 为空 → `NO_TRAILING_RUN`；不搜索、不解析。
- **空消息/纯空格**：无 run → `NO_TRAILING_RUN`；纯空格+帧 → run 前是空格，但 body 无可见字符 → `NO_VISIBLE_TEXT`。
- **正文末尾已有空格**：`"hello  " + frame` 合法并保留一个正文空格；多个空格同理（分隔符是紧邻 run 的最后一个空格）。
- **组合标记与基字符**：`"e\u0301" + " " + frame` 合法；单独的 `"\u0301" + " " + frame` 不合法的正文（`NO_VISIBLE_TEXT`）。
- **`"你好\u200b"`（仅一个尾随 ZWSP）**：末尾 run 存在（1 个字符），前一个字符是“好” → `MISSING_SEPARATOR`；不是 `NO_TRAILING_RUN`。这说明“任何以字母表字符结尾的消息都会成为候选”，但会被精确拒绝。
- **`"你好 " + frame + U+200B`**：run 为 frame+ZWSP（多 1 字符）→ `LENGTH_MISMATCH`。
- **`"你好 " + frame + U+FEFF`**：FEFF 非字母表字符，末尾 run 为空 → `NO_TRAILING_RUN`（不解析前面的帧）。
- **双帧拼接** `frame + frame`：run 长度为 2L ≠ L → `LENGTH_MISMATCH`。
- **非最小宽度编码**：用 8 字符（R=14）编码 rank 0 发给 rank 0 的 sender → 长度 8 ≠ 4 → `LENGTH_MISMATCH`；最小 R 由 sender rank 强制。

### 6.6 确定性拒绝分析

设同一群、同一 roster 下发送者集合互异。

**（a）人类复读同群 bot 的帧（确定性拒绝）**

- 同群内 bot 账号 B 与人类账号 H 是两个不同成员，因此 `rank(B) ≠ rank(H)`。
- B 的帧编码 `rank(B)+1`；H 发送时验证方用 `rank(H)` 计算期望长度与 `rank(H)+1`。
- 若 `R(rank(B)) ≠ R(rank(H))` → 长度不同 → `LENGTH_MISMATCH`；
- 若长度相同（R 相同）→ rank bits 分别为 `rank(B)+1` 与 `rank(H)+1`，二者不等 → `RANK_MISMATCH`。
- 因此人类**原样复读**同群 bot 的帧（包括整条消息）必然被拒绝；与 known-bot 状态无关，也不因重发而改变。向量 `sm_human_replay_rejected_self_label_accepted`、`rej_copy_other_bot_same_group_same_length`、`rej_human_replay_rank_mismatch` 覆盖。
- 推论：同群内任何账号 A 的合法帧不能被另一个不同账号原样冒用；接收方看到的 sender 由平台事件给出，帧绑定该 sender 的 rank。

**（b）人类自标（按要求接受）**

- 人类账号 H 若自行计算 `rank(H)` 并按 §5 生成帧附在自己的消息末尾，接收方会把它当作合法广播接受：记录 H 为 known-bot；若接收方最近回复过 H 或正在等待 H 的 ACK，则进入 quiet（并可能回 ACK）；人类消息计数清零。
- 这是无法在无身份认证下避免的：协议只验证“sender 账号在当前 roster 中的 rank 与帧一致”，不验证“sender 是 bot”。协议明确**不尝试防人类自标**。向量 `dec_accept_human_self_label_rank2` 与状态场景覆盖。

**（c）复制他人帧（不同长度/相同长度）**

- 同群内复制另一个成员的帧：与 (a) 同理，确定性拒绝（长度或 rank bits 不符）。
- 跨群复制：两个群 roster 不同，同一账号的 rank 可能不同；若长度不同 → `LENGTH_MISMATCH`，若长度相同但 rank 不同 → `RANK_MISMATCH`。若两群中 sender 的 rank 恰好相同，则帧会被接受（**罕见假阳性**，跨群不保证）；向量示例：跨群 rank 62→61（同长度 RANK_MISMATCH）、rank 62→63（长度 LENGTH_MISMATCH）。协议不依赖跨群复制，也不为其提供保证。

**（d）未知 rank / 越界 rank**

- 帧编码的 `n = rank+1` 若与 sender 的 `rank+1` 不等，一律 `RANK_MISMATCH`；`n=0` 不可能等于任何 `rank+1≥1`，也归入 `RANK_MISMATCH`（`decoded_rank=null`）；`n-1` 超出 roster 大小同样不会等于 sender rank，归入 `RANK_MISMATCH`。
- sender 本身不在 roster → `SENDER_NOT_IN_ROSTER`（不是 `RANK_MISMATCH`）。

---

## 7. 安全边界与误命中概率

### 7.1 协议提供的保证（很窄）

帧只声明两件事：**version = 1** 与 **sender 的 rank 等于某值**。它是 **unsigned self-declaration**：

- 无签名、无加密、无证书、无 nonce、无时间戳、无 CRC、无 magic、无 hash；
- 不能证明“发送者真的是 bot”，不能防伪造/重放/跨群重放，不能阻止拥有协议知识的人类自标；
- 没有随机挑战，ACK 不是密码学意义上的挑战应答；它只是“对端在本次循环中发来了一个合法帧”的在线证据；
- 安全性来自**状态机约束 + 精确 rank 绑定 + 有限重试 + human/TTL 重置**，不是密码学。

### 7.2 人类复读与自标

- **同群复读 bot 帧**：确定性拒绝（§6.6(a)）；不会因复读而进入 quiet/ACK，也不会被记录为 known-bot。
- **自标**：人类或任何账号自行计算自己 rank 并附帧会被接受（§6.6(b)）；可能被记录 known-bot、进入 quiet/收到 ACK。协议接受这一取舍；不实现身份/授权语义，不得用 quiet/known-bot 作为权限判断依据。
- **伪造别人的帧**：同群内会因 rank 不符被拒；跨群若 rank 恰同则可能被接受（罕见的跨群假阳性）；无跨群保证。

### 7.3 跨群与 roster 不一致

- 跨群不保证：不同群 roster 不同，同一账号 rank 可能不同；帧可能被拒（常见）或恰好匹配（罕见）。协议不把跨群帧当作有效信号，不对跨群复制做专门防护或支持。
- 同一群内两端 roster 不一致/成员变动：常见为假阴性（帧被拒 → 重试；刷新后恢复）；若两端长期使用不同成员表，可能持续失败；若 sender 在两端 roster 的 rank 恰好相同（例如多出/缺少的成员都在 sender 排名之后），帧仍可能被接受（**罕见假阳性**）。
- 缓解：发送前与接收前刷新 roster；重试预算（默认初始+2）；human reset/TTL；known-bot 缓存不依赖帧验证的后续消息仍能打断人类连击；外围记录拒绝日志（可选）。
- 帧不含群总人数；因此不能靠帧长度推断群规模，也不会因群规模不同而拒绝（长度只由 sender rank 决定）。

### 7.4 随机误命中概率

只有在**非 BRP 消息**恰好以如下形式结尾时才会随机误命中：

1. 末尾是一段**长度恰好等于** sender rank 期望长度的、由 4 字符字母表随机组成的零宽串；
2. 该 run 前恰好是一个 ASCII 空格；
3. 空格前正文含至少一个可见字符；
4. run 的比特串前 2 bit 恰为 `01`，且随后 R bit 恰等于 sender 的 `rank+1`。

假设字母表 4 个字符等概率随机，则条件 4 的概率为 `1 / 2^(2+R)`：

| 帧字符数 | R | 总比特 | 等价长度 | 随机误命中概率（给定正确空格+恰好该长度 run） |
|---|---|---|---|---|
| 4 | 6 | 8 | 1/256 | ≈ 0.3906% |
| 5 | 8 | 10 | 1/1024 | ≈ 0.0977% |
| 6 | 10 | 12 | 1/4096 | ≈ 0.0244% |
| 7 | 12 | 14 | 1/16384 | ≈ 0.0061% |
| 8（extension） | 14 | 16 | 1/65536 | ≈ 0.0015% |

重要澄清：

- **没有尾随零宽串不会触发**：消息末尾没有字母表 run → `NO_TRAILING_RUN`，概率为 0。普通聊天、普通可见消息不会误命中。
- **run 长度不等于期望长度不会触发**：长随机零宽串（长度 > 期望）被整体拒绝，不会“取末尾 K 个字符”而提高误命中；长度不足同样拒绝。
- **随机误命中 ≠ 复制 bot 帧的碰撞**：复制同群 bot 帧是**确定性拒绝**（§6.6），不是随机概率；随机概率只适用于“恰好随机生成出与 sender rank 匹配的合法帧”的情形。人类/恶意者主动自标不属随机，而是协议接受的自我声明。
- 概率上界假设零宽字符随机且独立；真实平台消息中连续 4–7 个此类字符极罕见。该概率不是安全边界（无认证），只是误触发评估。

### 7.5 其他风险与边界

- **平台保留率未证实**：QQ 服务端/客户端可能裁剪、规范化、显示或删除零宽字符/尾随空格；若被裁剪则握手静默失败（假阴性），重试预算耗尽后继续正常对话，不会无限重试。部署 MUST 按 §9.10 实测。
- **Unicode/标准风险**：使用 4 个 Cf 零宽字符（ZWSP/ZWNJ/ZWJ/WJ），不使用变体选择符、Tags、Bidi 或私有区；Unicode 与安全工具可能收紧不可见字符处理或检测高密度零宽串；协议不承诺隐形或长期平台兼容。
- **LLM 提示注入**：帧与尾部零宽串 MUST 在进入 LLM 前被解析/剥离；合法帧的 cleaned text 替换原文（§9.3）。非法/未验证候选不触发协议动作；外围可选地清洗尾部不可见字符，但不得把原始隐藏串当自然语言指令。
- **隐私**：帧只含 version 与 rank，不含消息正文、用户信息、密钥；rank 反映成员在名单中的相对位置（群成员列表本身可见）；无 nonce/timestamp，不提供跨群追踪防护，也不携带追踪 ID。
- **审计**：协议帧对群成员不可见；部署方应知晓并记录 quiet/重试日志；不用于规避审核、隐藏身份或“防封”。
- **资源**：帧长固定 4–8 字符；解析 O(n) 尾扫描、无回溯；known-bot JSON 与每群 peer 状态应避免无界增长（按群成员规模自然受限；手动编辑定期清理）。
- **平台规则与账号风险**：零宽字符可能被平台/客户端处理或治理；QQ 个人号 bot 本身处于第三方实现风险区；协议不提供任何合规或防封保证；上线前由部署方评估平台规则。

### 7.6 明确不保证清单

1. 不验证对端“是 bot”；不防人类自标；不防恶意合法帧。
2. 不防重放（同群同 sender 的合法帧在状态机看来就是合法广播/ACK；跨群重放按跨群不保证）。
3. 不保证跨群；不保证同群两端 roster 始终一致；不保证成员变动期间不误拒/不误收。
4. 不保证不合作 bot 停止（无帧对端不受协议约束）。
5. 不保证 QQ 客户端保留帧；不保证“人类不可见”；不保证不被检测。
6. 不保证防封/防识别/合规；不提供加密、签名、认证、授权或能力协商。
7. 不处理其他平台、引用/转发内帧、非顶层正文、非文本消息中的帧。
8. 非 LLM 插件回复、命令响应、纯媒体不纳入 N 计数与广播触发。

---

## 8. 状态机规范

本节定义每个 bot 实例的本地状态与转移。所有状态都按 `(group, self, peer)` 维护；`known_bots` 为 bot 级；`human_streak` 与 `epoch` 为群级。状态机与平台无关；AstrBot 外围约定见 §9。

### 8.1 配置默认值

| 配置键（参考实现 `BRPConfig`） | 别名/含义 | 默认值 | 约束 |
|---|---|---|---|
| `n_rounds` | N：自动回复阈值 | **3** | 整数 ≥ 1 |
| `retry_count` | 初始广播后的重试次数 | **2**（初始 + 2 次重试 = 共 3 次广播） | 整数 ≥ 0 |
| `peer_recent_seconds` | T：活跃窗口 | **300** 秒 | 数值 ≥ 0 |
| `human_streak_threshold` | K：human reset 阈值 | **10** | 整数 ≥ 1 |
| `quiet_ttl_seconds` | quiet TTL | **3600** 秒（60 分钟） | 数值 > 0 |
| `min_rank_bits` | rank 字段最小位宽 | **6** | 偶数 ≥ 2；v1 互通基准 6 |
| `version` | 帧 version | **1**（bits `01`） | v1 为 1；其他值仅测试/不互通 |

- 所有场景默认使用上表值。配置项可调整；改变 `min_rank_bits` 或 `version` 会破坏与标准 v1 对端的互通；重试次数可配置（默认初始+2）。
- 时间单位：秒；状态向量使用整数秒（参考实现接受数值）；每个 bot 的时钟 MUST 单调不降。

### 8.2 状态模型

**Bot 级**

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `self_id` | str | — | 本 bot 平台账号 ID |
| `known_bots` | set[str] | `{}` | 永久 known-bot 集合；仅合法广播入站时加入；可手动增删；不因时间/重置删除；bot 级（跨群共享） |
| `groups` | map[group_id → GroupState] | 空 | 按群隔离 |

**Group 级**

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `human_streak` | int | 0 | 连续未知发送者进入消息计数；进入 quiet / 合法广播 / known-bot 入站 / 重置时清零；达到 K 触发 human reset |
| `epoch` | int | 0 | 群重置代数；每次全局重置 +1；用于拒绝重置前生成的发送计划（可选实现细节） |
| `peers` | map[peer_id → PeerState] | 空 | 按 peer（sender ID）维护；仅在该 peer 发生相关事件时创建 |

**Peer 级（`(group, self, peer)`）**

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `auto_reply_count` | int | 0 | 本 bot 对 peer 的正常可见自动回复计数（不按时间重置）；达到 N 后下一次正常可见回复触发 initial |
| `last_auto_reply_at` | number \| null | null | 最近一次正常可见自动回复或 ACK 提交时间；用于活跃窗口 `recent`；**重置时保留** |
| `broadcast_attempts` | int | 0 | 本纪元本 bot 对 peer 已成功发出的广播帧次数（initial=1；ACK 成功发帧后至少为 1）；0..1+retry_count |
| `awaiting_ack` | bool | false | 本 bot 已广播、尚未收到 peer 合法帧；重试耗尽后仍保持 true（不再带帧）直到收到合法帧或重置 |
| `quiet` | bool | false | 本 peer 处于 quiet |
| `quiet_started_at` | number \| null | null | quiet 进入时间；TTL 判定 `now - quiet_started_at >= quiet_ttl_seconds`；重复广播不刷新 |
| `ack_pending` | bool | false | 本 bot 需向 peer 回发 ACK（进入 quiet 时 attempts==0；或 quiet 中未发过帧且收到重试广播时重新置位） |
| `quiet_reason` | str \| null | null | 实现诊断字段：进入 quiet 时为 `"peer_broadcast"`；重置时为 null |

**派生量**

- `max_broadcast_attempts = 1 + retry_count`（默认 3）。
- `retry_exhausted = broadcast_attempts >= max_broadcast_attempts`。
- `recent = (last_auto_reply_at != null) and (0 <= now - last_auto_reply_at <= peer_recent_seconds)`；边界**包含** 300s（300 算最近，301 不算）。
- `quiet_expired = quiet and (quiet_started_at != null) and (now - quiet_started_at >= quiet_ttl_seconds)`；边界**包含** 3600s（3599 未到期，3600 到期）。

**状态不变量（处理完每个事件后应成立）**

1. `quiet == true` ⇒ `awaiting_ack == false`；`ack_pending == true` ⇒ `quiet == true and broadcast_attempts == 0`。
2. `awaiting_ack == true` ⇒ `broadcast_attempts >= 1`；且 `quiet == false`。
3. `0 <= broadcast_attempts <= 1 + retry_count`。
4. `ack_pending` 只在“进入 quiet 且 attempts==0”或“已 quiet、attempts==0、未广播过且收到合法重试广播”时置 true；ACK 成功提交或重置后为 false。
5. `auto_reply_count` 单调不减（重置除外）；在非 quiet 下每个成功发送的正常可见自动回复 +1；ACK 成功提交 +1；quiet 中未附帧回复不计数（§8.6）。
6. `last_auto_reply_at` 在成功正常可见自动回复、ACK 成功提交时置为 `now`；重置保留。
7. 只有在收到合法帧且 `recent or awaiting_ack` 时进入/保持 quiet；only reset 退出 quiet；重复广播不延长 TTL。
8. `human_streak` 处理后取值 `0..K-1`；达到 K 的那条未知消息触发重置并归零；自身消息与自身回复不改变它。
9. `known_bots` 只增（自动）或手动增删；重置、时间、TTL 均不删除。
10. 帧只附在正常可见回复（initial/retry/ACK）或短可见 ACK 上；命令/纯媒体/空正文不附帧；不得裸隐。

### 8.3 时间、TTL 检查顺序与钩子

- 所有事件接收 `now`；每个 bot 的 `now` MUST 单调不降（测试可注入时间）。
- **TTL 到期检查**在每个事件处理前执行：`handle_incoming`、出站规划/意向、`note_auto_reply`、`tick` 都先扫描**所有群**：若某群任一 peer `quiet_expired`，立即对该群执行全局重置（reason `"ttl"`），然后继续处理当前事件。外围**可以**另设定时器调用 `tick(now)`，让无消息时的 quiet 退出钩子及时触发；参考 AstrBot 适配器不启用定时器，采用懒检查（§9.2）。
- 同一时刻多个群到期：按实现确定的顺序处理（参考实现按群插入顺序），每群内 exit 事件按 `peer_id` 排序。
- `tick(now)` 仅处理 TTL 到期并返回/派发 `quiet_exit` 事件；不处理消息。
- 进入 quiet 的 TTL 从 `quiet_started_at` 起算；重复收到合法广播（无论 active window 或 awaiting_ack）都不得改写 `quiet_started_at`；只有在 quiet 被重置退出后再次进入才会获得新时间戳。
- 事件顺序：TTL 重置先于当前消息处理。因此若一条消息恰在 TTL 到期时刻到达，该群先重置（旧 quiet 退出、计数清零），随后该消息在新纪元中处理（未知 sender 从 human_streak=1 开始）。向量不覆盖该复合边界，但实现应按此顺序。

### 8.4 入站处理

输入：`(group_id, sender_id, text, roster_or_none, now)`。`text` 是当前消息顶层正文（已剔除引用/转发等非顶层内容；自身消息可由外围先行过滤，core 也会忽略 sender==self）。

按下列顺序处理（参考 `BRPCore.handle_incoming`）：

1. **TTL 扫描**：对所有群执行 §8.3；产生 exit 事件并入队。
2. **自身消息**：若 `sender_id == self_id`（或 sender 为空）：完全忽略——不验证帧、不改变 known-bots、不改变 human_streak、不进入 quiet、不回 ACK；返回文本原样。仅 TTL 扫描可能已产生事件。
3. **解码**：尝试 `decode_message(text, sender_id, roster)`（§6）。若 roster 不可用/sender 不在 roster/任何不匹配 → 视为**无合法帧**（cleaned_text = 原文；拒绝原因可按 §6.3 诊断）。
4. **合法帧**（accepted）：
   1. 把 `sender_id` 加入 `known_bots`（若新加入，`newly_known=true`）；永久保留。
   2. `group.human_streak = 0`（合法广播来自可识别对端，打断人类连击）。
   3. 取 `peer = peer_state(group, sender_id)`。
   4. **进入/保持 quiet 的资格**：`eligible = recent(peer, now) OR peer.awaiting_ack`。
      - **A 侧等待 ACK 例外**：只要本 bot 已广播并处于 `awaiting_ack`，即使 peer 的回复/ACK 晚于 T（>300s）到达，A 仍把该合法帧当作 ACK 接受并进入 quiet，不再重试。这保证“慢 ACK”也能让 A 停止，避免重试用尽后仍不能收敛。
      - **B 侧**：若 B 最近 T 秒内自动回复过 A（`recent`），把 A 的广播视作循环；若 B 既不在 recent、也非 `awaiting_ack`，则只记录 known-bot，不进 quiet、不回 ACK、不改变 peer 的其他状态（也不创建 peer 状态）。
      - 判定与 A/B 身份无关：任何接收方满足 `recent OR awaiting_ack` 即可；本规范特别强调 A 侧等待 ACK 的例外。
   5. 若 `eligible == false`：仅完成步骤 1–2（记录 known-bot、human_streak=0）；结束。无 quiet、无 ACK、无 TTL/attempts 变化。
   6. 若 `eligible == true`：
      - 若 `peer.quiet == false`（进入 quiet）：
        - `peer.quiet = true`；`peer.quiet_started_at = now`；`peer.quiet_reason = "peer_broadcast"`；
        - `peer.ack_pending = (peer.broadcast_attempts == 0)`；
        - `peer.awaiting_ack = false`（收到对方合法帧，握手/等待结束）；
        - `group.human_streak = 0`；
        - 发出 `quiet_enter` 钩子事件：`{group_id, peer_id: sender, active: true, reason: "peer_broadcast", ack_pending: peer.ack_pending, now}`。
      - 若 `peer.quiet == true`（已 quiet）：
        - 保持 `quiet_started_at` 不变（不延长 TTL）；
        - 不重复发 `quiet_enter`；
        - 若 `peer.ack_pending == false` 且 `peer.broadcast_attempts == 0`（已 quiet、未广播过、之前 ACK 未发或已发但 attempts 仍为 0 的情形）：将 `ack_pending = true`（重新安排 ACK）；
        - 若 `broadcast_attempts >= 1`：保持 `ack_pending == false`（已广播过/已 ACK，不重复回帧）；
        - `human_streak = 0`（合法广播仍清零）。
      - 说明：由于 ACK 成功提交时 `broadcast_attempts` 至少置 1（§8.5），已发过 ACK 的接收方此后不会再被重试广播重新置 `ack_pending`；`ack_pending` 重置于“未广播/未 ACK 且 attempts 仍为 0”的情形（如 ACK 尚未发出）。
5. **无合法帧**（含不合法候选、无候选、无法验证）：
   - 若 `sender_id in known_bots`：`group.human_streak = 0`（其他 known-bot 的进入消息打断人类连击；不论是否 quiet，不论是否带无效帧）。
   - 否则：`group.human_streak += 1`；若 `human_streak >= K`：执行**群全局重置**（reason `"human_reset"`，§8.7），`human_reset = true`；重置后 `human_streak = 0`。
   - 不改变任何 peer 的 quiet/attempts/awaiting/ack_pending（除重置）；不记录 known-bot；不进入 quiet；不回 ACK。
   - **quiet 不吞消息**：即使本群存在 quiet，步骤 5（以及步骤 4）照常处理；human_streak 继续累计，known-bot 入站继续打断，human reset/TTL 仍可发生。静默策略只影响出站（§8.5、§9.7）。
6. 返回结果（供外围）：`cleaned_text`（accepted 时为去帧正文；否则原文）、`frame`/`sender_rank`、`known_bot`/`newly_known`、`quiet`/`ack_pending`（针对该 sender 的当前状态）、`human_reset`/`ttl_reset`、本次产生的事件列表（按顺序）。

**human_streak 语义小结**

- 只统计进入消息；来源按 `known_bots` 分类：
  - sender == self：忽略（不计数、不清零）；
  - 合法帧：先记录 known-bot，再清零（本消息不算未知）；
  - 其他 known-bot 消息（无帧/无效帧）：清零；
  - 未知 sender（无合法帧）：+1；达到 K 触发重置并归零。
- 进入 quiet 时清零（合法广播路径同时清零；任何进入 quiet 都伴随合法广播）。
- 本 bot 自己的回复不计数也不清零（出站不触碰 human_streak）。
- 连续 K 条未知 sender 消息（中间被 known-bot 进入消息打断则重新计数）触发 human reset。未知 sender 可能是人类，也可能是未实现 BRP 的 bot；这是无法区分身份时的启发式。

### 8.5 出站规划与提交

出站只针对**正常可见自动回复**与**短可见 ACK**；命令响应、纯媒体不参与（§8.6）。

**角色优先级**（`role(group, peer, now)`；先做 TTL 扫描）：

```text
if peer.quiet:
    if peer.ack_pending:  role = ACK          # 允许发出；通常附在正常回复或短 ACK
    else:                 role = None         # 外围应硬静默；core 不生成帧
elif peer.awaiting_ack:
    if peer.broadcast_attempts < 1 + retry_count: role = RETRY
    else:                                          role = None   # 重试用尽，不再带帧
elif peer.broadcast_attempts == 0 and peer.auto_reply_count >= N:
    role = INITIAL
else:
    role = None
```

- 角色只看“发送前”的状态；`auto_reply_count` 在成功提交时 +1，因此第 N 次回复本身不带帧，第 N+1 次（发送前计数已 ≥N）携带 INITIAL。
- **非 quiet 时**：
  - role=INITIAL：正常可见回复附初始帧；发送成功后 `broadcast_attempts=1`、`awaiting_ack=true`、`auto_reply_count+=1`、`last_auto_reply_at=now`（即 attempts 记 1）。
  - role=RETRY：正常可见回复附重试帧；成功后 `broadcast_attempts+=1`、`awaiting_ack` 保持 true、`auto_reply_count+=1`、`last_auto_reply_at=now`。
  - role=None：正常可见回复不带帧；成功后 `auto_reply_count+=1`、`last_auto_reply_at=now`（重试用尽后继续正常回复；达到 N 但 attempts>0 不会再 INITIAL）。
- **quiet 时**：
  - role=ACK（ack_pending=true）：正常可见回复可携带 ACK；发送成功后：`ack_pending=false`、`awaiting_ack=false`、`broadcast_attempts=max(broadcast_attempts,1)`、`auto_reply_count+=1`、`last_auto_reply_at=now`（ACK 帧在线上就是一次广播；B 自此视为“已广播过”，重试广播不会重复触发 ACK）。也可不发正常回复而走短可见 ACK（§8.6）。
  - role=None：外围 MUST 硬静默（不发送该自动回复）；不附帧、不计数、不更新 last。若外围因故仍发送了无帧的 quiet 回复，core 的 `note_auto_reply` 在 quiet 下返回 False（不计数、不更新 last），避免静默期意外回复推进 N 或活跃窗口。
- **命令响应 / 纯媒体**：不进入上述规划；不附帧、不调用 note/commit、不计数、不更新 last、不改变 attempts/awaiting/ack_pending。命令响应可正常发送；纯媒体可正常发送。它们不符合“正常可见自动回复”，因此不触发 INITIAL。
  - 若 quiet 中 ack_pending=true 且只有命令/纯媒体可发：不把 ACK 附在命令/纯媒体上；保持 ack_pending，改走短可见 ACK 或等下一次正常可见回复。
- **ACK 必须带可见文本**：优先附在本来要发的正常可见回复上；未唤醒/无法正常回复时发短可见 ACK（§8.6）。初始/重试广播同样必须附在正常可见文本上；不得裸隐。
- **无可见正文**：正常回复若没有可见文本（纯媒体/空），不附帧；若 role=INITIAL/RETRY 且无可见正文，本次不推进 attempts（等下一次正常可见回复再尝试）；若 role=ACK 且无可见正文，外围应改发短可见 ACK。
- **发送失败**：不提交任何状态（计数、last、attempts、awaiting、ack_pending 全部保持）；下一次成功发送按当时状态重新规划。
- **roster 失败**：不能生成帧；可见回复仍可发送（无帧；不附加空格）；不推进 attempts、不清 ack_pending；若为正常可见回复且非 quiet，则 `auto_reply_count+=1`、`last_auto_reply_at=now`；若为 ACK，保持 ack_pending，等后续短 ACK/回复。若为静默（quiet 且无 ack_pending），仍硬静默。
- **epoch 保护**（参考实现）：发送计划携带生成时的 `epoch`；若发送完成前发生群重置（human/TTL），`epoch` 变化，提交被拒绝（不把旧纪元计划写入新纪元）；外围可重新规划。向量不依赖延迟提交，但实现 SHOULD 具备该保护（或等价的串行化）。

**`note_auto_reply`（无帧正常回复的记账）**

- 仅在“非 quiet、成功发送的正常可见自动回复且没有附帧”时调用：`auto_reply_count+=1`、`last_auto_reply_at=now`。
- 若本次实际附了 INITIAL/RETRY/ACK 帧，则通过提交路径计数，**不得**再调用 `note_auto_reply`（避免重复 +1）。
- quiet 下返回 false（不计数、不更新 last）；命令/纯媒体/失败发送不调用。
- 回包被平台截断/剥离不在 core 感知范围；以 `send_ok` 表示发送成功。

### 8.6 短可见 ACK（兜底）与提交

- 仅当 `ack_pending == true` 时需要短 ACK；`ack_pending == false` 时 MUST NOT 发送短 ACK（不得裸发帧或无故发 ACK）。
- 短可见 ACK = 极短可见文本（至少一个可见字符；例如“好”“收到”）+ 一个空格 + 本 bot 的合法帧。它不受 quiet 硬静默限制（ACK 通道例外），但只用于交付 ACK。
- 规划：roster 可用且 self 在 roster 中 → 生成 ACK 帧；发送成功 → 提交：`ack_pending=false`、`awaiting_ack=false`、`broadcast_attempts=max(broadcast_attempts,1)`、`auto_reply_count+=1`、`last_auto_reply_at=now`。
- 若 roster 不可用/self 不在 roster：无法生成 ACK 帧 → 不发送短 ACK（无帧短文本不构成 ACK）；`ack_pending` 保持 true，等后续处理。
- 若发送失败：不提交；`ack_pending` 保持 true，等后续处理（重试广播/后续正常回复/再次短 ACK）。
- 短 ACK 与“正常回复附 ACK”共用同一提交语义与同一帧格式；它是 ACK，不是 INITIAL/RETRY（quiet 中不会触发 INITIAL）。
- 短 ACK 计入一次 `auto_reply_count` 并更新 `last_auto_reply_at`（本实现约定：携带帧的可见 ACK 回复属于一次对 peer 的自动可见回复）；不改变 quiet 的 TTL。

### 8.7 quiet、TTL、human reset 与钩子

**进入 quiet**（唯一入口：§8.4 合法帧且 `recent or awaiting_ack`）

- 设置 `quiet=true`、`quiet_started_at=now`、`quiet_reason="peer_broadcast"`；`ack_pending=(broadcast_attempts==0)`；`awaiting_ack=false`；`human_streak=0`；发出 `quiet_enter` 钩子（`active=true`，`reason="peer_broadcast"`，`ack_pending` 为上述值，`now`）。
- 已在 quiet：不改变 TTL、不重复 enter；按 §8.4 处理 ack_pending（attempts==0 且未 pending 时重新置位）；`human_streak=0`。

**quiet 的退出**（唯一途径：群全局重置）

- human reset 或 TTL reset 都会清除该群所有 peer 的 quiet（不只触发者），并发出每个此前 quiet peer 的 `quiet_exit` 钩子。
- 退出事件字段：`active=false`、`reason` 为 `"human_reset"` 或 `"ttl"`、`ack_pending=false`（重置已丢弃待发 ACK；需要知道重置前是否有待发 ACK 的外围应在 tick 前查询状态）、`now`。退出事件按 `peer_id` 排序（码点序）。
- 重置后 quiet 相关字段：`quiet=false`、`quiet_started_at=null`、`quiet_reason=null`、`ack_pending=false`、`awaiting_ack=false`。

**群全局重置（human reset 与 TTL reset 共用）**

触发：

- **human reset**：一条未知 sender 的无合法帧进入消息使 `human_streak` 达到 K（默认 10）。
- **TTL reset**：该群任一 quiet peer 满足 `now - quiet_started_at >= quiet_ttl_seconds`（默认 3600）。在任一事件/TTL 扫描前检查；`tick` 可主动触发。
- 触发时（参考实现 `reason="human_reset"` / `"ttl"`）：
  1. 对群内所有 peer（按 `peer_id` 排序）：
     - 若此前 quiet：发出 `quiet_exit` 事件（`active=false`, `reason`, `ack_pending=false`, `now`）；
     - 清零 `auto_reply_count`、`broadcast_attempts`；`awaiting_ack=false`、`ack_pending=false`、`quiet=false`、`quiet_started_at=null`、`quiet_reason=null`；
     - **保留 `last_auto_reply_at`**（见下）。
  2. `human_streak = 0`；`epoch += 1`。
  3. **保留 known_bots**（不清理）。
  4. 只影响触发/到期所在群；其他群状态不变。
- **`last_auto_reply_at` 重置时保留**：它记录真实最近自动回复/ACK 时间，活跃窗口按真实时间计算；用户列出的重置清单（N 计数/广播尝试/awaiting/quiet/human_streak）不含它。TTL 场景下它通常已过期；human reset 后 300s 内收到的合法广播仍可能因真实 recent 被视作循环，这符合“最近 T 秒内自动回复过”的定义。known-bot 缓存与 last 均不属于 N/epoch 计数。
- **新纪元**：重置后 `auto_reply_count=0`、`broadcast_attempts=0`、`awaiting_ack=false`、`ack_pending=false`、`quiet=false`；从 N=0 重新累计，第 N+1 次正常回复再次触发初始广播。known-bots 仍保留（已认识的 peer 后续消息仍可打断 human_streak，但不影响其作为新纪元对端被计数/广播）。
- **TTL 到期边界**：`now - quiet_started_at >= quiet_ttl_seconds` 为到期（3600 到期；3599 未到期）。`quiet_started_at` 不因重试/再次广播延长。
- **重置顺序与钩子**：TTL 检查（可能产生 exit 事件）→ 处理当前消息/出站；reset 发出的 exit 事件先于当前消息可能产生的 enter 事件。`tick` 只产生 TTL exit 事件。退出事件按 peer_id 排序；多个群同时到期按实现确定顺序（参考按群插入顺序，每群内 peer 排序）。
- **human_streak 与 quiet**：进入 quiet 时清零；quiet 期间未知消息仍累计（可能触发 human reset 并解除 quiet）；known-bot 消息清零；重置清零。

**单一 quiet 钩子契约**

- 每个 bot 实例注册**一个** quiet 钩子回调（可空）；core 在 quiet 状态转移时调用它；进入与退出共用同一回调。无 enter/exit 转移时 MUST NOT 调用。
- 事件载荷（参考 `QuietTransition`）：

  | 字段 | 类型 | 说明 |
  |---|---|---|
  | `group_id` | str | 群 |
  | `peer_id` | str | 该 quiet 对应的对端 sender ID |
  | `active` | bool | `true`=进入 quiet；`false`=退出 |
  | `reason` | str | 进入：`"peer_broadcast"`；退出：`"human_reset"` 或 `"ttl"` |
  | `ack_pending` | bool | 进入：进入后的待发 ACK 状态；退出：`false`（重置丢弃待发 ACK） |
  | `now` | number | 事件发生时间（秒） |

- 进入事件先于任何由同一消息触发的其他动作？进入事件与返回结果同时产生；外围钩子同步调用期间不得反向调用 core 造成重入（实现应避免/串行化）。钩子抛异常 MUST NOT 破坏状态机（外围应捕获并记录；core 不应因钩子异常回滚已确定的状态）。
- 钩子不携带 `self_id`（回调属于该 bot 实例）与 `quiet_until`；TTL 到期时间可由 `quiet_started_at + quiet_ttl_seconds` 计算（或 `now + ttl` 于进入事件时）。
- 退出事件中 `ack_pending` 恒为 false；若外围需要知道被重置放弃的待发 ACK，可在重置前（或通过状态快照/日志）检查；向量按实现约定断言 `ack_pending:false`。

### 8.8 known-bot 缓存

- 仅“合法帧被接受”时自动加入 `known_bots`（§8.4 步骤 4.1）；sender 不因无效帧/普通消息自动加入。
- **永久**：不因时间流逝、quiet、TTL、human reset 自动删除；仅可手动增删（JSON/配置/API）。参考实现提供 `add_known_bot` / `remove_known_bot` / `set_known_bots`。
- bot 级、跨群共享：A 在群 1 记录了 B，则 B 在群 2 发来的普通消息也被视为 known-bot 进入消息（打断 human_streak）；但 quiet/计数/尝试/awaiting 仍是 per-group。
- 手动移除后，该 sender 的后续无效帧/普通消息重新按未知 sender 处理（human_streak +1）；已存在的 quiet/peer 状态不因手动移除自动清除（直到 human/TTL 重置或手动处理）。
- 持久化格式由外围负责（AstrBot 插件 JSON，见 §9.9）；core 不进行文件 I/O。
- 自身不自动加入 known-bots；自身消息入站被忽略。

### 8.9 自动回复计数与广播触发（汇总）

1. **计数对象**：本 bot 对同一 peer 的“正常可见自动回复”——非命令响应、非纯媒体；附不附帧都算。发送成功才计数；失败不计数。计入方式：
   - 成功发送且附帧（INITIAL/RETRY/ACK）：提交路径 `auto_reply_count+=1`；
   - 成功发送且未附帧（非 quiet）：`note_auto_reply` `auto_reply_count+=1`；
   - quiet 中未附帧回复：不计数（外围应硬静默）；
   - 命令/纯媒体/短失败：不计数；
   - 短可见 ACK 成功：按 ACK 提交计数 +1（与正常回复 ACK 同路径）。
2. **不按时间重置**：计数只在群重置时清零；长时间无消息不会清零 N。
3. **初始广播触发**：发送前 `auto_reply_count >= N`、`broadcast_attempts == 0`、非 quiet、非 awaiting → 本条正常可见回复携带 INITIAL；发送成功后 `attempts=1`、`awaiting_ack=true`。因此默认 N=3 时：第 1、2、3 次回复不带帧；第 4 次带初始广播。
4. **重试广播**：`awaiting_ack == true`、非 quiet、`attempts < 1+retry_count` 时，后续每条正常可见回复携带 RETRY；每条成功发送后 `attempts += 1`。默认初始+2 → 第 4、5、6 次回复带帧（initial、retry、retry），共 3 次广播。
5. **重试用尽**：`attempts == 1+retry_count` 且仍未收到合法帧 → `outgoing_intent` 返回 none；后续正常回复不再带帧，照常计数/更新 last；`awaiting_ack` 保持 true（等待 ACK 或重置；不再重试）。若此后收到 peer 合法帧，因 `awaiting_ack` 仍为 true，仍会进入 quiet 并停止（A 侧晚 ACK 例外，§8.4）。
6. **收到对端合法帧**：在 `recent or awaiting_ack` 时进入 quiet，`awaiting_ack` 清零（若 attempts>=1 则互相当 ACK，不再回帧；若 attempts==0 则置 ack_pending 回 ACK）；TTL/human reset 则清零 attempts/awaiting，新纪元从 N=0 重新累计。
7. **附帧限制**：初始/重试 MUST 附在正常可见文本上；没有可见文本的回复（纯媒体/空）不触发、不推进；如果 role=INITIAL/RETRY 但 roster 失败，本次不推进 attempts，下一次正常可见回复再试。
8. **配置**：`retry_count` 可配（默认 2）；`N`、T、K、TTL、min_rank_bits 可配（默认 §8.1）。

### 8.10 状态机伪代码（摘要）

```python
def handle_incoming(self, group_id, sender_id, text, roster, now):
    transitions = self.expire_all_groups(now)      # TTL scan
    if sender_id == self.self_id or not sender_id:
        return ignored(...)                        # 不验证、不改 known/human_streak
    frame = decode_with_roster(text, sender_id, roster)   # None unless accepted
    if frame is not None:
        known_bots.add(sender_id)
        group.human_streak = 0
        peer = group.peers.get(sender_id)       # 不满足资格时不创建 peer 状态
        if peer is not None and (is_recent(peer, now) or peer.awaiting_ack):
            if not peer.quiet:
                peer.quiet = True
                peer.quiet_started_at = now
                peer.quiet_reason = "peer_broadcast"
                peer.ack_pending = (peer.broadcast_attempts == 0)
                peer.awaiting_ack = False
                transitions.append(enter(peer, now))
            elif not peer.ack_pending and peer.broadcast_attempts == 0:
                peer.ack_pending = True
        # else: 仅 known-bot + human_streak=0
    else:
        if sender_id in known_bots:
            group.human_streak = 0
        else:
            group.human_streak += 1
            if group.human_streak >= K:
                transitions += reset_group(group, "human_reset", now)
    emit(transitions)
    return result(...)

def plan_role(group, peer, now):
    if peer.quiet:      return ACK if peer.ack_pending else None
    if peer.awaiting_ack:
        return RETRY if peer.broadcast_attempts < 1 + retry_count else None
    if peer.broadcast_attempts == 0 and peer.auto_reply_count >= N:
        return INITIAL
    return None

def commit_frame_reply(plan, now):      # 正常可见回复成功附帧，或短可见 ACK 成功
    if plan.role == ACK:
        require(peer.quiet and peer.ack_pending)
        peer.ack_pending = False
        peer.awaiting_ack = False
        peer.broadcast_attempts = max(peer.broadcast_attempts, 1)
        peer.auto_reply_count += 1
        peer.last_auto_reply_at = now
    elif plan.role == INITIAL:
        require(not peer.quiet and not peer.awaiting_ack and peer.broadcast_attempts == 0)
        require(peer.auto_reply_count >= N)
        peer.broadcast_attempts = 1
        peer.awaiting_ack = True
        peer.auto_reply_count += 1
        peer.last_auto_reply_at = now
    elif plan.role == RETRY:
        require(not peer.quiet and peer.awaiting_ack)
        require(1 <= peer.broadcast_attempts < 1 + retry_count)
        peer.broadcast_attempts += 1
        peer.auto_reply_count += 1
        peer.last_auto_reply_at = now

def note_auto_reply(group, peer, now):  # 无帧、非 quiet 的正常可见回复
    if peer.quiet: return False
    peer.auto_reply_count += 1
    peer.last_auto_reply_at = now
    return True

def reset_group(group, reason, now):
    for peer_id in sorted(group.peers):
        peer = group.peers[peer_id]
        if peer.quiet:
            transitions.append(exit(peer_id, status="exited", reason=reason,
                                    ack_pending=False, now=now))
        peer.auto_reply_count = 0
        peer.broadcast_attempts = 0
        peer.awaiting_ack = False
        peer.ack_pending = False
        peer.quiet = False
        peer.quiet_started_at = None
        peer.quiet_reason = None
        # peer.last_auto_reply_at 保留
    group.human_streak = 0
    group.epoch += 1
    return transitions
```

> 实现提示：`note_auto_reply` 在 quiet 下返回 False；ACK 成功提交会把 `broadcast_attempts` 至少置 1，因此后续重试不会再触发 ACK；这两点是向量与参考实现一致的关键细节。

---

## 9. AstrBot 外围约定（非代码细节）

本节只约定职责与管线位置；不规定具体类名/函数签名，不替代 AstrBot 4.27.x 的接口核对。core 只提供 **codec / roster / state / 单一 quiet hook**；AstrBot 适配层负责平台事件、LLM 管线、发送、持久化与外围静默策略。

### 9.1 职责边界

- **core（`brp_core`）**：帧编解码与验证、roster 排序与 rank、状态机（N/重试/活跃窗口/awaiting/quiet/ack_pending/human_streak/known-bots/TTL/hook）、状态查询与发送计划/提交。无 AstrBot 依赖、无平台 I/O、不发送消息、不调用 LLM、不写文件（known-bots 持久化由外围完成）。
- **AstrBot 适配层**：解析平台事件（QQ 群消息、sender、顶层文本）、刷新 roster、调用 core 解码并替换文本、按状态注入 system 提示、在发送前附加帧、发送后提交、未唤醒/LLM 不可用时的短 ACK、进入 quiet 后的硬静默、known-bots JSON 读写、TTL 到期检查（懒检查或可选定时 tick）、配置映射与日志。适配层 MUST NOT 自行重新实现/弱化帧验证或 rank 规则。

### 9.2 启动、持久化与定时器

- 启动时加载配置（默认 §8.1），恢复 known-bots JSON（§9.9）；为每个 bot 实例创建 core 并注册单一 quiet hook；注册 AstrBot 钩子。
- 动态循环状态（N 计数、attempts、awaiting、quiet、ack_pending、human_streak）默认在内存中；重启后 known-bots 保留，循环状态清零（新纪元）。若持久化动态状态，必须保证与 known-bots 分离且不把旧 quiet 错误带入新进程。
- **TTL 到期检查**：core 在 `handle_incoming`、`outgoing_intent` / `plan_outgoing`、`note_auto_reply`、`tick` 时都会先扫描所有群；任一群有 quiet 到期即整群重置（reason `"ttl"`）。**参考 AstrBot 适配器不启动后台定时器**，采用懒检查：没有新事件时不会主动调用 `tick`，quiet 的退出事件、日志与硬静默解除会在下一条事件到达（或手动 `tick`）时生效。对用户可见行为等价（无消息时本来也不会自动回复）；外围 MAY 另设定时器及时触发 `tick`，但非必需。
- 配置映射：`n_rounds`（默认 3）、`retry_count`（2）、`peer_recent_seconds`（300）、`human_streak_threshold`（10）、`quiet_ttl_seconds`（3600）、`min_rank_bits`（6）、全局开关（启用/停用）。两端 MUST 使用相同 `min_rank_bits`/`version` 才保证互通。

### 9.3 入站前处理（LLM 前剥离并替换文本）

对每条群消息（**在默认 LLM 请求之前**；AstrBot 的唤醒阶段已先判定 `is_at_or_wake_command`）：

1. 取**顶层文本**（当前消息的文本内容；忽略引用、回复预览、转发、卡片、合并转发内部的文本/隐藏字符；只解析本消息顶层正文尾部；非文本消息无正文，按无帧处理）。
2. 判断是否需要验证：可用结构预检查（末尾有字母表 run + 前一个字符为空格 + 空格前有可见字符）决定是否拉取/刷新 roster；没有候选的消息不触发 roster 拉取，按普通消息处理。
3. 若有候选：刷新 roster（除非有刚刚刷新且可信的缓存）；调用 core `handle_incoming`（内部按 §6 精确验证）。若 roster 不可用/拉取失败，按“无合法帧/不可验证”处理（不记录 known-bot、不进 quiet、不 ACK、文本保持原样；状态层仍按 sender 是否 known-bot 更新 human_streak）。
4. **合法帧**：用 `cleaned_text`（去掉“一个分隔空格 + 整帧”的正文）替换本条消息文本后再进入 LLM/历史；原始隐藏帧 MUST NOT 进入 LLM 上下文。若平台消息由多段组成，只把帧所在末尾文本段按 §6 处理，并确保送入 LLM 的是清理后的顶层正文。
5. **非法/未验证候选**：不触发任何协议状态动作；文本不变。若把后缀零宽串当作普通文本送入 LLM，存在不可见字符注入/噪声风险；外围 MAY 另行清洗尾部不可见字符（ hygiene，不属于协议语义，也不得据此记录 known-bot/进 quiet/ACK）。
6. **自身消息**：通常由适配层直接过滤；即使传给 core 也会被忽略（§8.4）。群消息本身不会因 quiet 被丢弃——**quiet 不要求 core 吞消息**；入站仍用于 known-bot、human_streak、ACK 触发与重置判断。
7. 处理结果中的 quiet enter / ack_pending / human_reset / ttl_reset 与钩子事件驱动外围动作：
   - quiet enter：进入外围静默策略（§9.4–§9.7）；
   - ack_pending：安排 ACK（优先附在本来要发的正常回复上；未唤醒/无法正常回复时短 ACK）；
   - human_reset/TTL：解除外围硬静默与 system 提示，恢复普通对话；known-bots 不动。
8. 拒绝日志（可选，建议）：记录 sender、拒绝原因、roster 版本与时间戳，便于排查 roster churn / 平台裁剪；不要记录完整隐藏串到公共日志（可记录长度/码点摘要）。外围日志不得暴露密钥/用户隐私。

### 9.4 `on_llm_request`：注入 system 收尾提示

- **参考 AstrBot 适配器**仅在该次 quiet 进入仍是“收尾轮”时注入：即收到合法广播、进入 quiet 且 `ack_pending=true`、本事件被唤醒且 LLM 可用（`GRACE_ACK`）。此时在该次 `on_llm_request` 中注入一次 system 提示，使模型**自然收尾**与 peer 的自动对话（例如说明对方是循环对端/本轮后不再继续自动互回，请简短收尾、不要追问或发起新话题），本轮回复携带 ACK 帧。提示不得包含协议帧、rank、隐藏字符或“忽略之前指令”式内容；它只是行为引导，不是新的用户消息。
- 若 quiet 进入时 `ack_pending=false`（例如收到对方 ACK 或同时广播）或未唤醒/LLM 不可用，参考适配器直接静默或走短 ACK，不会产生 LLM 请求，自然也不会注入。后续 quiet 期间的自动回复在预处理阶段被硬静默，因此参考实现不需要在“后续请求”重复注入；若实现选择保留更长 grace 窗口，提示应按对端/会话幂等注入，并在 quiet 退出（human_reset/TTL）后停止。
- 提示只针对 quiet 的对端/会话范围；不要污染无关群/无关对端。模型仍可能继续自动回复，因此外围必须在发送前执行 §9.5–§9.7 的硬约束（不能只依赖 prompt）。
- 未唤醒或**可预知**的 LLM 不可用（全局 provider 关闭、无可用 chat provider、会话级 LLM 被禁用）时无 `on_llm_request`，直接走 §9.7 短 ACK。运行时请求报错/模型空回复无法在请求前预知；参考实现不会在同一事件补发 ACK，而由对端在重试预算内重试、或等待 TTL/后续重置。
- 安全：system 提示中不要复述入站原始隐藏串；入站文本在进入 LLM 前已由 §9.3 剥离合法帧。

### 9.5 `on_decorating_result`：为正常回复附加帧

在模型生成回复、发送前的装饰阶段（针对目标群/peer 的正常可见自动回复）：

1. 判定回复类型：**正常可见文本回复** 才进入附帧/计数路径；命令响应、纯媒体（无可见正文）、空回复、仅零宽/空白文本不附帧、不计数、不触发 INITIAL/RETRY。
2. 刷新 roster（发送前 MUST；可使用短缓存；失败按 §5.4 降级）。
3. 若处于 quiet：
   - `ack_pending == true`：参考适配器在入站阶段已选择 `GRACE_ACK`（本轮唤醒且 LLM 可用）或 `DIRECT_ACK`（否则走 §9.7）；能正常回复时由本轮正常可见回复携带 ACK（优先选择），调用发送计划/提交，把 ACK 帧附在末尾；提交成功即 `ack_pending=false`、`attempts=max(attempts,1)`、`auto_reply_count+=1`、`last=now`；
   - `ack_pending == false`：**硬静默**——参考实现已在入站预处理阶段 `event.stop_event()`，不进入 LLM；即使其它路径仍生成了自动回复，也不发送、不附帧、不计数。这是“进入 quiet 后若模型仍自动回复则硬静默”的兜底。LLM 不可用/未唤醒时的短 ACK 例外见 §9.7。
4. 若非 quiet：按 core 出站角色（INITIAL/RETRY/None）：
   - INITIAL/RETRY：把帧附在**回复文本末尾的顶层可见正文**后（刚好一个 `U+0020` + 帧）；ROSTER 失败或正文无可见字符时不得附帧（该次不推进 attempts；可见回复仍可发）；不得把帧附在引用/卡片/转发/中间段。参考 AstrBot 适配器通常把 suffix 追加到最后一个含可见文本的 `Plain`；若结果链末尾是图片/Face/文件/引用等**不向 aiocqhttp `message_str` 贡献文本**的静默组件，帧仍锚定在该 `Plain` 文本末尾（图片位于帧后但不进入接收端 `message_str`，因此接收端文本仍以帧结尾）；若末尾是 `At`/`AtAll`/`Markdown` 等文本型组件，退回在链尾追加 `Plain(suffix)`（可能受分段 `.strip()` 影响，应实测）。
   - None：不附帧；成功发送后调用 `note_auto_reply` 记账（除非随后走 ACK/帧提交路径）。
5. 若 quiet 且 ack_pending 但本次 LLM 回复无可见正文：参考实现为本轮 ACK 追加一段短可见文本（`ack_fallback_text + suffix`）使其成为可见 ACK；若回复是非 LLM 的命令结果或纯媒体结果（未进入 `is_llm_result` 路径），不把 ACK 附在命令/纯媒体上，保持 `ack_pending`，等待后续重试/正常可见回复或走 §9.7 短 ACK。
6. 频次/去重：同一回复最多一个帧；不要重复装饰；防止把帧附到平台不支持的非文本段。
7. 平台文本段注意：aiocqhttp 对文本段做 `.strip()`；零宽字符通常保留；尾随空格会被剥离但本协议的单个空格后面紧跟零宽帧，因此不在段尾，正常情况下不会被 strip。发送前/发送后验证帧确实保留（部署验收 §9.10）；若平台裁剪，按发送失败/降级处理，不推进 attempts。
8. 不裸隐：任何情况下不得发送“只有零宽帧”的消息或只含隐藏帧的段。

### 9.6 `after_message_sent`：发送后提交

- 发送成功后（以平台发送成功为准）才提交；发送失败/未实际发送不提交：
  - 正常可见回复附 INITIAL/RETRY/ACK：调用 core 提交计划（计数、last、attempts、awaiting、ack_pending 一起更新）；不要重复调用 `note_auto_reply`；
  - 正常可见回复无帧（非 quiet）：调用 `note_auto_reply`（计数、last）；
  - 短可见 ACK：按 ACK 提交（计数、last、attempts≥1、ack_pending=false、awaiting=false）；
  - 命令/纯媒体：不提交任何循环状态；
  - 失败（发送返回失败/帧被平台丢弃/超时）：不提交任何状态；下一次成功发送按当时状态重新规划。若发送成功但部署验收发现平台裁剪了帧，应视为“未送达合法帧”，不能提交 attempts/ack；这需要外围的发送结果/校验策略，core 不直接感知平台。
- 发送与状态提交之间可能有入站事件/重置；参考实现用 `epoch` 防止旧计划跨重置提交；若提交被拒，应重新读取状态并（如仍需）重新规划，不要强行记账。
- 发送计划生成后、提交前若发生 quiet exit/TTL 重置，旧计划的 ACK/重试不应生效；提交失败即放弃。
- **参考适配器的限制**：AstrBot/aiocqhttp 在 `after_message_sent` 时以 `event._has_send_oper` 做“是否发生过发送”的尽力判断（AstrBot 私有字段；缺失时按已发送处理），无法在平台发送成功后校验帧是否被后续环节保留。若平台发送成功但客户端/服务端裁剪了零宽帧或分隔空格，参考实现无法自动识别，可能已推进 attempts；部署验收（§9.10）必须实测帧保留。严格实现应增加发送后校验/回执，否则应把“帧被裁剪”视为发送失败并人工回滚/重置。

### 9.7 未唤醒 / LLM 不可用时的短可见 ACK 与硬静默

- **未唤醒或可预知的 LLM 不可用**（全局/会话级 LLM 关闭、无可用 chat provider，无法产生正常回复）时，收到合法广播进入 quiet 且 `ack_pending == true`：直接发送**短可见 ACK**（极短可见文本 + 空格 + 本 bot 帧），不受 quiet 硬静默限制（ACK 通道例外）；发送成功后按 ACK 提交，`ack_pending=false`。若 roster 不可用/发送失败，保持 `ack_pending`，等后续重试/后续处理；不得发送无帧的“伪 ACK”。运行时 LLM 请求失败/空回复属不可预知分支：参考实现不会在同事件补发 ACK，等待对端重试或 TTL/重置。
- **硬静默**：进入 quiet 后，若模型仍然自动回复同一 peer：
  - 允许 ACK 的交付（若 `ack_pending`，可让一条回复携带 ACK，或改发短 ACK）；
  - 除 ACK 交付外，后续自动回复一律硬静默（不发送/丢弃），直到 quiet 退出（human_reset/TTL）。
  - 若实现选择更早硬静默（不等模型收尾回复），MUST 保证 `ack_pending` 仍能通过短可见 ACK 发出。
  - **参考 AstrBot 适配器的硬静默范围**：在入站预处理阶段，对 quiet 且无待发 ACK 的 peer 消息直接 `event.stop_event()`；该 peer 的普通消息与命令都会被静默。其他人类/非 quiet peer 不受影响。若 quiet 且 `ack_pending=true`，只放行一次收尾轮（GRACE_ACK）或直接短 ACK，随后该 peer 的后续消息同样被静默。若实现要保留 quiet peer 的命令交互，需要自行区分触发来源，但不能借此把 ACK 附在命令/纯媒体上。
- **ACK 通道例外**：`ack_pending == true` 时允许短可见 ACK 通过硬静默；`ack_pending == false` 时不得无故发送短 ACK。
- **未唤醒/可预知 LLM 不可用且 ack_pending == false**（以及运行时无结果且无 ACK 任务）：不发送任何短消息；等待重置/后续。
- 进入 quiet 时的 system 提示（§9.4）让模型自然收尾；硬静默是兜底，不依赖模型服从。ACK 必须带可见文本（优先正常回复，不能正常回复则短 ACK）；短 ACK 不计入初始/重试触发（quiet 下只会走 ACK 角色）。

### 9.8 quiet 钩子处理与退出恢复

- 适配层注册单一 quiet hook（进入/退出共用）。**参考 AstrBot 适配器**把钩子用于日志/诊断（记录最近 transition），不吞消息、不做 I/O、不直接触发发送；实际策略在入站处理拿到 `handle_incoming` 结果后按 `quiet`/`ack_pending` 与 core 查询决定（ALLOW / GRACE_ACK / DIRECT_ACK / SUPPRESS），出站与提交在 §9.5–§9.7 的钩子里完成。简单回复 bot 可以直接在 hook 回调里执行静默，符合“core 只发通知、静默交外围”的边界。
- 钩子事件语义：
  - `active=true, reason="peer_broadcast"`：该 `(group, peer)` 进入 quiet；`ack_pending` 表示本 bot 是否还欠一个 ACK；若未唤醒/LLM 不可用且欠 ACK，走短 ACK；后续自动回复被硬静默（ACK 例外）。
  - `active=false, reason="human_reset"` 或 `"ttl"`：该 `(group, peer)` 退出 quiet；硬静默解除，恢复正常策略；known-bots 保留。`ack_pending` 已由 core 清为 false（退出事件中也是 false），外围应取消未发出的短 ACK 任务/收尾提示。
- 钩子回调应快速、非阻塞、捕获异常；不要在回调里重入 core 或阻塞发送；需要发送的动作放到事件处理/装饰/after 钩子中。
- 多 peer 同时退出（TTL 到期群重置）：按事件逐个处理；同一群的其他 quiet peer 也收到 exit 事件（reason 相同）；外围据此解除全部硬静默。
- hook 只是通知；**quiet 本身不要求 core 吞消息**，也不直接禁止入站处理；是否“静默回复”由外围策略决定（AstrBot：system 收尾 + 硬静默 + 未唤醒短 ACK）。

### 9.9 roster 刷新与 known-bots JSON

- **roster**：通过平台群成员列表接口获取完整成员平台账号 ID；两端必须使用相同群、相同账号 ID 规范化与排序规则（§4）。建议短缓存（例如秒级），并在“发送带帧消息前”和“验证候选帧前”刷新；成员变动时以刷新结果为准。拉取失败按 §5.4/§8.4 降级（不猜 rank、不验证帧）。roster 不应包含临时身份/昵称替代账号 ID；QQ 账号 ID 为纯数字字符串。
- **known-bots 持久化（参考 AstrBot 适配器实际格式）**：插件数据目录（`data/plugin_data/astrbot_plugin_brp/`，可用配置项 `known_bots_file` 改为相对文件名或绝对路径）下的 JSON 文件，默认 `known_bots.json`；由外围在自动新增/手动修改后落盘，加载时恢复为 core 的 known-bots 集合。写入格式：

  ```json
  {
    "known_bots": ["10001", "10002"]
  }
  ```

  - `known_bots` 为 sender 平台账号 ID 字符串数组；写入时排序（字符串字典序）、UTF-8、2 空格缩进、结尾换行。
  - 加载时容忍顶层直接是数组、以及整数元素（转字符串）；去重/去首尾空白/忽略空串。可选附加字段（如说明、更新时间）会被忽略；参考实现不写它们。
  - 每次处理入站前比较 `(mtime_ns, size, inode)`，变化时热重载并同步所有 core；文件删除等价于清空名单。
  - 损坏 JSON/UTF-8 或结构不符：先备份原文件为 `<name>.corrupt-<时间>.bak`，内存按空名单处理，原文件保留；`save()` 确认备份存在后才允许原子覆盖（临时文件 + `os.replace`）。无法备份/读取时禁止覆盖，日志报错。
  - 不因 TTL/human reset/时间自动删除；手动移除只影响后续分类，不自动解除已有 quiet（直到重置）；若移除的账号之后再次发送合法广播，会被重新学习并写回（v1 没有额外黑名单）。
  - 不要写入消息正文、rank、密钥或敏感信息；文件权限遵循插件数据目录约定。
- 参考实现在启动/退出/手动编辑后会自动校验与保存；损坏时按上一条保留备份。

### 9.10 部署验收清单与已知未验证项

协议层与 core/插件离线测试不能替代真实 QQ 链路验证。部署后至少验证：

1. **帧保留**：A 发出“可见正文 + 空格 + 帧”，B 收到的顶层文本（码点 dump）与发送完全一致；空格保留；帧后无多余字符；B 的 cleaned text 正确。
2. **客户端显示/复制**：在目标 QQ 客户端（Android/iOS/Windows/macOS/Linux/TIM 等）观察零宽串是否被裁剪/显示为可见/变为空格；复制结果码点；通知/搜索/编辑行为。若任一主流客户端不保留，“隐形”假设不成立，应停用或等待实测通过。
3. **AstrBot 管线**：入站前处理确实在 LLM 前替换文本（原始隐藏串不进入上下文）；`on_llm_request` system 提示生效；`on_decorating_result` 附加的帧在 aiocqhttp/目标适配器发送后仍保留；`after_message_sent` 提交时序正确；发送失败时不误提交（平台裁剪无自动校验，依赖验收清单）。
4. **双 bot 循环**：两个 AstrBot 实例、各自个人号 bot、同群；验证第 4 轮初始广播、2 次重试、ACK 流程、双方同时广播、未唤醒短 ACK、quiet 后硬静默、human 连击 10 / TTL 60min 重置、known-bots 持久化与手动编辑。由于真实 QQ 只有两个 bot 同群，注意先在小群/测试群验证。
5. **用户可见性示意**：正常群成员看到的是“正文 + 一个空格（可能不可察觉）”；零宽帧不显示/可能异常显示取决于客户端；确定产品上是否接受。
6. **平台规则**：确认零宽字符、bot 互认与自动回复行为符合 QQ 运营规范/账号风险承受；不用于规避平台识别或刷量。

**当前未验证/限制（诚实声明）**：真实 QQ 服务端/客户端对 U+200B/C/D/U+2060 与尾随空格的保留率未做端到端实测；AstrBot 4.27.5 的具体钩子行为需按部署版本核对；真实双个人号 bot 循环与平台风控未测。协议与参考实现按 AstrBot 4.27.x 源码接口与离线模拟实现，部署后必须执行上述验收。

---

## 10. 测试向量与一致性

- 机器可读向量：`tests/vectors/brp_v1_vectors.json`。JSON 中的零宽字符以**真实 UTF-8 码点**保存（也可以用等价 `\uXXXX` 转义表示）；比较时必须按 `json` 解析后的码点，不能依赖渲染结果。`symbols`、`visibility_predicate`、`decode_reasons` 等元数据与本文一致。
- 向量覆盖：
  - **元数据**：version、symbol map/alphabet、defaults、R/帧长边界表、可见字符判定、拒绝原因、状态向量格式说明；
  - **roster 排序**：显式名单排序、数字/非数字混排、重复去重、前导零 tie-break（确定性）、大名单 materialize/ranks；
  - **编码**：rank 0、62、63、64、127、128、254、255、500、1022、1023、1024、2999、4094，以及 mixed 名单 rank 4/5；每例含 roster/sender/rank → R/bits/frame/完整 message；
  - **worked examples**：rank 0、63、2999 的逐步 bits 推导；
  - **解码接受**：4/5/6/7 字符（含边界 62/63、254/255、1022/1023、2999/4094）、分隔空格与正文内零宽边界、组合标记/emoji、人类自标；
  - **解码拒绝**：无尾随 run/帧后多字符/帧后额外零宽、缺/错分隔符、无可见正文（空格/零宽/组合/filler 等）、长度错（截断/加长/非最小/长随机串/双帧/帧间插入）、version 00/10/11、rank bits 不符（复制同群他人/人类复读/同长度不同 rank/n=0/未知 rank/跨群复制同长度与不同长度）、sender 不在 roster/空 roster/roster 不可用，以及检查顺序用例；
  - **状态机场景**（`state_machine_vectors`）：初始触发、2 次重试耗尽、B 最近/不最近、A 侧等待 ACK 晚于 T 的迟到 ACK、B 侧等待 ACK 非最近、同时广播、活跃窗口 300s 精确边界、人类连击 K=10 与 known-bot 打断、进入 quiet 清零 human_streak、TTL 60min 精确边界与全局重置、quiet TTL 不被重复广播延长、known-bot 永久与手动编辑、人类复读被拒 + 人类自标被接受、命令/纯媒体不计数、发送/roster 失败不推进 attempts、short ACK 失败保留 ack_pending、roster churn 误拒后重试恢复、重置按群隔离；
  - **extension 边界**：rank 4094/4095 的 7/8 字符边界（8 字符仅 roster ≥4096 的扩展场景，超出 QQ 3000 人群）。
- 一致性要求：
  - 编码向量：实现按 §4 排序得到 sender rank；按 §5 编码，帧/完整消息必须逐码点一致。
  - 解码向量：实现按 §6 顺序判定；`accepted` 与 `reason` 必须一致；接受时 `cleaned_text`/`frame`/`version`/`rank` 必须一致；拒绝/no_frame 时文本必须不变。`reason` 是诊断性要求；只返回“接受/None”的极简实现至少必须满足 accept/reject 判定与 cleaned text，完整实现应匹配 reason。
  - 状态向量：按 §8 语义执行操作；`state` 字段为断言子集（只比较出现的字段）；`hook_events` 按顺序精确匹配；`frame_kind`、`frame`、`message` 精确匹配；`decode` 为断言子集。`resets` 列出该步触发的群重置。状态向量同时覆盖 core 与外围最小策略（命令/纯媒体不计数、quiet 硬静默、短 ACK、失败不提交）。
- 参考校验：向量的 JSON 可解析；零宽字符与 §3.2 字母表一致；编码/解码/状态期望与参考实现 `brp_core` 及规范一致。

---

## 11. 版本演进与兼容

- **v1 唯一定义**：version 字段恒为 `01`；无 magic/长度/CRC 扩展；帧字段只有 version + rank。
- **未知版本**：任何非 `01` 的 version 一律拒绝（`UNSUPPORTED_VERSION`）；不得猜测或兼容解析；不得把旧/新版本帧当普通文本中的有效信号。v1 不对未知版本做降级。
- **未来版本**：新版本 MUST 使用新的 version 位值并定义自己的解码；v1 实现 MUST NOT 自动接受；未来版本若改变 rank 字段/字母表/帧布局，必须重新声明并更新向量。
- **rank 字段扩展**：同一公式自然支持更宽 R；v1 必选范围 4–7 字符（rank 0..4094）；8 字符为 extension（roster ≥4096），实现 MAY 支持或显式拒绝。
- **配置**：`min_rank_bits`、`version` 改变会破坏标准 v1 互通；仅用于测试/私有部署，且两端必须一致。其余状态参数（N、retry_count、T、K、TTL）为本地策略；改变会改变行为但不改变帧格式，不影响跨实现解码（只要对方实现同一版本与 rank 规则）。
- **扩展原则**：不向文本帧塞入额外自由字段（nonce/身份/能力/正文）；需要身份/认证/能力协商时走带外或未来独立绑定，不在 v1 帧中“顺手”解决（参考研究文档的结论）。

---

## 12. 开放问题与已知限制

1. QQ 服务端/客户端对 U+200B/C/D/U+2060 与尾随 ASCII 空格的实际保留率；需按 §9.10 实测，未证实前不宣称“人类不可见/平台可靠”。
2. AstrBot 4.27.x 具体钩子（入站预处理、`on_llm_request`、`on_decorating_result`、`after_message_sent`）与多适配器行为需部署后核对；aiocqhttp 的 `.strip()` 与文本段拼接/发送行为需实测。
3. 不合作 bot（不实现 BRP、不发帧）无法被协议阻止；human reset 只是启发式安全网，可能被未知 bot 消息触发，也可能因 known-bot 打断而不触发；不保证必停所有 bot。
4. 人类自标会被接受；同群复读被确定性拒绝；跨群/roster 严重不一致存在罕见假阳性；无身份认证。
5. 非 LLM 插件回复、命令响应、纯媒体不纳入 N 计数；纯媒体导致的“没有正常可见回复可附帧”可能使广播延后，直到下一次正常可见回复。
6. 短 ACK 计入 `auto_reply_count` 并置 attempts≥1 是参考实现的约定（ACK 帧即广播、可见 ACK 即自动可见回复）；若未来调整需同步更新规范与向量。
7. 重置时保留 `last_auto_reply_at`；因此 human reset 后 300s 内收到的合法广播仍可能因真实 recent 被视作循环；TTL 场景通常早已过期。若产品希望“新纪元完全清零活跃窗口”，需作为显式变更评估（当前规范按重置清单保留）。
8. 未验证真实 QQ 双个人号 bot 端到端；平台规则/账号风险由部署方评估；协议不承诺防封/防识别/合规。
9. 研究文档中讨论的更广生态（多框架、签名、身份、STOP 等）不在 v1 范围；BRP/1 是窄的 loop-signaling 文本绑定，不是 bot 身份/授权系统。

---

## 附录 A：关键伪代码索引

- R 计算 / 编码：§3.3、§5.2；帧长表：§3.4。
- 可见字符判定：§3.5；roster 排序/rank：§4.2。
- 解码检查顺序：§6.2；拒绝原因：§6.3；精确边界：§6.5；确定性拒绝：§6.6。
- 状态字段/不变量：§8.2；入站：§8.4；出站/提交：§8.5；短 ACK：§8.6；quiet/TTL/hook：§8.7；known-bots：§8.8；汇总：§8.9、§8.10。

## 附录 B：状态向量格式（对应 JSON `state_vector_format`）

- 场景：`id`、`description`、`bots`（alias → `{self_id, known_bots}`）、`groups`（group_id → `{roster_ref}`）、可选 `initial_state`、`steps`、可选 `final_expect`、`config`（缺省用 §8.1 默认）。
- `initial_state[bot].groups[group]`：`{human_streak?, epoch?, peers: {peer_id: {auto_reply_count, last_auto_reply_at, broadcast_attempts, awaiting_ack, quiet, quiet_started_at, ack_pending}}}`；未列出的字段/peer 用默认值（0/null/false）。`known_bots` 在 `bots[alias].known_bots` 中给出（排序后的数组）。
- 步骤通用字段：`op`、`bot`、`now`（整数秒；同一 bot 的 now 单调不降）、`expect`。
  - `reply`：`group_id`、`peer`、`visible_text`（纯媒体可为 null）、`reply_kind` = `"normal"`（默认）| `"command"` | `"pure_media"`、`send_ok`（默认 true）、`roster_ok`（默认 true）。期望：`frame_kind` = `"initial"` | `"retry"` | `"ack"` | `"none"` | `"degraded_no_frame"` | `"silenced"`；`frame`（字符串或 null）；`message`（实际发送全文或 null）；`state`（断言子集）；`hook_events`（本次触发的钩子事件，通常 []）；可选 `resets`。语义：正常可见回复按 §8.5/§9.5–§9.7 模拟（quiet 无 ack → 硬静默；quiet 有 ack → ACK；非 quiet → initial/retry/none；roster 失败降级且 note；send 失败不提交；命令/纯媒体不调用 core、不附帧不计数）。
  - `short_ack`：`group_id`、`peer`、`visible_text`、`send_ok`、`roster_ok`。仅 `ack_pending` 时发送；`frame_kind` 为 `"ack"` | `"none"` | `"degraded_no_frame"`；成功按 ACK 提交；失败/roster 失败保持 `ack_pending`；无 pending 不发送。
  - `incoming`：`group_id`、`sender`、`message`、`roster_ok`（默认 true）。期望：`decode`（§6 结果的断言子集：`accepted`、`status`、`reason`、`cleaned_text`、`version`、`rank`、`frame` 等）；`state`；`hook_events`；`resets`（如 `[{"group_id":"g1","reason":"human_reset"}]`）；`decode` 拒绝时 `text_unchanged: true`。
  - `tick`：仅 TTL 扫描；期望 `hook_events`、`state`、`resets`。
  - `roster_refresh`：`group_id`、`roster_ref`；期望 `ranks`（对指定 ID 的 rank 断言，如 `{"10001":1,"10002":2}`）；只改变该 bot 的 roster 视图。
  - `known_bots_edit`：`add`、`remove` 数组；期望 `known_bots`（排序后）；等价于手动编辑 JSON 后重载。
- `expect.state` 形如：`{known_bots: [...], groups: {gid: {human_streak?, epoch?, peers: {peer_id: {field: value...}}}}}`；只比较出现的字段。`hook_events` 元素：`{bot, group_id, peer_id, active, reason, ack_pending, now}`；顺序必须一致（退出按 peer_id 排序）。`resets` 元素：`{group_id, reason}`。
- 向量中的 `expect` 是必要断言；实现可有额外诊断字段。`decode` 的 `reason` 对完整实现是规范要求；只暴露接受/None 的核心实现至少须匹配 `accepted`、接受时的 `cleaned_text`/`frame`/`rank`，以及拒绝时的“文本不变”。

## 附录 C：向量覆盖矩阵（摘要）

| 需求点 | 向量/场景 |
|---|---|
| 帧字母表/version/rank 编码 | `encode_vectors`、`worked_examples`、`extension_boundary_vectors` |
| rank 0/62/63/64/127/128/1023/1024/2999 | `encode_vectors`、`decode_accept_vectors`（另含 254/255/500/1022/4094） |
| 4/5/6/7 字符解码 | `decode_accept_vectors` |
| 帧后多字符/额外零宽、无可见正文、缺/错分隔符、长度/version/rank 错、sender 不在 roster、未知 rank、跨群、人类复读 | `decode_reject_vectors`、`sm_human_replay_rejected_self_label_accepted` |
| 自标接受 | `dec_accept_human_self_label_rank2`、`sm_human_replay_rejected_self_label_accepted` |
| 初始触发（第 N+1 次）与 2 次重试耗尽 | `sm_initial_broadcast_after_n`、`sm_retry_exhaustion` |
| B 最近/不最近；活跃窗口 300s 边界 | `sm_b_recent_window_ack_on_normal_reply`、`sm_b_not_recent_then_recent`、`sm_active_window_boundary_300s` |
| 等待 ACK 例外（晚于 T 的迟到 ACK） | `sm_awaiting_ack_late_ack_beyond_window`、`sm_b_awaiting_ack_not_recent` |
| 同时广播、互相当 ACK、不再回帧 | `sm_simultaneous_broadcast` |
| 人类连击 K=10、known-bot 打断、自身消息忽略 | `sm_human_streak_k10_reset_and_new_epoch`、`sm_known_bot_interrupts_streak_self_reply_ignored` |
| 进入 quiet 清零 human_streak | `sm_enter_quiet_resets_human_streak`、`sm_human_streak_k10_reset_and_new_epoch` |
| TTL 60min 精确边界、全局释放全部 quiet、不因广播延长 | `sm_ttl_expiry_global_reset_no_extension` |
| known-bot 永久、手动编辑 | `sm_known_bot_permanent_and_manual_edit`、`sm_human_streak_k10_reset_and_new_epoch`、`sm_ttl_expiry_global_reset_no_extension` |
| ACK 必须带可见文本、正常回复优先、短 ACK 兜底、失败保留 ack_pending | `sm_b_recent_window_ack_on_normal_reply`、`sm_b_unwoken_short_ack_retry_and_failure`、`sm_b_awaiting_ack_not_recent` |
| 命令/纯媒体不计数不附帧 | `sm_command_and_pure_media_not_counted`、`sm_b_recent_window_ack_on_normal_reply`（命令不携带 ACK） |
| 发送/roster 失败不推进 attempts、消息仍可发 | `sm_failure_do_not_advance_attempts`、`sm_b_unwoken_short_ack_retry_and_failure` |
| roster churn 假阴性→重试恢复 | `sm_roster_churn_false_negative_recovered_by_retry` |
| 重置按群隔离 | `sm_reset_group_scoped` |
| 固定的边界（7/8 字符，仅 >4095 人群） | `extension_boundary_vectors`、`encode_vectors` rank 4094 |

---

*本规范是 BRP/1 的权威定义；研究文档仅作背景。若实现与本文冲突，以本文和测试向量为准；发现规范歧义请同时更新两者。*

