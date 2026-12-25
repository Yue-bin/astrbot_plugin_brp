"""BRP/1 帧编解码。

协议摘要（详见 docs/protocol/brp-v1.md）：
- 广播附着在可见文本末尾：``可见正文 + U+0020 + 零宽帧``。
- 零宽帧是整个消息末尾连续的一段字母表字符；第一个 2 bit 是 version，
  随后是变长的 rank 字段（编码 ``rank + 1``）。
- 零宽字母表及 2-bit 映射：
  ``00 -> U+200B``、``01 -> U+200C``、``10 -> U+200D``、``11 -> U+2060``。
- rank 字段宽度 R 是满足 ``R >= max(6, bit_length(rank + 1))`` 的最小偶数；
  帧字符数为 ``(2 + R) / 2``。QQ 3000 人群最高 rank 2999，对应 7 个零宽字符。
- 没有 hash、magic、CRC、签名或加密：sender 身份由平台事件的 sender 与
  同群成员排序的 rank 绑定。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

VERSION_V1 = 1
DELIMITER = " "
MIN_RANK_BITS = 6

#: 2-bit 值 0..3 对应的零宽字符。
FRAME_SYMBOLS: tuple[str, ...] = ("\u200b", "\u200c", "\u200d", "\u2060")
_SYMBOL_TO_VALUE = {symbol: value for value, symbol in enumerate(FRAME_SYMBOLS)}

#: 明显不可见/占位字符；除了 Unicode 类别外，额外排除这些常见 filler。
_EXTRA_INVISIBLE = frozenset(
    "\u00ad\u034f\u115f\u1160\u17b4\u17b5\u180e\u2800\u3164\ufeff"
)
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Cc", "Cs", "Cn", "Mn", "Me", "Zl", "Zp", "Zs"})


@dataclass(frozen=True)
class ParsedFrame:
    """一次成功解码的 BRP/1 帧。"""

    version: int
    rank: int
    frame: str
    cleaned_text: str
    frame_chars: int
    rank_bits: int


def _even_ceil(value: int) -> int:
    return value if value % 2 == 0 else value + 1


def rank_bits_for_rank(rank: int, min_rank_bits: int = MIN_RANK_BITS) -> int:
    """返回 rank 字段的 bit 宽度 R（偶数，至少 min_rank_bits）。"""

    if isinstance(rank, bool) or not isinstance(rank, int) or rank < 0:
        raise ValueError("rank 必须是非负整数")
    if isinstance(min_rank_bits, bool) or not isinstance(min_rank_bits, int):
        raise ValueError("min_rank_bits 必须是 >= 2 的偶数")
    if min_rank_bits < 2 or min_rank_bits % 2:
        raise ValueError("min_rank_bits 必须是 >= 2 的偶数")
    return _even_ceil(max(min_rank_bits, (rank + 1).bit_length()))


def frame_chars_for_rank(rank: int, min_rank_bits: int = MIN_RANK_BITS) -> int:
    """返回该 rank 对应的零宽帧字符数。"""

    return (2 + rank_bits_for_rank(rank, min_rank_bits)) // 2


def has_visible_text(text: str) -> bool:
    """正文是否含有至少一个真正可见字符（排除空白、格式/控制/组合不可见字符与常见 filler）。"""

    if not isinstance(text, str):
        return False
    for char in text:
        if char in _EXTRA_INVISIBLE or char.isspace():
            continue
        if unicodedata.category(char) in _INVISIBLE_CATEGORIES:
            continue
        return True
    return False


def _bits_to_symbols(bits: str) -> str:
    if len(bits) % 2:
        raise ValueError("帧比特数必须是偶数")
    return "".join(FRAME_SYMBOLS[int(bits[i : i + 2], 2)] for i in range(0, len(bits), 2))


def encode_frame(
    rank: int,
    *,
    version: int = VERSION_V1,
    min_rank_bits: int = MIN_RANK_BITS,
) -> str:
    """把 version 与 rank 编成零宽帧字符串（不含分隔空格）。"""

    if isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= 3:
        raise ValueError("version 必须是 0..3 的整数")
    width = rank_bits_for_rank(rank, min_rank_bits)
    value = rank + 1
    bits = f"{version:02b}" + format(value, f"0{width}b")
    return _bits_to_symbols(bits)


def encode_message(
    visible_text: str,
    rank: int,
    *,
    version: int = VERSION_V1,
    min_rank_bits: int = MIN_RANK_BITS,
) -> str:
    """构造一条带 BRP 广播的完整可见消息：``visible_text + ' ' + frame``。

    可见正文必须至少含一个可见字符，否则拒绝（广播不能裸着隐藏发送）。
    """

    if not has_visible_text(visible_text):
        raise ValueError("广播必须附着在至少含一个可见字符的正文上")
    return visible_text + DELIMITER + encode_frame(rank, version=version, min_rank_bits=min_rank_bits)


def _candidate_parts(text: str) -> tuple[str, str] | None:
    """拆出候选帧的 ``(可见正文, 零宽 run)``；不依赖 rank/长度。"""

    if not isinstance(text, str) or not text:
        return None
    index = len(text)
    while index > 0 and text[index - 1] in _SYMBOL_TO_VALUE:
        index -= 1
    if index == len(text):
        return None
    if index == 0 or text[index - 1] != DELIMITER:
        return None
    prefix = text[: index - 1]
    if not has_visible_text(prefix):
        return None
    return prefix, text[index:]


def has_frame_candidate(text: str) -> bool:
    """判断文本是否具备 BRP 候选帧的结构前提。

    只做不依赖 rank/长度的结构检查：末尾有连续零宽字母表字符，其前是
    U+0020，且空格前有可见正文。用于决定是否需要拉取 roster 做完整验证。
    """

    return _candidate_parts(text) is not None


def decode_frame(
    text: str,
    sender_rank: int | None,
    *,
    version: int = VERSION_V1,
    min_rank_bits: int = MIN_RANK_BITS,
) -> ParsedFrame | None:
    """按发送者在当前群名单中的 rank 验证并解码尾帧。

    任何结构、长度、version 或 rank bits 不匹配都返回 ``None``；不会宽松地
    截取末尾 K 个字符，也不会搜索正文中间的零宽串。``sender_rank=None`` 表示
    无法确认发送者身份，一律返回 ``None``。
    """

    if not isinstance(text, str) or sender_rank is None:
        return None
    if isinstance(sender_rank, bool) or not isinstance(sender_rank, int) or sender_rank < 0:
        return None
    if isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= 3:
        return None

    parts = _candidate_parts(text)
    if parts is None:
        return None
    prefix, hidden = parts
    width = rank_bits_for_rank(sender_rank, min_rank_bits)
    expected_chars = (2 + width) // 2
    if len(hidden) != expected_chars:
        return None

    bits = "".join(format(_SYMBOL_TO_VALUE[char], "02b") for char in hidden)
    if len(bits) != 2 + width:
        return None
    decoded_version = int(bits[:2], 2)
    if decoded_version != version:
        return None
    decoded_value = int(bits[2:], 2)
    if decoded_value != sender_rank + 1:
        return None

    return ParsedFrame(
        version=decoded_version,
        rank=sender_rank,
        frame=hidden,
        cleaned_text=prefix,
        frame_chars=expected_chars,
        rank_bits=width,
    )
