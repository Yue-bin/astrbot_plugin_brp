"""BRP/1 平台无关状态机与单一 quiet 钩子。"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .codec import ParsedFrame, decode_frame, encode_frame, rank_bits_for_rank
from .roster import Roster, RosterError

DEFAULT_VERSION = 1
_LOGGER = logging.getLogger(__name__)


def _as_float(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是数字") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} 必须是有限数字")
    return result


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是整数")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是整数") from exc
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{name} 必须是整数")
    return result


@dataclass(frozen=True)
class BRPConfig:
    """可配置参数；默认值即本次已确认的设计默认值。"""

    n_rounds: int = 3
    retry_count: int = 2
    peer_recent_seconds: float = 300.0
    human_streak_threshold: int = 10
    quiet_ttl_seconds: float = 3600.0
    min_rank_bits: int = 6
    version: int = DEFAULT_VERSION

    def __post_init__(self) -> None:
        if _as_int(self.n_rounds, "n_rounds") < 1:
            raise ValueError("n_rounds 必须 >= 1")
        if _as_int(self.retry_count, "retry_count") < 0:
            raise ValueError("retry_count 必须 >= 0")
        if _as_float(self.peer_recent_seconds, "peer_recent_seconds") < 0:
            raise ValueError("peer_recent_seconds 必须 >= 0")
        if _as_int(self.human_streak_threshold, "human_streak_threshold") < 1:
            raise ValueError("human_streak_threshold 必须 >= 1")
        if _as_float(self.quiet_ttl_seconds, "quiet_ttl_seconds") <= 0:
            raise ValueError("quiet_ttl_seconds 必须 > 0")
        min_bits = _as_int(self.min_rank_bits, "min_rank_bits")
        if min_bits < 2 or min_bits % 2:
            raise ValueError("min_rank_bits 必须是 >= 2 的偶数")
        if _as_int(self.version, "version") not in (0, 1, 2, 3):
            raise ValueError("version 必须是 0..3")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> "BRPConfig":
        """从插件配置字典安全取值，未提供的字段用默认值。"""

        data = data or {}
        return cls(
            n_rounds=_as_int(data.get("n_rounds", cls.n_rounds), "n_rounds"),
            retry_count=_as_int(data.get("retry_count", cls.retry_count), "retry_count"),
            peer_recent_seconds=_as_float(
                data.get("peer_recent_seconds", cls.peer_recent_seconds),
                "peer_recent_seconds",
            ),
            human_streak_threshold=_as_int(
                data.get("human_streak_threshold", cls.human_streak_threshold),
                "human_streak_threshold",
            ),
            quiet_ttl_seconds=_as_float(
                data.get("quiet_ttl_seconds", cls.quiet_ttl_seconds),
                "quiet_ttl_seconds",
            ),
            min_rank_bits=_as_int(
                data.get("min_rank_bits", cls.min_rank_bits),
                "min_rank_bits",
            ),
            version=_as_int(data.get("version", cls.version), "version"),
        )


class OutgoingRole(str, Enum):
    """当前这条正常回复应附带的帧类型。"""

    ACK = "ack"
    INITIAL = "initial"
    RETRY = "retry"


@dataclass(frozen=True)
class QuietTransition:
    """单一 quiet 钩子的事件载荷：进入或退出某个 peer 的 quiet。"""

    group_id: str
    peer_id: str
    active: bool
    reason: str
    ack_pending: bool
    now: float


@dataclass(frozen=True)
class IncomingResult:
    """一次进入消息的处理结果；不包含任何吞消息/注入策略。"""

    group_id: str
    sender_id: str
    cleaned_text: str
    frame: ParsedFrame | None
    sender_rank: int | None
    known_bot: bool
    newly_known: bool
    quiet: bool
    ack_pending: bool
    human_reset: bool
    ttl_reset: bool
    transitions: tuple[QuietTransition, ...]


@dataclass(frozen=True)
class OutgoingPlan:
    """一条待发送正常回复的附帧计划；发送成功后用 commit_outgoing 记账。"""

    role: OutgoingRole
    group_id: str
    peer_id: str
    frame: str
    suffix: str
    local_rank: int
    rank_bits: int
    epoch: int


@dataclass
class _PeerState:
    auto_reply_count: int = 0
    last_auto_reply_at: float | None = None
    broadcast_attempts: int = 0
    awaiting_ack: bool = False
    quiet: bool = False
    quiet_started_at: float | None = None
    quiet_reason: str | None = None
    ack_pending: bool = False


@dataclass
class _GroupState:
    human_streak: int = 0
    epoch: int = 0
    peers: dict[str, _PeerState] = field(default_factory=dict)


class BRPCore:
    """BRP/1 协议状态机（每个 bot 实例一个）。

    - 只做协议状态：rank 帧验证、N/重试、活跃窗口、human reset、TTL、
      quiet 状态与单一 quiet 钩子。
    - 不生成消息、不吞消息、不注入 prompt；quiet 的外围策略由适配器决定。
    - 接收 roster 由调用方提供；core 不进行平台 I/O。
    """

    def __init__(
        self,
        self_id: str,
        config: BRPConfig | None = None,
        quiet_hook: Callable[[QuietTransition], None] | None = None,
        known_bots: Iterable[str | int] | None = None,
    ) -> None:
        self.self_id = str(self_id).strip()
        if not self.self_id:
            raise ValueError("self_id 不能为空")
        self.config = config or BRPConfig()
        self._quiet_hook = quiet_hook
        self._lock = threading.RLock()
        self._groups: dict[str, _GroupState] = {}
        self._known_bots: set[str] = set()
        for bot in known_bots or ():
            value = str(bot).strip()
            if value:
                self._known_bots.add(value)

    # ------------------------------------------------------------------
    # 内部状态辅助
    # ------------------------------------------------------------------
    def _group(self, group_id: str) -> _GroupState:
        return self._groups.setdefault(group_id, _GroupState())

    def _peer(self, group_id: str, peer_id: str) -> _PeerState:
        return self._group(group_id).peers.setdefault(peer_id, _PeerState())

    def _emit(self, transitions: list[QuietTransition]) -> None:
        if self._quiet_hook is None:
            return
        for transition in transitions:
            try:
                self._quiet_hook(transition)
            except Exception:
                # 状态已提交；钩子异常不得破坏状态机或阻止后续通知。
                _LOGGER.exception(
                    "quiet_hook 调用失败（group=%s peer=%s active=%s reason=%s）",
                    transition.group_id,
                    transition.peer_id,
                    transition.active,
                    transition.reason,
                )

    def _is_recent(self, state: _PeerState, now: float) -> bool:
        if state.last_auto_reply_at is None:
            return False
        delta = now - state.last_auto_reply_at
        return 0 <= delta <= self.config.peer_recent_seconds

    def _reset_group_locked(
        self,
        group_id: str,
        reason: str,
        now: float,
        transitions: list[QuietTransition],
    ) -> bool:
        group = self._groups.get(group_id)
        if group is None:
            return False
        for peer in sorted(group.peers):
            state = group.peers[peer]
            if state.quiet:
                transitions.append(
                    QuietTransition(
                        group_id=group_id,
                        peer_id=peer,
                        active=False,
                        reason=reason,
                        ack_pending=False,
                        now=now,
                    )
                )
        for state in group.peers.values():
            state.auto_reply_count = 0
            state.broadcast_attempts = 0
            state.awaiting_ack = False
            state.quiet = False
            state.quiet_started_at = None
            state.quiet_reason = None
            state.ack_pending = False
            # last_auto_reply_at 保留：它是是否“正在自动回复循环”的独立活跃窗口，
            # 与 N 计数/epoch 重置无关。
        group.human_streak = 0
        group.epoch += 1
        return True

    def _expire_locked(self, now: float, transitions: list[QuietTransition]) -> bool:
        reset = False
        for group_id, group in list(self._groups.items()):
            if any(
                state.quiet
                and state.quiet_started_at is not None
                and now - state.quiet_started_at >= self.config.quiet_ttl_seconds
                for state in group.peers.values()
            ):
                if self._reset_group_locked(group_id, "ttl", now, transitions):
                    reset = True
        return reset

    def _role_locked(self, group_id: str, peer_id: str) -> OutgoingRole | None:
        group = self._groups.get(group_id)
        if group is None:
            return None
        state = group.peers.get(peer_id)
        if state is None:
            return None
        if state.quiet:
            return OutgoingRole.ACK if state.ack_pending else None
        if state.awaiting_ack:
            if state.broadcast_attempts < 1 + self.config.retry_count:
                return OutgoingRole.RETRY
            return None
        if state.broadcast_attempts == 0 and state.auto_reply_count >= self.config.n_rounds:
            return OutgoingRole.INITIAL
        return None

    # ------------------------------------------------------------------
    # 入站
    # ------------------------------------------------------------------
    def handle_incoming(
        self,
        group_id: str,
        sender_id: str,
        text: str,
        roster: Roster | None,
        now: float,
    ) -> IncomingResult:
        """处理一条群进入消息（调用方负责忽略 quote/forward 与自身消息）。

        - 返回 ``cleaned_text``：仅在帧验证通过时去掉“一个空格 + 整段帧”。
        - 调用方决定是否用其替换 LLM 输入；core 不吞消息。
        - 如果 roster 为 None 或无法定位 sender rank，则不能验证帧。
        """

        group_id = str(group_id)
        sender_id = str(sender_id).strip()
        if not isinstance(text, str):
            text = ""
        now = float(now)

        with self._lock:
            transitions: list[QuietTransition] = []
            self._expire_locked(now, transitions)
            ttl_reset = any(
                t.group_id == group_id and t.reason == "ttl" for t in transitions
            )

            if not sender_id or sender_id == self.self_id:
                result = IncomingResult(
                    group_id=group_id,
                    sender_id=sender_id,
                    cleaned_text=text,
                    frame=None,
                    sender_rank=None,
                    known_bot=sender_id in self._known_bots,
                    newly_known=False,
                    quiet=False,
                    ack_pending=False,
                    human_reset=False,
                    ttl_reset=ttl_reset,
                    transitions=tuple(transitions),
                )
                self._emit(transitions)
                return result

            sender_rank = roster.rank_of(sender_id) if roster is not None else None
            frame: ParsedFrame | None = None
            if roster is not None and sender_rank is not None:
                frame = decode_frame(
                    text,
                    sender_rank,
                    version=self.config.version,
                    min_rank_bits=self.config.min_rank_bits,
                )
            cleaned_text = frame.cleaned_text if frame is not None else text
            newly_known = False
            human_reset = False

            group = self._group(group_id)
            if frame is not None:
                if sender_id not in self._known_bots:
                    self._known_bots.add(sender_id)
                    newly_known = True
                # 合法广播来自可识别的 bot：打断人类连击。
                group.human_streak = 0
                peer = group.peers.get(sender_id)
                # A 侧：只要本地已经广播并等待 ACK，就应接受对方的广播，即使
                # 对方回复慢于 T；B 侧：最近 T 内自动回复过才视作循环。
                eligible = bool(peer) and (
                    self._is_recent(peer, now) or peer.awaiting_ack
                )
                if eligible:
                    assert peer is not None
                    if not peer.quiet:
                        peer.quiet = True
                        peer.quiet_started_at = now
                        peer.quiet_reason = "peer_broadcast"
                        peer.ack_pending = peer.broadcast_attempts == 0
                        # 握手已结束（收到对方广播），不再是“等待 ACK”状态。
                        peer.awaiting_ack = False
                        group.human_streak = 0
                        transitions.append(
                            QuietTransition(
                                group_id=group_id,
                                peer_id=sender_id,
                                active=True,
                                reason="peer_broadcast",
                                ack_pending=peer.ack_pending,
                                now=now,
                            )
                        )
                    elif not peer.ack_pending and peer.broadcast_attempts == 0:
                        # 已 quiet 且尚未广播过：保持 ACK 待发（例如重试到达）。
                        peer.ack_pending = True
            else:
                if sender_id in self._known_bots:
                    group.human_streak = 0
                else:
                    group.human_streak += 1
                    if group.human_streak >= self.config.human_streak_threshold:
                        self._reset_group_locked(group_id, "human_reset", now, transitions)
                        human_reset = True

            state = group.peers.get(sender_id)
            result = IncomingResult(
                group_id=group_id,
                sender_id=sender_id,
                cleaned_text=cleaned_text,
                frame=frame,
                sender_rank=sender_rank,
                known_bot=sender_id in self._known_bots,
                newly_known=newly_known,
                quiet=bool(state and state.quiet),
                ack_pending=bool(state and state.ack_pending),
                human_reset=human_reset,
                ttl_reset=ttl_reset,
                transitions=tuple(transitions),
            )
            self._emit(transitions)
            return result

    # ------------------------------------------------------------------
    # 出站
    # ------------------------------------------------------------------
    def outgoing_intent(
        self,
        group_id: str,
        peer_id: str,
        now: float,
    ) -> OutgoingRole | None:
        """当前这条正常回复应附带的帧类型；无则 None。

        会先处理 TTL 到期。只读状态，不改计数；发送成功后调用 commit。
        """

        group_id = str(group_id)
        peer_id = str(peer_id).strip()
        now = float(now)
        with self._lock:
            transitions: list[QuietTransition] = []
            self._expire_locked(now, transitions)
            self._emit(transitions)
            return self._role_locked(group_id, peer_id)

    def plan_outgoing(
        self,
        group_id: str,
        peer_id: str,
        now: float,
        roster: Roster,
        *,
        has_visible_text: bool = True,
    ) -> OutgoingPlan | None:
        """为当前正常回复生成附帧计划。

        - INITIAL/RETRY 必须附着在可见正文上；``has_visible_text=False`` 时返回
          None（该次不计 attempts，下一次可视回复仍会尝试）。
        - ACK 也可以返回计划（调用方负责在无可见正文时补极短可见 ACK）。
        - 无法在 roster 中定位自身 rank 时抛 RosterError。
        """

        group_id = str(group_id)
        peer_id = str(peer_id).strip()
        now = float(now)
        with self._lock:
            transitions: list[QuietTransition] = []
            self._expire_locked(now, transitions)
            self._emit(transitions)
            role = self._role_locked(group_id, peer_id)
            if role is None:
                return None
            if role in (OutgoingRole.INITIAL, OutgoingRole.RETRY) and not has_visible_text:
                return None
            if roster is None:
                raise RosterError("生成帧需要当前群 roster")
            local_rank = roster.rank_of(self.self_id)
            if local_rank is None:
                raise RosterError(
                    f"本 bot {self.self_id!r} 不在当前群 roster 中，无法生成 rank 帧"
                )
            frame = encode_frame(
                local_rank,
                version=self.config.version,
                min_rank_bits=self.config.min_rank_bits,
            )
            group = self._groups.get(group_id)
            return OutgoingPlan(
                role=role,
                group_id=group_id,
                peer_id=peer_id,
                frame=frame,
                suffix=" " + frame,
                local_rank=local_rank,
                rank_bits=rank_bits_for_rank(local_rank, self.config.min_rank_bits),
                epoch=group.epoch if group else 0,
            )

    def commit_outgoing(self, plan: OutgoingPlan, now: float) -> bool:
        """发送成功后提交计划；状态/epoch 已变化时返回 False 且不改状态。"""

        now = float(now)
        with self._lock:
            group = self._groups.get(plan.group_id)
            if group is None or group.epoch != plan.epoch:
                return False
            state = group.peers.get(plan.peer_id)
            if state is None:
                return False
            if plan.role == OutgoingRole.ACK:
                if not (state.quiet and state.ack_pending):
                    return False
                state.ack_pending = False
                state.broadcast_attempts = max(state.broadcast_attempts, 1)
                state.awaiting_ack = False
                state.last_auto_reply_at = now
                state.auto_reply_count += 1
                return True
            if plan.role == OutgoingRole.INITIAL:
                if state.quiet or state.awaiting_ack or state.broadcast_attempts != 0:
                    return False
                if state.auto_reply_count < self.config.n_rounds:
                    return False
                state.broadcast_attempts = 1
                state.awaiting_ack = True
                state.last_auto_reply_at = now
                state.auto_reply_count += 1
                return True
            if plan.role == OutgoingRole.RETRY:
                if state.quiet or not state.awaiting_ack:
                    return False
                if state.broadcast_attempts < 1:
                    return False
                if state.broadcast_attempts >= 1 + self.config.retry_count:
                    return False
                state.broadcast_attempts += 1
                state.last_auto_reply_at = now
                state.auto_reply_count += 1
                return True
            return False

    def note_auto_reply(self, group_id: str, peer_id: str, now: float) -> bool:
        """记录一条未附帧的正常可见自动回复。

        用于累计 N、最近自动回复窗口，以及重试预算内但这次未附帧的情形。
        quiet 中的回复不计入循环计数。返回是否计数。
        """

        group_id = str(group_id)
        peer_id = str(peer_id).strip()
        now = float(now)
        with self._lock:
            transitions: list[QuietTransition] = []
            self._expire_locked(now, transitions)
            self._emit(transitions)
            state = self._peer(group_id, peer_id)
            if state.quiet:
                return False
            state.auto_reply_count += 1
            state.last_auto_reply_at = now
            return True

    # ------------------------------------------------------------------
    # TTL / 查询 / known-bots
    # ------------------------------------------------------------------
    def tick(self, now: float) -> tuple[QuietTransition, ...]:
        """处理 TTL 到期；返回本次产生的 quiet 退出事件。"""

        now = float(now)
        with self._lock:
            transitions: list[QuietTransition] = []
            self._expire_locked(now, transitions)
            self._emit(transitions)
            return tuple(transitions)

    def is_quiet(self, group_id: str, peer_id: str) -> bool:
        group = self._groups.get(str(group_id))
        state = group.peers.get(str(peer_id).strip()) if group else None
        return bool(state and state.quiet)

    def pending_ack(self, group_id: str, peer_id: str) -> bool:
        group = self._groups.get(str(group_id))
        state = group.peers.get(str(peer_id).strip()) if group else None
        return bool(state and state.ack_pending)

    def is_awaiting_ack(self, group_id: str, peer_id: str) -> bool:
        group = self._groups.get(str(group_id))
        state = group.peers.get(str(peer_id).strip()) if group else None
        return bool(state and state.awaiting_ack)

    def auto_reply_count(self, group_id: str, peer_id: str) -> int:
        group = self._groups.get(str(group_id))
        state = group.peers.get(str(peer_id).strip()) if group else None
        return state.auto_reply_count if state else 0

    def broadcast_attempts(self, group_id: str, peer_id: str) -> int:
        group = self._groups.get(str(group_id))
        state = group.peers.get(str(peer_id).strip()) if group else None
        return state.broadcast_attempts if state else 0

    @property
    def known_bots(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._known_bots)

    def is_known_bot(self, sender_id: str | int) -> bool:
        with self._lock:
            return str(sender_id).strip() in self._known_bots

    def add_known_bot(self, sender_id: str | int) -> bool:
        value = str(sender_id).strip()
        if not value:
            return False
        with self._lock:
            if value in self._known_bots:
                return False
            self._known_bots.add(value)
            return True

    def remove_known_bot(self, sender_id: str | int) -> bool:
        with self._lock:
            value = str(sender_id).strip()
            if value not in self._known_bots:
                return False
            self._known_bots.remove(value)
            return True

    def set_known_bots(self, sender_ids: Iterable[str | int]) -> None:
        values = {str(item).strip() for item in sender_ids if str(item).strip()}
        with self._lock:
            self._known_bots = values

    def peer_snapshot(self, group_id: str, peer_id: str) -> dict[str, Any]:
        """诊断/测试用公开状态快照（只读拷贝）。"""

        with self._lock:
            group = self._groups.get(str(group_id))
            state = group.peers.get(str(peer_id).strip()) if group else None
            if state is None:
                return {}
            return {
                "auto_reply_count": state.auto_reply_count,
                "last_auto_reply_at": state.last_auto_reply_at,
                "broadcast_attempts": state.broadcast_attempts,
                "awaiting_ack": state.awaiting_ack,
                "quiet": state.quiet,
                "quiet_started_at": state.quiet_started_at,
                "quiet_reason": state.quiet_reason,
                "ack_pending": state.ack_pending,
            }

    def group_snapshot(self, group_id: str) -> dict[str, Any]:
        with self._lock:
            group = self._groups.get(str(group_id))
            if group is None:
                return {}
            return {
                "human_streak": group.human_streak,
                "epoch": group.epoch,
                "peers": sorted(group.peers),
            }
