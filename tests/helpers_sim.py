"""双 bot 模拟辅助：只用 brp_core 公共接口，不模拟 AstrBot。"""

from __future__ import annotations

from dataclasses import dataclass, field

from brp_core import BRPCore, Roster
from brp_core.codec import FRAME_SYMBOLS

GROUP = "sim-group"


@dataclass
class SimBot:
    self_id: str
    roster: Roster
    core: BRPCore
    sent: list[str] = field(default_factory=list)
    received: list[tuple[str, str]] = field(default_factory=list)
    cleaned_received: list[str] = field(default_factory=list)

    @classmethod
    def create(cls, self_id: str, roster: Roster, *, hooks=None, **config_kwargs):
        core = BRPCore(
            self_id,
            config=__import__("brp_core").BRPConfig(**config_kwargs),
            quiet_hook=(hooks.append if hooks is not None else None),
        )
        return cls(self_id=self_id, roster=roster, core=core)

    def emit_reply(self, peer: str, visible: str, now: float) -> str | None:
        """模拟一条自动回复；返回实际发送的文本（可能带帧），被静默时返回 None。"""
        if self.core.is_quiet(GROUP, peer) and not self.core.pending_ack(GROUP, peer):
            return None
        plan = self.core.plan_outgoing(
            GROUP, peer, now, self.roster, has_visible_text=True
        )
        if plan is None:
            if self.core.is_quiet(GROUP, peer):
                return None
            self.core.note_auto_reply(GROUP, peer, now)
            text = visible
        else:
            committed = self.core.commit_outgoing(plan, now)
            if not committed:
                return None
            if plan.role.value == "ack":
                text = "收到，先结束。" + plan.suffix
            else:
                text = visible + plan.suffix
        self.sent.append(text)
        return text

    def receive(self, sender: str, text: str, now: float):
        self.received.append((sender, text))
        result = self.core.handle_incoming(GROUP, sender, text, self.roster, now)
        self.cleaned_received.append(result.cleaned_text)
        return result


def strip_frame(text: str) -> str:
    """把消息末尾的 BRP 帧（含分隔空格）去掉，模拟丢帧/平台裁剪。"""
    end = len(text)
    while end > 0 and text[end - 1] in FRAME_SYMBOLS:
        end -= 1
    if end < len(text) and end > 0 and text[end - 1] == " ":
        end -= 1
    return text[:end]


def run_loop(a: SimBot, b: SimBot, *, start_time: float = 100.0, max_messages: int = 20):
    """A、B 轮流向对方自动回复，直到一方不再发出消息。"""
    current, other = a, b
    now = start_time
    messages: list[tuple[str, str, float]] = []
    while len(messages) < max_messages:
        visible = f"{current.self_id} reply {len(messages) + 1}"
        text = current.emit_reply(other.self_id, visible, now)
        if text is None:
            break
        messages.append((current.self_id, text, now))
        other.receive(current.self_id, text, now)
        current, other = other, current
        now += 1.0
    return messages, now
