"""BRP/1 AstrBot 适配插件包。

``policy`` 是纯 Python 策略层（不导入 ``astrbot``）；``main.py`` 通过相对导入
``.brp_astrbot.policy`` 使用它。本地顶层直接 ``import brp_astrbot.policy``
时，``policy`` 会自动回退到 ``from brp_core import ...``。
"""

from .policy import (
    DEFAULT_ACK_FALLBACK_TEXT,
    DEFAULT_GRACE_SYSTEM_PROMPT,
    DEFAULT_KNOWN_BOTS_FILENAME,
    KNOWN_BOTS_KEY,
    SYSTEM_NOTE_SEPARATOR,
    AdapterSettings,
    IncomingAction,
    KnownBotStore,
    build_ack_text,
    build_brp_config,
    build_system_note,
    choose_incoming_action,
    load_adapter_settings,
    resolve_known_bots_path,
)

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
