"""BRP/1 AstrBot 适配层纯策略。

本模块不导入 ``astrbot``，只依赖标准库与平台无关的 ``brp_core``，
因此可以在没有 AstrBot 的本地环境直接导入和单元测试。

内容：
- ``KnownBotStore``：known-bots JSON 持久化（永久缓存、可手动修改、mtime 变化重载、损坏容错）。
- ``IncomingAction`` / ``choose_incoming_action``：入站动作选择（ALLOW/SUPPRESS/GRACE_ACK/DIRECT_ACK）。
- ``build_ack_text`` / ``build_system_note``：短可见 ACK 文本与 grace 收尾系统提示构造。
- ``AdapterSettings`` / ``load_adapter_settings`` / ``build_brp_config`` / ``resolve_known_bots_path``：
  插件配置到 ``BRPConfig`` 与适配参数的容错解析。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

try:  # AstrBot 插件包内导入：data.plugins.astrbot_plugin_brp
    from ..brp_core import BRPConfig, has_visible_text
except ImportError:  # 本地顶层导入：brp_astrbot.policy
    from brp_core import BRPConfig, has_visible_text

_LOGGER = logging.getLogger(__name__)

DEFAULT_KNOWN_BOTS_FILENAME = "known_bots.json"
DEFAULT_ACK_FALLBACK_TEXT = "收到，先结束。"
DEFAULT_GRACE_SYSTEM_PROMPT = (
    "对方账号已被识别为另一个 bot，请用一句自然简短的话优雅收尾，"
    "不要继续追问或邀请它继续对话，不要提隐藏协议。"
)

#: 写入 known_bots JSON 的键名。
KNOWN_BOTS_KEY = "known_bots"

#: ``build_brp_config`` 时从插件配置映射读取并校验的字段（与 ``BRPConfig`` 字段同名）。
_BRP_CONFIG_FIELDS: tuple[str, ...] = (
    "n_rounds",
    "retry_count",
    "peer_recent_seconds",
    "human_streak_threshold",
    "quiet_ttl_seconds",
    "min_rank_bits",
)

#: grace 收尾提示在 system_prompt 中的分隔方式。
SYSTEM_NOTE_SEPARATOR = "\n\n"


class IncomingAction(str, Enum):
    """收到一条群消息后适配器应执行的动作。"""

    ALLOW = "allow"
    """非 quiet：正常放行（可能进入 LLM），出站由 decorating/after 钩子处理。"""

    SUPPRESS = "suppress"
    """quiet 且无待发 ACK：硬静默（调用 ``event.stop_event()``）。"""

    GRACE_ACK = "grace_ack"
    """quiet 且待发 ACK，本轮已唤醒且 LLM 可用：放行本轮 LLM，
    注入收尾提示并在出站时附 ACK 帧。"""

    DIRECT_ACK = "direct_ack"
    """quiet 且待发 ACK，但未唤醒或 LLM 不可用：插件直接发送
    “短可见文本 + ACK 帧”，成功后提交并停止事件。"""


def _emit_warning(
    warn: Callable[[str], None] | None,
    message: str,
) -> None:
    """把配置警告交给调用方回调；没有回调或回调异常时退回标准库日志。"""

    if warn is not None:
        try:
            warn(message)
            return
        except Exception:  # pragma: no cover - 防御性回退
            pass
    _LOGGER.warning(message)


def build_brp_config(
    raw: Mapping[str, Any] | None,
    warn: Callable[[str], None] | None = None,
) -> BRPConfig:
    """从插件配置映射容错构造 ``BRPConfig``。

    - 缺失或为 ``None`` 的字段使用 ``BRPConfig`` 默认值。
    - 单个字段非法时只回退该字段的默认值并发出警告，不影响其他合法字段。
    - 非映射输入整体回退默认值。
    """

    defaults = BRPConfig()
    if raw is None:
        return defaults
    if not isinstance(raw, Mapping):
        _emit_warning(
            warn,
            f"插件配置不是映射（{type(raw).__name__}），BRP 参数全部使用默认值",
        )
        return defaults

    checked: dict[str, Any] = {}
    for name in _BRP_CONFIG_FIELDS:
        if name not in raw or raw[name] is None:
            continue
        value = raw[name]
        try:
            # 借 from_mapping 校验单个字段；其余字段此时均为默认值，必然合法。
            single = BRPConfig.from_mapping({name: value})
        except (TypeError, ValueError) as exc:
            _emit_warning(
                warn,
                f"配置项 {name}={value!r} 非法，回退默认值 {getattr(defaults, name)!r}：{exc}",
            )
            continue
        checked[name] = getattr(single, name)

    try:
        return BRPConfig.from_mapping(checked)
    except (TypeError, ValueError) as exc:  # pragma: no cover - 理论上不可达
        _emit_warning(warn, f"BRP 参数组合非法，整体回退默认值：{exc}")
        return defaults


def _coerce_enabled(value: Any, warn: Callable[[str], None] | None) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
    if value is not None:
        _emit_warning(warn, f"配置项 enabled={value!r} 非法，回退默认值 True")
    return True


def _coerce_text(
    value: Any,
    name: str,
    default: str,
    warn: Callable[[str], None] | None,
    *,
    require_visible: bool,
) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and (not require_visible or has_visible_text(stripped)):
            return stripped
    if value is not None:
        _emit_warning(warn, f"配置项 {name}={value!r} 为空或非法，回退默认值 {default!r}")
    return default


@dataclass(frozen=True)
class AdapterSettings:
    """适配层配置（由插件配置映射容错解析而来）。"""

    enabled: bool = True
    ack_fallback_text: str = DEFAULT_ACK_FALLBACK_TEXT
    grace_system_prompt: str = DEFAULT_GRACE_SYSTEM_PROMPT
    known_bots_file: str = DEFAULT_KNOWN_BOTS_FILENAME
    brp: BRPConfig = field(default_factory=BRPConfig)


def load_adapter_settings(
    raw: Mapping[str, Any] | None,
    warn: Callable[[str], None] | None = None,
) -> AdapterSettings:
    """把插件配置字典解析成 ``AdapterSettings``；非法项逐个回退默认值。"""

    raw_map: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    if raw is not None and not isinstance(raw, Mapping):
        _emit_warning(
            warn,
            f"插件配置不是映射（{type(raw).__name__}），全部使用默认值",
        )
    return AdapterSettings(
        enabled=_coerce_enabled(raw_map.get("enabled", True), warn),
        ack_fallback_text=_coerce_text(
            raw_map.get("ack_fallback_text"),
            "ack_fallback_text",
            DEFAULT_ACK_FALLBACK_TEXT,
            warn,
            require_visible=True,
        ),
        grace_system_prompt=_coerce_text(
            raw_map.get("grace_system_prompt"),
            "grace_system_prompt",
            DEFAULT_GRACE_SYSTEM_PROMPT,
            warn,
            require_visible=True,
        ),
        known_bots_file=_coerce_text(
            raw_map.get("known_bots_file"),
            "known_bots_file",
            DEFAULT_KNOWN_BOTS_FILENAME,
            warn,
            require_visible=False,
        ),
        brp=build_brp_config(raw_map, warn=warn),
    )


def resolve_known_bots_path(
    configured: Any,
    data_dir: str | os.PathLike[str],
) -> Path:
    """解析 known-bots 文件路径。

    - 空/非字符串/空白配置回退 ``known_bots.json``。
    - 绝对路径（含 ``~`` 展开后）直接使用。
    - 相对路径相对于插件数据目录 ``data_dir``。
    """

    base = Path(data_dir).expanduser()
    raw = configured.strip() if isinstance(configured, str) else ""
    if not raw:
        raw = DEFAULT_KNOWN_BOTS_FILENAME
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate
    return base / candidate


def choose_incoming_action(
    *,
    quiet: bool,
    ack_pending: bool,
    woken: bool,
    llm_available: bool,
) -> IncomingAction:
    """根据 quiet/ACK 待发/唤醒/LLM 可用性选择入站动作（纯策略）。

    - 非 quiet → ALLOW；
    - quiet 且无待发 ACK → SUPPRESS；
    - quiet 且有 ACK 待发：woken 且 LLM 可用 → GRACE_ACK，否则 → DIRECT_ACK。
    """

    if not quiet:
        return IncomingAction.ALLOW
    if not ack_pending:
        return IncomingAction.SUPPRESS
    if woken and llm_available:
        return IncomingAction.GRACE_ACK
    return IncomingAction.DIRECT_ACK


def build_ack_text(ack_fallback_text: Any, suffix: str) -> str:
    """构造直接 ACK 的完整可见文本：``短可见文本 + ' ' + frame``。

    - 短可见文本为空/纯空白/只含不可见字符时，回退 ``DEFAULT_ACK_FALLBACK_TEXT``；
      有可见文本时去掉首尾空白。
    - ``suffix`` 通常为 ``OutgoingPlan.suffix``（自带一个前导 U+0020）；若传入的是
      不带前导空格的帧，则补一个 U+0020。最终保证“可见正文 + 一个空格 + 帧”。
    """

    text = ack_fallback_text.strip() if isinstance(ack_fallback_text, str) else ""
    if not has_visible_text(text):
        text = DEFAULT_ACK_FALLBACK_TEXT
    if not isinstance(suffix, str) or not suffix:
        return text
    if not suffix.startswith(" "):
        suffix = " " + suffix
    return text + suffix


def build_system_note(prompt: Any) -> str:
    """返回 grace 收尾要追加到 ``system_prompt`` 的提示文本。

    语义：取配置的提示文本（去首尾空白）；为空、非字符串或只含不可见字符时
    回退 ``DEFAULT_GRACE_SYSTEM_PROMPT``。不添加协议名、帧格式等隐藏细节前缀，
    避免模型在可见回复里复述协议。
    """

    if isinstance(prompt, str):
        stripped = prompt.strip()
        if stripped and has_visible_text(stripped):
            return stripped
    return DEFAULT_GRACE_SYSTEM_PROMPT


class KnownBotStore:
    """known-bots 的 JSON 文件存储（纯策略，不依赖 AstrBot）。

    文件格式::

        {"known_bots": ["10001", "10002"]}

    读取时也容忍顶层直接是数组（``["10001", ...]``）以及整数元素（会转成字符串），
    但写入统一使用上面的对象格式。元素按字典序排序，便于人工查看与 diff。

    行为：
    - 永久缓存，不做 TTL。
    - 可手动增删改文件：每次处理前调用 ``reload_if_changed()``；文件 mtime
      （同时比较 size/inode）变化时重载。
    - 损坏 JSON（或 UTF-8 解码失败、结构不符）不会抛异常：先把原文件复制备份为
      ``<name>.corrupt-<时间>.bak``，内存按空名单处理并报告错误，原文件保留；
      之后 ``save()`` 会确认备份存在后再原子替换，避免丢失损坏内容。
    - ``add``/``remove``/``set`` 只改内存并置 ``dirty``；``save()`` 原子落盘。
    - 所有公开方法线程安全（RLock）。
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        initial: Iterable[str | int] = (),
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self._path = Path(path).expanduser()
        self._on_error = on_error
        self._lock = threading.RLock()
        self._bots: set[str] = {
            value
            for value in (self._normalize(item) for item in initial)
            if value
        }
        self._dirty = False
        self._loaded_exists = False
        self._loaded_stat: tuple[int, int, int] | None = None
        self._corrupt = False
        self._backup_path: Path | None = None
        self.last_error: str | None = None
        # 初始以磁盘为准；文件不存在时保留 initial。
        try:
            self.reload_if_changed()
        except Exception as exc:  # pragma: no cover - 防御性：构造不应抛异常
            self.last_error = f"初始化 known-bots 失败: {exc}"
            self._report(self.last_error)

    # ------------------------------------------------------------------
    # 只读属性
    # ------------------------------------------------------------------
    @property
    def path(self) -> Path:
        return self._path

    @property
    def dirty(self) -> bool:
        """内存是否有尚未落盘的修改。"""

        with self._lock:
            return self._dirty

    @property
    def corrupt(self) -> bool:
        """最近一次加载是否遇到损坏/不可读文件且尚未成功覆盖。"""

        with self._lock:
            return self._corrupt

    @property
    def backup_path(self) -> Path | None:
        """最近一次损坏备份的路径（若有）。"""

        with self._lock:
            return self._backup_path

    # ------------------------------------------------------------------
    # 内存操作
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize(value: Any) -> str:
        if value is None or isinstance(value, bool):
            return ""
        if isinstance(value, (str, int)):
            return str(value).strip()
        return ""

    def list(self) -> list[str]:
        """返回当前已知 bot ID 列表（排序后的快照）。"""

        with self._lock:
            return sorted(self._bots)

    def is_known(self, bot_id: Any) -> bool:
        value = self._normalize(bot_id)
        if not value:
            return False
        with self._lock:
            return value in self._bots

    def add(self, bot_id: Any) -> bool:
        """加入一个 bot ID（仅改内存）；原来已存在返回 False。"""

        value = self._normalize(bot_id)
        if not value:
            return False
        with self._lock:
            if value in self._bots:
                return False
            self._bots.add(value)
            self._dirty = True
            return True

    def remove(self, bot_id: Any) -> bool:
        """移除一个 bot ID（仅改内存）；原来不存在返回 False。"""

        value = self._normalize(bot_id)
        if not value:
            return False
        with self._lock:
            if value not in self._bots:
                return False
            self._bots.remove(value)
            self._dirty = True
            return True

    def set(self, bot_ids: Iterable[str | int]) -> bool:
        """整体替换内存名单（仅改内存）；集合有变化返回 True。"""

        with self._lock:
            new_bots = {
                value
                for value in (self._normalize(item) for item in bot_ids)
                if value
            }
            if new_bots == self._bots:
                return False
            self._bots = new_bots
            self._dirty = True
            return True

    def __len__(self) -> int:
        with self._lock:
            return len(self._bots)

    def __iter__(self):
        return iter(self.list())

    def __contains__(self, bot_id: object) -> bool:
        return self.is_known(bot_id)

    # ------------------------------------------------------------------
    # 加载/重载
    # ------------------------------------------------------------------
    @staticmethod
    def _stat_key(st: os.stat_result) -> tuple[int, int, int]:
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def reload_if_changed(self) -> bool:
        """若文件状态与上次加载不同则重载；返回是否发生了重载。"""

        with self._lock:
            try:
                st = os.stat(self._path)
            except FileNotFoundError:
                if self._loaded_exists:
                    # 文件被删除：相当于手动清空名单。
                    self._bots = set()
                    self._loaded_exists = False
                    self._loaded_stat = None
                    self._corrupt = False
                    self._dirty = False
                    self.last_error = None
                    return True
                return False
            except OSError as exc:
                self.last_error = f"读取 known-bots 文件状态失败: {exc}"
                self._report(
                    f"无法读取 known_bots 文件状态 {self._path}: {exc}",
                )
                return False
            key = self._stat_key(st)
            if self._loaded_exists and self._loaded_stat == key:
                return False
            self._load_from_disk_locked(key)
            return True

    def load(self) -> list[str]:
        """强制从磁盘重新加载，返回加载后的已知 bot 列表。"""

        with self._lock:
            try:
                st = os.stat(self._path)
            except FileNotFoundError:
                if self._loaded_exists:
                    self._bots = set()
                    self._loaded_exists = False
                    self._loaded_stat = None
                    self._corrupt = False
                    self._dirty = False
                    self.last_error = None
                return self.list()
            except OSError as exc:
                self.last_error = f"读取 known-bots 文件状态失败: {exc}"
                self._report(
                    f"无法读取 known_bots 文件状态 {self._path}: {exc}",
                )
                return self.list()
            self._load_from_disk_locked(self._stat_key(st))
            return self.list()

    def reload(self) -> list[str]:
        """``load`` 的别名（强制重载）。"""

        return self.load()

    def _load_from_disk_locked(self, key: tuple[int, int, int]) -> None:
        self._loaded_exists = True
        self._loaded_stat = key
        # 每次从磁盘加载都视作新的文件内容：若这次损坏，需要为它建立新的备份，
        # 不能复用上一次损坏事件的旧备份。
        self._backup_path = None
        try:
            raw_bytes = self._path.read_bytes()
        except FileNotFoundError:
            self._loaded_exists = False
            self._loaded_stat = None
            self._bots = set()
            self._corrupt = False
            self._dirty = False
            return
        except OSError as exc:
            # 读不到内容时不能安全覆盖原文件；保留现有内存状态并阻止写入。
            self._corrupt = True
            self.last_error = f"读取 known-bots 文件失败: {exc}"
            self._report(
                f"读取 known_bots 文件失败 {self._path}: {exc}；保留原文件不覆盖",
            )
            return
        try:
            raw = raw_bytes.decode("utf-8-sig")
            payload = json.loads(raw)
            bots = self._parse_payload(payload)
        except (UnicodeError, ValueError, TypeError) as exc:
            self._handle_corrupt_locked(exc)
            return
        self._bots = bots
        self._corrupt = False
        self._dirty = False
        self.last_error = None

    @staticmethod
    def _parse_payload(data: Any) -> set[str]:
        if isinstance(data, dict):
            if KNOWN_BOTS_KEY not in data:
                raise ValueError(f"缺少 {KNOWN_BOTS_KEY!r} 字段")
            items = data[KNOWN_BOTS_KEY]
        elif isinstance(data, list):
            items = data
        else:
            raise ValueError("顶层必须是对象或数组")
        if not isinstance(items, list):
            raise ValueError(f"{KNOWN_BOTS_KEY} 必须是数组")
        result: set[str] = set()
        for item in items:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise ValueError(f"元素必须是字符串或整数: {item!r}")
            value = str(item).strip()
            if value:
                result.add(value)
        return result

    def _handle_corrupt_locked(self, exc: BaseException) -> None:
        self._corrupt = True
        self._bots = set()
        self._dirty = False
        self.last_error = f"known-bots 文件损坏: {exc}"
        backup = self._ensure_backup_locked()
        if backup is not None:
            self._report(
                f"known_bots 文件损坏（{exc}）；已备份原文件到 {backup}，本次按空名单处理: {self._path}",
            )
        else:
            self._report(
                f"known_bots 文件损坏（{exc}）；备份失败，将保留原文件不覆盖: {self._path}",
            )

    def _ensure_backup_locked(self) -> Path | None:
        if self._backup_path is not None and self._backup_path.exists():
            return self._backup_path
        try:
            if not self._path.is_file():
                return None
        except OSError:
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        candidate = self._path.with_name(f"{self._path.name}.corrupt-{stamp}.bak")
        counter = 1
        while candidate.exists():
            candidate = self._path.with_name(
                f"{self._path.name}.corrupt-{stamp}-{counter}.bak",
            )
            counter += 1
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self._path, candidate)
        except OSError as exc:
            self._report(f"备份损坏的 known_bots 文件失败 {self._path}: {exc}")
            return None
        self._backup_path = candidate
        return candidate

    # ------------------------------------------------------------------
    # 保存
    # ------------------------------------------------------------------
    def save(self) -> bool:
        """原子写入（临时文件 + ``os.replace``）；成功返回 True。"""

        with self._lock:
            if self._corrupt:
                backup = self._ensure_backup_locked()
                if backup is None:
                    message = (
                        f"known_bots 原文件损坏且无法备份，取消写入以避免丢失原文件: {self._path}"
                    )
                    self.last_error = message
                    self._report(message)
                    return False
            payload = {KNOWN_BOTS_KEY: self.list()}
            text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            tmp_path: Path | None = None
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self._path.with_name(
                    f".{self._path.name}.{os.getpid()}.{time.time_ns()}.tmp",
                )
                with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                    handle.flush()
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
                tmp_stat = os.stat(tmp_path)
                os.replace(tmp_path, self._path)
            except OSError as exc:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                message = f"写入 known_bots 文件失败 {self._path}: {exc}"
                self.last_error = message
                self._report(message)
                return False
            self._loaded_exists = True
            self._loaded_stat = self._stat_key(tmp_stat)
            self._corrupt = False
            self._dirty = False
            self.last_error = None
            return True

    # ------------------------------------------------------------------
    # 错误报告
    # ------------------------------------------------------------------
    def _report(self, message: str) -> None:
        if self._on_error is not None:
            try:
                self._on_error(message)
                return
            except Exception:  # pragma: no cover - 回调异常不能影响存储
                pass
        _LOGGER.error(message)


__all__ = [
    "AdapterSettings",
    "DEFAULT_ACK_FALLBACK_TEXT",
    "DEFAULT_GRACE_SYSTEM_PROMPT",
    "DEFAULT_KNOWN_BOTS_FILENAME",
    "IncomingAction",
    "KNOWN_BOTS_KEY",
    "KnownBotStore",
    "SYSTEM_NOTE_SEPARATOR",
    "build_ack_text",
    "build_brp_config",
    "build_system_note",
    "choose_incoming_action",
    "load_adapter_settings",
    "resolve_known_bots_path",
]
