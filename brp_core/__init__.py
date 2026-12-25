"""BRP/1 平台无关核心库。"""

from .codec import (
    DELIMITER,
    FRAME_SYMBOLS,
    VERSION_V1,
    ParsedFrame,
    decode_frame,
    encode_frame,
    encode_message,
    frame_chars_for_rank,
    has_frame_candidate,
    has_visible_text,
    rank_bits_for_rank,
)
from .roster import Roster, RosterError, sort_member_ids
from .state import (
    BRPConfig,
    BRPCore,
    IncomingResult,
    OutgoingPlan,
    OutgoingRole,
    QuietTransition,
)

__all__ = [
    "BRPConfig",
    "BRPCore",
    "DELIMITER",
    "FRAME_SYMBOLS",
    "VERSION_V1",
    "ParsedFrame",
    "IncomingResult",
    "OutgoingPlan",
    "OutgoingRole",
    "QuietTransition",
    "Roster",
    "RosterError",
    "decode_frame",
    "encode_frame",
    "encode_message",
    "frame_chars_for_rank",
    "has_frame_candidate",
    "has_visible_text",
    "rank_bits_for_rank",
    "sort_member_ids",
]
