"""BRP/1 AstrBot 4.27.5 适配插件（aiocqhttp 群聊）。

设计：本文件是薄适配器，只负责 AstrBot 钩子、群名单拉取、事件 extras、
帧的剥离/附加、直接发送与错误隔离；协议状态全部在 ``brp_core``，
纯策略（配置容错、known-bots 存储、动作选择、文本/提示构造）在
``brp_astrbot.policy``。

钩子一览（均为 aiocqhttp 群聊场景）：
- ``on_group_message``（AdapterMessageEvent，priority=100000，早于其他事件处理器）：
  在 LLM 之前调用 ``core.handle_incoming``，校验并剥离合法帧；按策略
  ALLOW / SUPPRESS / GRACE_ACK / DIRECT_ACK。
- ``on_llm_request``（priority=-100000，晚于其他 LLM 请求钩子）：
  只对本次 GRACE_ACK 事件追加收尾 system 提示（不泄露隐藏协议）。
- ``on_decorating_result``（priority=-100000，最后装饰结果，保证帧在末尾）：
  只对 ``is_llm_result()`` 的结果，按 ``core.outgoing_intent`` 计划并附加
  INITIAL / RETRY / ACK 帧（ACK 无可见文本时补短可见文本）。
- ``after_message_sent``（priority=100000，先于其他 after 钩子）：
  按本轮记录的计划 commit，或对无帧的正常可见 LLM 回复调用 ``note_auto_reply``。

已知平台事实（AstrBot 4.27.5，容器源码核对）：
- aiocqhttp 入站对每个顶层 text 段执行 ``.strip()``，普通空白会被吃、零宽保留；
  因此出站帧必须与可见文本共处同一 ``Plain``：文本链末是 Plain 时直接追加；末尾是
  不贡献 ``message_str`` 的组件（图/表情/文件/语音/视频/引用/转发）时，把后缀追加到
  最后一个含可见文本的 Plain 尾部（帧后组件不进 ``message_str``）；末尾是
  At/AtAll/Markdown 等文本型组件时才退回链尾 ``Plain(suffix)``。
- ``on_decorating_result`` 只在 result 存在且 chain 非空时调用；LLM 空回复/失败
  不会进入本钩子，after 钩子中也不会看到本插件标记，因此不会 commit 或计 N。
- RespondStage 即使发送失败也会调用 after_message_sent；本适配器用
  ``event._has_send_oper`` 做尽力判断（私有字段，缺失时按已发送处理）。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Plain
from astrbot.api.star import Context, Star, StarTools, register

from .brp_astrbot.policy import (
    SYSTEM_NOTE_SEPARATOR,
    IncomingAction,
    KnownBotStore,
    build_ack_text,
    build_system_note,
    choose_incoming_action,
    load_adapter_settings,
    resolve_known_bots_path,
)
from .brp_core import (
    BRPCore,
    OutgoingRole,
    QuietTransition,
    Roster,
    RosterError,
    has_frame_candidate,
    has_visible_text,
)

PLUGIN_NAME = "astrbot_plugin_brp"
PLATFORM_NAME_AIOCQHTTP = "aiocqhttp"

#: 事件 extras 键（同一入站事件在管线各阶段共享 extras）。
_EXTRA_GRACE = "brp_grace"
_EXTRA_OUTGOING = "brp_outgoing"

#: 入站处理器优先级：高于常规插件，确保先剥离帧/静默再轮到其他处理器与 LLM。
_PRIORITY_INCOMING = 100000
#: 出站装饰最低优先级：最后执行，保证帧加在其他插件装饰之后、整条结果链末尾。
_PRIORITY_DECORATE = -100000
#: LLM 请求钩子最低优先级：最后追加收尾提示。
_PRIORITY_LLM_REQUEST = -100000
#: after 钩子最高优先级：尽早提交/计数，避免被其他 after 钩子 stop 掉。
_PRIORITY_AFTER = 100000

#: 仅在诊断/日志中保留最近若干次 quiet 进入/退出事件。
_QUIET_TRANSITION_HISTORY = 32

#: 结果链末尾非 Plain 时，判定“不向 aiocqhttp 入站 message_str 贡献文本”的组件类名
#: （图/表情/文件/语音/视频/引用/转发/戳一戳）。Plain、At、AtAll、Markdown 等文本型
#: 组件不在此列；未知类型一律保守视为可能贡献文本。
_SILENT_TRAILING_COMPONENT_NAMES = frozenset(
    {
        "Image",
        "Face",
        "Record",
        "Video",
        "File",
        "Reply",
        "Node",
        "Nodes",
        "Poke",
    },
)


@register(
    "astrbot_plugin_brp",
    "Yue-bin",
    "BRP/1：QQ 群 bot 隐蔽握手与防循环",
    "1.0.0",
)
class BRPPlugin(Star):
    """BRP/1 协议（QQ 群 bot 隐蔽握手与防循环）AstrBot 适配插件。"""

    def __init__(
        self,
        context: Context,
        config: AstrBotConfig | None = None,
    ) -> None:
        super().__init__(context, config)
        raw_config: dict[str, Any] = dict(config) if isinstance(config, dict) else {}
        self.settings = load_adapter_settings(raw_config, warn=self._warn_config)
        self.enabled = self.settings.enabled
        self.brp_config = self.settings.brp
        self.ack_fallback_text = self.settings.ack_fallback_text
        self.grace_system_prompt = self.settings.grace_system_prompt

        # 多 aiocqhttp 账号时按 self_id 隔离协议状态；单账号即一个 core。
        self._cores: dict[str, BRPCore] = {}
        self.known_bot_store: KnownBotStore | None = None
        self.store_path: Path | None = None
        if self.enabled:
            self._init_known_bots()
        else:
            logger.info("BRP/1 适配已禁用（enabled=false），所有钩子将直接返回")

    # ------------------------------------------------------------------
    # 初始化辅助
    # ------------------------------------------------------------------
    def _warn_config(self, message: str) -> None:
        try:
            logger.warning("BRP 配置: %s", message)
        except Exception:
            pass

    @staticmethod
    def _store_error(message: str) -> None:
        try:
            logger.error("%s", message)
        except Exception:
            pass

    def _resolve_data_dir(self) -> Path:
        """解析插件数据目录：优先 StarTools.get_data_dir，失败则回退。"""

        try:
            return Path(StarTools.get_data_dir(PLUGIN_NAME))
        except Exception:
            logger.warning(
                "BRP 通过 StarTools.get_data_dir 解析数据目录失败，回退到 get_astrbot_data_path()",
                exc_info=True,
            )
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path

            fallback = Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN_NAME
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
        except Exception:
            logger.warning(
                "BRP 解析 AstrBot 数据目录失败，回退到当前工作目录",
                exc_info=True,
            )
            return Path.cwd() / "plugin_data" / PLUGIN_NAME

    def _init_known_bots(self) -> None:
        try:
            data_dir = self._resolve_data_dir()
            self.store_path = resolve_known_bots_path(
                self.settings.known_bots_file,
                data_dir,
            )
            self.known_bot_store = KnownBotStore(
                self.store_path,
                on_error=self._store_error,
            )
            logger.info(
                "BRP known-bots 文件: %s（已加载 %d 个已知 bot）",
                self.store_path,
                len(self.known_bot_store),
            )
        except Exception:
            logger.exception("BRP 初始化 known-bots 存储失败；将仅使用内存已知名单")
            self.known_bot_store = None

    # ------------------------------------------------------------------
    # core / known-bots 同步
    # ------------------------------------------------------------------
    def _make_quiet_hook(self, self_id: str):
        def _hook(transition: QuietTransition) -> None:
            self._on_quiet_transition(self_id, transition)

        return _hook

    def _on_quiet_transition(
        self,
        self_id: str,
        transition: QuietTransition,
    ) -> None:
        """core 的单一 quiet 钩子：只记录/日志，不吞消息、不做 I/O，且绝不抛异常。"""

        try:
            if transition.active:
                logger.info(
                    "BRP quiet 进入: self=%s group=%s peer=%s reason=%s ack_pending=%s",
                    self_id,
                    transition.group_id,
                    transition.peer_id,
                    transition.reason,
                    transition.ack_pending,
                )
            else:
                logger.info(
                    "BRP quiet 退出: self=%s group=%s peer=%s reason=%s timeout_reset/ttl=%s",
                    self_id,
                    transition.group_id,
                    transition.peer_id,
                    transition.reason,
                    transition.reason == "ttl",
                )
        except Exception:
            try:
                logger.exception("BRP quiet 钩子记录失败")
            except Exception:
                pass

    def _get_core(self, self_id: str) -> BRPCore | None:
        """按 bot 自身账号取（或懒创建）core；创建时载入 known-bots。"""

        value = str(self_id or "").strip()
        if not value:
            return None
        core = self._cores.get(value)
        if core is not None:
            return core
        known = (
            self.known_bot_store.list()
            if self.known_bot_store is not None
            else ()
        )
        try:
            core = BRPCore(
                value,
                config=self.brp_config,
                quiet_hook=self._make_quiet_hook(value),
                known_bots=known,
            )
        except Exception:
            logger.exception("BRP 创建 core 失败（self_id=%s）", value)
            return None
        self._cores[value] = core
        logger.info("BRP core 已初始化: self=%s known_bots=%d", value, len(known))
        return core

    def _broadcast_known_bots(self, bots: list[str]) -> None:
        """把 known-bots 快照同步到所有已创建的 core。"""

        for core in list(self._cores.values()):
            try:
                core.set_known_bots(bots)
            except Exception:
                logger.exception("BRP 同步 known-bots 到 core 失败")

    def _sync_known_bots(self) -> None:
        """每次处理入站前检查 known-bots 文件 mtime；变化则重载并同步所有 core。"""

        store = self.known_bot_store
        if store is None:
            return
        try:
            changed = store.reload_if_changed()
        except Exception:
            logger.exception("BRP 检查 known-bots 文件变化失败")
            return
        if not changed:
            return
        bots = store.list()
        logger.info("BRP known-bots 文件已变化，重载 %d 个已知 bot", len(bots))
        self._broadcast_known_bots(bots)

    def _persist_known_bot(self, bot_id: str) -> None:
        """core 报告 newly_known 时写入/保存 known-bots，并同步所有 core。"""

        store = self.known_bot_store
        if store is None:
            return
        try:
            added = store.add(bot_id)
            if added or store.dirty:
                if not store.save():
                    logger.error("BRP 保存新已知 bot 失败：%s", bot_id)
            self._broadcast_known_bots(store.list())
        except Exception:
            logger.exception("BRP 持久化已知 bot 失败：%s", bot_id)

    # ------------------------------------------------------------------
    # 平台小工具
    # ------------------------------------------------------------------
    @staticmethod
    def _is_target_event(event: AstrMessageEvent) -> bool:
        """仅处理 aiocqhttp 群聊事件。"""

        try:
            if event.get_platform_name() != PLATFORM_NAME_AIOCQHTTP:
                return False
            return bool(str(event.get_group_id() or "").strip())
        except Exception:
            return False

    @staticmethod
    def _is_llm_result(result: Any) -> bool:
        try:
            return bool(result.is_llm_result())
        except Exception:
            return False

    @staticmethod
    def _result_has_visible_text(result: Any) -> bool:
        """结果链顶层 Plain 中是否至少有一个真正可见字符。"""

        chain = getattr(result, "chain", None) or []
        for comp in chain:
            if isinstance(comp, Plain):
                try:
                    text = getattr(comp, "text", "") or ""
                except Exception:
                    text = ""
                if has_visible_text(text):
                    return True
        return False

    async def _fetch_roster(self, event: AstrMessageEvent) -> Roster | None:
        """实时拉取群成员并构造 Roster；任何失败返回 None（不抛到管线）。"""

        try:
            group = await event.get_group()
        except Exception:
            logger.warning("BRP 拉取群成员失败（get_group 异常）", exc_info=True)
            return None
        if group is None:
            logger.warning("BRP 拉取群成员失败（get_group 返回 None）")
            return None
        members = getattr(group, "members", None)
        if not members:
            logger.warning("BRP 拉取群成员失败（成员列表为空）")
            return None
        try:
            roster = Roster([getattr(member, "user_id", "") for member in members])
        except Exception:
            logger.warning("BRP 构建 Roster 失败", exc_info=True)
            return None
        if len(roster) == 0:
            logger.warning("BRP 拉取群成员失败（无可用的成员 ID）")
            return None
        return roster

    async def _is_llm_available(self, event: AstrMessageEvent) -> bool:
        """判断当前事件是否大概率能走默认 LLM 回复。

        AstrBot ProcessStage 是否真正调用 LLM 由 ``not event._has_send_oper and
        event.is_at_or_wake_command and not event.call_llm`` 且存在可用 chat
        provider 决定。调用方已按 ``is_at_or_wake_command and not call_llm``
        计算 ``woken``（近似唤醒条件）；这里再检查 ``provider_settings.enable``、
        会话级 LLM 开关（AstrBot SessionServiceManager）与当前会话是否有可用
        provider。运行时请求报错/空回复无法在请求前预知；检查本身失败时回退为
        “可用”，由 ProcessStage 最终决定；GRACE_ACK 若最终没有产生结果则不
        commit，对端重试会再次进入策略判断，TTL 兜底。
        """

        try:
            config = self.context.get_config()
            provider_settings = (
                config.get("provider_settings", {}) if config is not None else {}
            )
            if isinstance(provider_settings, dict) and not bool(
                provider_settings.get("enable", True),
            ):
                return False
        except Exception:
            logger.warning(
                "BRP 读取 provider_settings.enable 失败，按 LLM 可用处理",
                exc_info=True,
            )
        # 会话级 LLM 开关：AstrBot ProcessStage 会跳过该会话的默认 LLM。
        try:
            from astrbot.core.star.session_llm_manager import SessionServiceManager
        except Exception:
            SessionServiceManager = None  # type: ignore[assignment]
        if SessionServiceManager is not None:
            try:
                if not await SessionServiceManager.should_process_llm_request(event):
                    return False
            except Exception:
                logger.warning(
                    "BRP 检查会话级 LLM 开关失败，按 LLM 可用处理",
                    exc_info=True,
                )
        try:
            getter = getattr(self.context, "get_using_provider_async", None)
            if callable(getter):
                # unified_msg_origin 可省略（None 表示默认配置），兼容简化事件对象。
                umo = getattr(event, "unified_msg_origin", None)
                provider = await getter(umo)
                return provider is not None
        except Exception:
            logger.warning(
                "BRP 检查当前 LLM Provider 失败，按 LLM 可用处理",
                exc_info=True,
            )
        return True

    @staticmethod
    def _strip_incoming_frame(
        event: AstrMessageEvent,
        cleaned_text: str,
        frame: str,
    ) -> None:
        """合法帧：同步清理 event.message_str / message_obj.message_str / 顶层 Plain。

        - 只处理顶层 Plain，不触碰 Reply 内部引用内容。
        - 顶层 Plain 的定位与修改是原子的：找不到完整后缀时不改动任何 Plain。
        """

        try:
            event.message_str = cleaned_text
        except Exception:
            logger.warning("BRP 无法更新 event.message_str", exc_info=True)
        message_obj = getattr(event, "message_obj", None)
        if message_obj is not None:
            try:
                message_obj.message_str = cleaned_text
            except Exception:
                logger.warning("BRP 无法同步 message_obj.message_str", exc_info=True)

        try:
            messages = event.get_messages() or []
        except Exception:
            logger.warning("BRP 无法读取顶层消息组件", exc_info=True)
            return

        suffix = " " + frame
        remaining: str | None = suffix
        edits: list[tuple[Any, str]] = []
        for comp in reversed(messages):
            if not remaining:
                break
            if not isinstance(comp, Plain):
                continue
            text = getattr(comp, "text", "") or ""
            if not text:
                continue
            if text.endswith(remaining):
                edits.append((comp, text[: len(text) - len(remaining)]))
                remaining = ""
                break
            if remaining.endswith(text):
                edits.append((comp, ""))
                remaining = remaining[: len(remaining) - len(text)]
                continue
            edits = []
            remaining = None
            break

        if not remaining and edits is not None:
            for comp, new_text in edits:
                try:
                    comp.text = new_text
                except Exception:
                    logger.warning("BRP 无法更新顶层 Plain.text", exc_info=True)
            return
        logger.debug("BRP 顶层 Plain 中未找到完整帧后缀，仅更新 message_str")

    # ------------------------------------------------------------------
    # 入站钩子
    # ------------------------------------------------------------------
    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE,
        priority=_PRIORITY_INCOMING,
    )
    async def on_group_message(self, event: AstrMessageEvent) -> None:
        """入站预处理：校验/剥离帧、known-bots、quiet 策略分流（在 LLM 之前）。"""

        if not self.enabled:
            return
        group_id = ""
        sender_id = ""
        self_id = ""
        try:
            if not self._is_target_event(event):
                return
            group_id = str(event.get_group_id() or "").strip()
            sender_id = str(event.get_sender_id() or "").strip()
            self_id = str(event.get_self_id() or "").strip()
            if not group_id or not sender_id:
                return
            if self_id and sender_id == self_id:
                # 自身消息不参与协议计数/校验。
                return
            if not self_id:
                logger.warning("BRP 无法获取 self_id，跳过入站协议处理")
                return

            # 1) 重载手动修改过的 known-bots；2) 取 core。
            self._sync_known_bots()
            core = self._get_core(self_id)
            if core is None:
                return

            text = event.message_str if isinstance(event.message_str, str) else ""
            # 只有具备候选帧结构时才拉 roster；无候选不验证帧（原样保留）。
            roster = (
                await self._fetch_roster(event)
                if has_frame_candidate(text)
                else None
            )
            now = time.time()
            result = core.handle_incoming(group_id, sender_id, text, roster, now)

            if result.newly_known:
                logger.info(
                    "BRP 记录新已知 bot: self=%s group=%s sender=%s",
                    self_id,
                    group_id,
                    sender_id,
                )
                self._persist_known_bot(result.sender_id)

            # 仅合法帧才剥离“一个空格 + 整段帧”；无效/伪造帧原样保留。
            if result.frame is not None:
                self._strip_incoming_frame(event, result.cleaned_text, result.frame.frame)
                logger.info(
                    "BRP 收到合法广播: self=%s group=%s sender=%s rank=%s quiet=%s ack_pending=%s",
                    self_id,
                    group_id,
                    sender_id,
                    result.frame.rank,
                    result.quiet,
                    result.ack_pending,
                )

            if result.human_reset:
                logger.info(
                    "BRP human reset 触发: self=%s group=%s sender=%s",
                    self_id,
                    group_id,
                    sender_id,
                )
            if result.ttl_reset:
                logger.info(
                    "BRP quiet TTL 到期触发重置: self=%s group=%s",
                    self_id,
                    group_id,
                )

            # 近似唤醒条件：@/唤醒词/引用 bot 等，且未被要求禁止默认 LLM。
            woken = bool(getattr(event, "is_at_or_wake_command", False)) and not bool(
                getattr(event, "call_llm", False),
            )
            llm_available = False
            if result.quiet and result.ack_pending and woken:
                llm_available = await self._is_llm_available(event)
            action = choose_incoming_action(
                quiet=result.quiet,
                ack_pending=result.ack_pending,
                woken=woken,
                llm_available=llm_available,
            )

            if action is IncomingAction.SUPPRESS:
                logger.info(
                    "BRP quiet 硬静默: self=%s group=%s peer=%s ack_pending=%s",
                    self_id,
                    group_id,
                    sender_id,
                    result.ack_pending,
                )
                event.stop_event()
                return

            if action is IncomingAction.GRACE_ACK:
                event.set_extra(
                    _EXTRA_GRACE,
                    {
                        "self_id": self_id,
                        "group_id": group_id,
                        "peer_id": sender_id,
                        "created_at": now,
                        "injected": False,
                    },
                )
                logger.info(
                    "BRP quiet grace ACK: self=%s group=%s peer=%s（放行本轮 LLM 自然收尾并附 ACK）",
                    self_id,
                    group_id,
                    sender_id,
                )
                return

            if action is IncomingAction.DIRECT_ACK:
                await self._send_direct_ack(event, core, group_id, sender_id)
                return

            # ALLOW：正常放行（非 quiet），出站由 decorating/after 处理。
        except Exception:
            logger.exception(
                "BRP 入站处理异常（self=%s group=%s sender=%s）",
                self_id,
                group_id,
                sender_id,
            )
            # 失败安全：仅当该 peer 当前确实处于 quiet 时硬静默，避免闭环；
            # 非 quiet 时放行，绝不让 BRP 破坏正常聊天。
            try:
                if self._is_target_event(event) and group_id and sender_id:
                    for core in list(self._cores.values()):
                        if core.is_quiet(group_id, sender_id):
                            event.stop_event()
                            break
            except Exception:
                pass

    async def _send_direct_ack(
        self,
        event: AstrMessageEvent,
        core: BRPCore,
        group_id: str,
        peer_id: str,
    ) -> None:
        """quiet+待发 ACK 但未唤醒/LLM 不可用：直接发“短文本 + ACK 帧”并 stop。"""

        try:
            roster = await self._fetch_roster(event)
            if roster is None:
                logger.warning(
                    "BRP 直接 ACK 放弃：无法获取群名单 self=%s group=%s peer=%s（ACK 保持 pending）",
                    core.self_id,
                    group_id,
                    peer_id,
                )
                event.stop_event()
                return

            try:
                plan = core.plan_outgoing(
                    group_id,
                    peer_id,
                    time.time(),
                    roster,
                    has_visible_text=True,
                )
            except RosterError as exc:
                logger.warning(
                    "BRP 直接 ACK 放弃：%s（self=%s group=%s peer=%s，ACK 保持 pending）",
                    exc,
                    core.self_id,
                    group_id,
                    peer_id,
                )
                event.stop_event()
                return
            except Exception:
                logger.exception("BRP 直接 ACK 生成计划异常")
                event.stop_event()
                return

            if plan is None or plan.role is not OutgoingRole.ACK:
                logger.warning(
                    "BRP 直接 ACK 放弃：计划为空或角色非 ACK（role=%s，self=%s group=%s peer=%s）",
                    getattr(plan, "role", None),
                    core.self_id,
                    group_id,
                    peer_id,
                )
                event.stop_event()
                return

            text = build_ack_text(self.ack_fallback_text, plan.suffix)
            try:
                await event.send(MessageChain([Plain(text)]))
            except Exception:
                logger.exception(
                    "BRP 直接 ACK 发送失败，不提交（ACK 保持 pending，self=%s group=%s peer=%s）",
                    core.self_id,
                    group_id,
                    peer_id,
                )
                event.stop_event()
                return

            try:
                committed = core.commit_outgoing(plan, time.time())
            except Exception:
                logger.exception("BRP 直接 ACK 发送后提交异常")
                committed = False
            if committed:
                logger.info(
                    "BRP 直接 ACK 已发送并提交: self=%s group=%s peer=%s",
                    core.self_id,
                    group_id,
                    peer_id,
                )
            else:
                logger.warning(
                    "BRP 直接 ACK 已发送但提交未生效（状态/epoch 已变化）: self=%s group=%s peer=%s",
                    core.self_id,
                    group_id,
                    peer_id,
                )
            event.stop_event()
        except Exception:
            logger.exception("BRP 直接 ACK 处理异常")
            try:
                event.stop_event()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # LLM 请求钩子：GRACE_ACK 的收尾提示
    # ------------------------------------------------------------------
    @filter.on_llm_request(priority=_PRIORITY_LLM_REQUEST)
    async def on_llm_request(self, event: AstrMessageEvent, req: Any) -> None:
        """仅对本轮 GRACE_ACK 事件追加收尾 system 提示（只追加一次）。"""

        if not self.enabled:
            return
        try:
            if event.get_platform_name() != PLATFORM_NAME_AIOCQHTTP:
                return
            grace = event.get_extra(_EXTRA_GRACE)
            if not isinstance(grace, dict):
                return
            if not grace.get("group_id") or not grace.get("peer_id"):
                return
            if grace.get("injected"):
                return
            note = build_system_note(self.grace_system_prompt)
            if not note:
                return
            current = getattr(req, "system_prompt", "")
            if not isinstance(current, str):
                current = "" if current is None else str(current)
            try:
                req.system_prompt = (
                    f"{current}{SYSTEM_NOTE_SEPARATOR}{note}" if current else note
                )
            except Exception:
                logger.exception("BRP 无法写入 req.system_prompt")
                return
            grace["injected"] = True
            logger.info(
                "BRP 已注入 grace 收尾提示: self=%s group=%s peer=%s",
                grace.get("self_id"),
                grace.get("group_id"),
                grace.get("peer_id"),
            )
        except Exception:
            logger.exception("BRP on_llm_request 处理异常")

    # ------------------------------------------------------------------
    # 结果装饰钩子：附加帧（最后执行）
    # ------------------------------------------------------------------
    @staticmethod
    def _trailing_components_are_silent(components: list[Any]) -> bool:
        """尾部组件是否都不会在 aiocqhttp 入站时给 message_str 追加文本。

        - 空/纯空白 Plain 会被 RespondStage 发送前剔除，视为静默；
        - 非 Plain 仅当类名在 ``_SILENT_TRAILING_COMPONENT_NAMES`` 时视为静默；
          At/AtAll/Markdown 或其他未知组件一律保守视为会贡献文本。
        """

        for comp in components:
            if isinstance(comp, Plain):
                if (getattr(comp, "text", "") or "").strip():
                    return False
                continue
            if type(comp).__name__ not in _SILENT_TRAILING_COMPONENT_NAMES:
                return False
        return True

    @classmethod
    def _append_suffix(cls, result: Any, suffix: str) -> None:
        """把 ``" " + frame`` 加在整条结果链末尾（并规避 aiocqhttp 分段 strip）。

        - 末尾是含可见文本的 Plain：直接追加到其 text。
        - 末尾不是 Plain（如图片/引用/文件等）：若最后一个含可见文本的 Plain 之后
          的组件都不会给 aiocqhttp ``message_str`` 贡献文本，则把 suffix 追加到该
          Plain 尾部：这样分隔空格与帧在同一 text 段，不会被入站逐段 ``.strip()``
          吃掉，随后 Image 等组件虽在帧后但不进入 ``message_str``，对端仍把帧视为
          消息末尾。空/纯空白 Plain 也会被 RespondStage 剔除，不构成阻碍。
        - 其他情况（末尾是 At/AtAll/Markdown 等文本型组件、或没有可见 Plain）：
          保留原约定，在链尾 append ``Plain(suffix)``。
        """

        chain = result.chain
        if (
            chain
            and isinstance(chain[-1], Plain)
            and has_visible_text(getattr(chain[-1], "text", "") or "")
        ):
            last = chain[-1]
            last.text = (getattr(last, "text", "") or "") + suffix
            return

        anchor_index: int | None = None
        for index in range(len(chain) - 1, -1, -1):
            comp = chain[index]
            if isinstance(comp, Plain) and has_visible_text(
                getattr(comp, "text", "") or "",
            ):
                anchor_index = index
                break
        if anchor_index is not None and cls._trailing_components_are_silent(
            chain[anchor_index + 1 :],
        ):
            anchor = chain[anchor_index]
            anchor.text = (getattr(anchor, "text", "") or "") + suffix
            return
        chain.append(Plain(suffix))

    @filter.on_decorating_result(priority=_PRIORITY_DECORATE)
    async def on_decorating_result(self, event: AstrMessageEvent) -> None:
        """为 LLM 结果计划并附加 INITIAL / RETRY / ACK 帧；记录给 after 钩子。"""

        if not self.enabled:
            return
        try:
            if not self._is_target_event(event):
                return
            if event.get_extra(_EXTRA_OUTGOING) is not None:
                return
            result = event.get_result()
            if result is None or not self._is_llm_result(result):
                # 命令/插件普通结果、AGENT_RUNNER_ERROR 等一律不计 N、不附帧。
                return
            self_id = str(event.get_self_id() or "").strip()
            group_id = str(event.get_group_id() or "").strip()
            peer_id = str(event.get_sender_id() or "").strip()
            if not self_id or not group_id or not peer_id:
                return
            core = self._get_core(self_id)
            if core is None:
                return

            grace = event.get_extra(_EXTRA_GRACE)
            is_grace = (
                isinstance(grace, dict)
                and grace.get("group_id") == group_id
                and grace.get("peer_id") == peer_id
            )
            info: dict[str, Any] = {
                "self_id": self_id,
                "group_id": group_id,
                "peer_id": peer_id,
                "grace": is_grace,
                "visible": False,
                "role": None,
                "plan": None,
                "processed": False,
            }
            # 先登记：即使后续 roster/plan 失败，after 钩子仍可对可见普通回复计 N；
            # 同时防止同一事件被重复装饰。
            event.set_extra(_EXTRA_OUTGOING, info)

            now = time.time()
            try:
                intent = core.outgoing_intent(group_id, peer_id, now)
            except Exception:
                logger.exception("BRP 查询出站意图失败")
                return

            has_text = self._result_has_visible_text(result)
            info["visible"] = has_text
            if intent is None:
                return

            if is_grace and intent is not OutgoingRole.ACK:
                logger.warning(
                    "BRP grace 事件期望 ACK，但出站意图为 %s；按正常出站处理",
                    intent.value,
                )

            if intent in (OutgoingRole.INITIAL, OutgoingRole.RETRY) and not has_text:
                # 无可见文本不附 INITIAL/RETRY，也不计 N；下一次可见回复再尝试。
                logger.debug(
                    "BRP 本次 LLM 输出无可见文本，跳过 %s 帧且不计数",
                    intent.value,
                )
                return

            roster = await self._fetch_roster(event)
            if roster is None:
                logger.warning(
                    "BRP 出站不附帧：无法获取群名单 self=%s group=%s peer=%s intent=%s",
                    self_id,
                    group_id,
                    peer_id,
                    intent.value,
                )
                return
            try:
                plan = core.plan_outgoing(
                    group_id,
                    peer_id,
                    now,
                    roster,
                    has_visible_text=has_text,
                )
            except RosterError as exc:
                logger.warning(
                    "BRP 出站不附帧：%s（self=%s group=%s peer=%s intent=%s）",
                    exc,
                    self_id,
                    group_id,
                    peer_id,
                    intent.value,
                )
                return
            except Exception:
                logger.exception("BRP 生成出站计划异常")
                return
            if plan is None:
                logger.info(
                    "BRP 出站计划为空（状态已变化）: self=%s group=%s peer=%s intent=%s",
                    self_id,
                    group_id,
                    peer_id,
                    intent.value,
                )
                return

            try:
                if plan.role is OutgoingRole.ACK and not has_text:
                    # 无可见文本的 ACK：补短可见 ACK 文本 + 空格 + 帧。
                    fallback = build_ack_text(
                        self.ack_fallback_text,
                        plan.suffix,
                    )
                    result.chain.append(Plain(fallback))
                else:
                    self._append_suffix(result, plan.suffix)
            except Exception:
                logger.exception("BRP 附加帧失败，放弃本次附帧")
                return

            info["plan"] = plan
            info["role"] = plan.role.value
            info["visible"] = self._result_has_visible_text(result)
            logger.info(
                "BRP 已附加 %s 帧: self=%s group=%s peer=%s visible=%s",
                plan.role.value,
                self_id,
                group_id,
                peer_id,
                info["visible"],
            )
        except Exception:
            logger.exception("BRP on_decorating_result 处理异常")

    # ------------------------------------------------------------------
    # 发送后钩子：commit 或 note_auto_reply
    # ------------------------------------------------------------------
    @filter.after_message_sent(priority=_PRIORITY_AFTER)
    async def after_message_sent(self, event: AstrMessageEvent) -> None:
        """发送后：带帧回复 commit；无帧的普通可见 LLM 回复 note_auto_reply。"""

        if not self.enabled:
            return
        try:
            info = event.get_extra(_EXTRA_OUTGOING)
            if not isinstance(info, dict):
                return
            if info.get("processed"):
                return
            info["processed"] = True

            self_id = str(info.get("self_id") or "")
            group_id = str(info.get("group_id") or "")
            peer_id = str(info.get("peer_id") or "")
            core = self._cores.get(self_id)
            if core is None or not group_id or not peer_id:
                return
            plan = info.get("plan")
            visible = bool(info.get("visible"))

            # RespondStage 发送失败仍会调用 after 钩子；用 _has_send_oper 尽力判断。
            # 该字段是 AstrBot 事件私有实现细节，缺失时按“已发送”处理。
            send_oper = getattr(event, "_has_send_oper", None)
            sent = True if send_oper is None else bool(send_oper)
            now = time.time()

            if plan is not None:
                role = getattr(plan, "role", None)
                if not sent:
                    logger.warning(
                        "BRP 未检测到发送操作，跳过提交 %s 帧（状态保持不变）: self=%s group=%s peer=%s",
                        role,
                        self_id,
                        group_id,
                        peer_id,
                    )
                    return
                try:
                    committed = core.commit_outgoing(plan, now)
                except Exception:
                    logger.exception("BRP commit_outgoing 异常")
                    committed = False
                if committed:
                    logger.info(
                        "BRP 已提交 %s 帧: self=%s group=%s peer=%s",
                        getattr(role, "value", role),
                        self_id,
                        group_id,
                        peer_id,
                    )
                    return
                logger.warning(
                    "BRP commit_outgoing 未生效（状态/epoch 已变化）: self=%s group=%s peer=%s role=%s；"
                    "不将旧计划计入新纪元",
                    self_id,
                    group_id,
                    peer_id,
                    getattr(role, "value", role),
                )
                return

            if not sent:
                logger.info(
                    "BRP 未检测到发送操作，跳过自动回复计数: self=%s group=%s peer=%s",
                    self_id,
                    group_id,
                    peer_id,
                )
                return
            if visible:
                try:
                    counted = core.note_auto_reply(group_id, peer_id, now)
                    logger.debug(
                        "BRP 无帧可见 LLM 回复计数: self=%s group=%s peer=%s counted=%s",
                        self_id,
                        group_id,
                        peer_id,
                        counted,
                    )
                except Exception:
                    logger.exception("BRP note_auto_reply 异常")
        except Exception:
            logger.exception("BRP after_message_sent 处理异常")

    # ------------------------------------------------------------------
    # 卸载
    # ------------------------------------------------------------------
    async def terminate(self) -> None:
        """插件卸载/停用：如有未落盘的 known-bots 修改则尝试保存，清理内存状态。"""

        try:
            store = self.known_bot_store
            if store is not None and store.dirty:
                if not store.save():
                    logger.warning("BRP 终止时保存 known-bots 失败")
        except Exception:
            logger.exception("BRP terminate 保存 known-bots 异常")
        finally:
            self._cores.clear()
