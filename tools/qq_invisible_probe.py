#!/usr/bin/env python3
"""QQ 纯文本不可见字符实测工具。

用法：
  python3 tools/qq_invisible_probe.py --emit          # 输出测试消息
  python3 tools/qq_invisible_probe.py --emit --out docs/research/qq-invisible-probe.txt
  python3 tools/qq_invisible_probe.py --check received.txt
  python3 tools/qq_invisible_probe.py --dump received.txt

测试消息只用于人工验证客户端/平台是否保留各类 Unicode 不可见字符；
不要把其中的变体选择符 / Tags 当成 BRP 的生产载荷。
"""
from __future__ import annotations

import argparse
import sys
import unicodedata
from pathlib import Path

# 测试字符（全部用转义，保证脚本源码本身干净）
ZWSP = "\u200b"          # ZERO WIDTH SPACE
ZWNJ = "\u200c"          # ZERO WIDTH NON-JOINER
ZWJ = "\u200d"           # ZERO WIDTH JOINER
WJ = "\u2060"            # WORD JOINER
ISS = "\u2063"           # INVISIBLE SEPARATOR
CGJ = "\u034f"           # COMBINING GRAPHEME JOINER
SHY = "\u00ad"           # SOFT HYPHEN
BOM = "\ufeff"           # ZERO WIDTH NO-BREAK SPACE / BOM
HANGUL = "\u3164"        # HANGUL FILLER
BRAILLE = "\u2800"       # BRAILLE PATTERN BLANK
VS16 = "\ufe0f"          # VARIATION SELECTOR-16
VS17 = "\U000e0100"      # VARIATION SELECTOR-17
LRM = "\u200e"           # LEFT-TO-RIGHT MARK
RLM = "\u200f"           # RIGHT-TO-LEFT MARK
LRI = "\u2066"           # LEFT-TO-RIGHT ISOLATE
PDI = "\u2069"           # POP DIRECTIONAL ISOLATE

TAG_B = "\U000e0042"
TAG_R = "\U000e0052"
TAG_P = "\U000e0050"
TAG_G = "\U000e0067"
TAG_E = "\U000e0065"
TAG_N = "\U000e006e"
TAG_CANCEL = "\U000e007f"
FLAG_ENGLAND = "\U0001f3f4" + TAG_G + TAG_B + TAG_E + TAG_N + TAG_G + TAG_CANCEL

BASE4 = {0: ZWSP, 1: ZWNJ, 2: ZWJ, 3: WJ}
BASE4_REV = {v: k for k, v in BASE4.items()}


def encode_payload(text: str) -> str:
    """把 UTF-8 字节编码成 2 bit/字符的零宽载荷（00=ZWSP, 01=ZWNJ, 10=ZWJ, 11=WJ）。"""
    out: list[str] = []
    for byte in text.encode("utf-8"):
        for shift in (6, 4, 2, 0):
            out.append(BASE4[(byte >> shift) & 0b11])
    return "".join(out)


def decode_payload(chars: str) -> str:
    """解码 encode_payload 产出的零宽串；遇到非零宽字符返回错误。"""
    bits: list[str] = []
    for ch in chars:
        if ch not in BASE4_REV:
            raise ValueError(f"not a payload character: U+{ord(ch):04X}")
        bits.append(format(BASE4_REV[ch], "02b"))
    bitstr = "".join(bits)
    raw = bytes(int(bitstr[i:i + 8], 2) for i in range(0, len(bitstr) - len(bitstr) % 8, 8))
    return raw.decode("utf-8")


PAYLOAD_TEXT = "BRP-TEST"
PAYLOAD = encode_payload(PAYLOAD_TEXT)

# (label, line builder, expected codepoints in order)
# expected 是“应该能在该行里按顺序找到的不可见码点”；X1 另外做 payload 解码。
CASES: list[tuple[str, str, list[str]]] = []
CASES.append(("A1", f"A1 零宽空格 ZWSP U+200B：甲{ZWSP}乙", [ZWSP]))
CASES.append(("A2", f"A2 零宽非连接 ZWNJ U+200C：甲{ZWNJ}乙", [ZWNJ]))
CASES.append(("A3", f"A3 零宽连接 ZWJ U+200D：甲{ZWJ}乙", [ZWJ]))
CASES.append(("A4", f"A4 单词连接 WJ U+2060：甲{WJ}乙", [WJ]))
CASES.append(("A5", f"A5 不可见分隔 ISS U+2063：甲{ISS}乙", [ISS]))
CASES.append(("B1", f"B1 组合字素连接 CGJ U+034F：甲{CGJ}乙", [CGJ]))
CASES.append(("C1", f"C1 软连字符 SHY U+00AD：甲{SHY}乙", [SHY]))
CASES.append(("D1", f"D1 BOM U+FEFF：甲{BOM}乙", [BOM]))
CASES.append(("E1", f"E1 朝鲜文填充 U+3164：甲{HANGUL}乙", [HANGUL]))
CASES.append(("E2", f"E2 盲文空白 U+2800：甲{BRAILLE}乙", [BRAILLE]))
CASES.append(("F1", f"F1 变体选择符 VS16 U+FE0F：❤{VS16}", [VS16]))
CASES.append(("F2", f"F2 扩展变体选择符 VS17 U+E0100：葛{VS17}", [VS17]))
CASES.append(("G1", f"G1 合法旗帜 tag 序列（英格兰旗）：{FLAG_ENGLAND}", [TAG_G, TAG_B, TAG_E, TAG_N, TAG_G, TAG_CANCEL]))
CASES.append(("G2", f"G2 任意 TAG 字母 B/R/P U+E0042/E0052/E0050：甲{TAG_B}{TAG_R}{TAG_P}乙", [TAG_B, TAG_R, TAG_P]))
CASES.append(("H1", f"H1 左到右标记 LRM U+200E：A{LRM}B", [LRM]))
CASES.append(("H2", f"H2 右到左标记 RLM U+200F：A{RLM}B", [RLM]))
CASES.append(("I1", f"I1 Bidi 隔离 LRI/PDI U+2066/U+2069：{LRI}abc{PDI}", [LRI, PDI]))
CASES.append(("X1", f"X1 连续零宽载荷（用脚本解码）：{PAYLOAD}", []))

HEADER = [
    "QQ 不可见字符测试 v1",
    "请整条复制回传，不要截图、不要手打。每行冒号后的可见字之间夹着被测字符。",
    "",
]


def build_message() -> str:
    return "\n".join(HEADER + [line for _, line, _ in CASES]) + "\n"


def _segments(text: str) -> dict[str, str]:
    """按标签切段：即使换行被客户端合并，也能定位每个标签到下一个标签之间。"""
    positions: list[tuple[int, str]] = []
    for label, _, _ in CASES:
        pos = text.find(label + " ")
        if pos != -1:
            positions.append((pos, label))
    positions.sort()
    result: dict[str, str] = {}
    for i, (pos, label) in enumerate(positions):
        end = positions[i + 1][0] if i + 1 < len(positions) else len(text)
        result[label] = text[pos:end]
    return result


def _contains_ordered(haystack: str, needles: list[str]) -> tuple[bool, list[str]]:
    missing: list[str] = []
    pos = 0
    for needle in needles:
        found = haystack.find(needle, pos)
        if found == -1:
            missing.append(needle)
        else:
            pos = found + len(needle)
    return not missing, missing


def check(text: str) -> int:
    segments = _segments(text)
    failures = 0
    print("== 不可见字符保留检查 ==")
    for label, _, expected in CASES:
        segment = segments.get(label)
        if segment is None:
            print(f"[MISS] {label}: 没有找到这一行（标签可能被改动/消息被截断）")
            failures += 1
            continue
        if label == "X1":
            # X1 的 segment 里可能有标签中的普通字符；提取零宽类载荷
            chars = "".join(ch for ch in segment if ch in BASE4_REV)
            try:
                decoded = decode_payload(chars)
            except Exception as exc:  # noqa: BLE001 - 诊断工具直接显示原因
                print(f"[FAIL] {label}: 载荷无法解码（{exc}）；期望 {PAYLOAD_TEXT!r}")
                failures += 1
                continue
            ok = decoded == PAYLOAD_TEXT
            print(f"[{'PASS' if ok else 'FAIL'}] {label}: 解码为 {decoded!r}，期望 {PAYLOAD_TEXT!r}")
            failures += 0 if ok else 1
            continue
        ok, missing = _contains_ordered(segment, expected)
        if ok:
            print(f"[PASS] {label}: 保留 {', '.join(_fmt(c) for c in expected)}")
        else:
            print(f"[FAIL] {label}: 缺少 {', '.join(_fmt(c) for c in missing)}")
            failures += 1
    print(f"\n合计：{len(CASES) - failures}/{len(CASES)} 通过")
    return 0 if failures == 0 else 1


def _fmt(ch: str) -> str:
    return f"U+{ord(ch):04X} {unicodedata.name(ch, '?')}"


def dump(text: str) -> None:
    print("== 逐行转义视图（复制后的原文）==")
    for i, line in enumerate(text.splitlines(), 1):
        print(f"{i:02d}: {ascii(line)}")
    print("\n== 非 ASCII 码点统计 ==")
    counts: dict[int, int] = {}
    for ch in text:
        if ord(ch) > 0x7F:
            counts[ord(ch)] = counts.get(ord(ch), 0) + 1
    for cp, count in sorted(counts.items()):
        print(f"U+{cp:04X}  x{count:<3} {unicodedata.name(chr(cp), '?')}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emit", action="store_true", help="输出测试消息")
    parser.add_argument("--out", help="与 --emit 一起用，写入 UTF-8 文件")
    parser.add_argument("--check", metavar="FILE", help="检查从 QQ 复制回来的文本（- 表示 stdin）")
    parser.add_argument("--dump", metavar="FILE", help="输出逐行转义视图（- 表示 stdin）")
    args = parser.parse_args()

    if args.check:
        text = sys.stdin.read() if args.check == "-" else Path(args.check).read_text(encoding="utf-8-sig")
        return check(text)
    if args.dump:
        text = sys.stdin.read() if args.dump == "-" else Path(args.dump).read_text(encoding="utf-8-sig")
        dump(text)
        return 0

    message = build_message()
    if args.out:
        Path(args.out).write_text(message, encoding="utf-8")
        print(f"已写入 {args.out}（{len(message)} 字符，{len(message.encode('utf-8'))} 字节）", file=sys.stderr)
    else:
        sys.stdout.write(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
