"""群成员排序与 sender rank 计算。"""

from __future__ import annotations

from collections.abc import Iterable
import re

_DIGITS = re.compile(r"^[0-9]+$")


class RosterError(ValueError):
    """无法在当前 roster 中定位必要成员。"""


def _sort_key(member_id: str) -> tuple[int, int, str]:
    if _DIGITS.fullmatch(member_id):
        return (0, int(member_id), member_id)
    return (1, 0, member_id)


class Roster:
    """按平台账号 ID 稳定排序的群成员名单。

    纯数字 ID 按整数升序排在前，非纯数字 ID 按字典序排在后；重复项去重。
    rank 是 0-based 的位置。接收方只需要知道 sender 的 rank，不需要群总人数。
    """

    def __init__(self, member_ids: Iterable[str | int]):
        normalized: set[str] = set()
        for member in member_ids:
            value = str(member).strip()
            if value:
                normalized.add(value)
        self._members: tuple[str, ...] = tuple(sorted(normalized, key=_sort_key))
        self._ranks: dict[str, int] = {member: index for index, member in enumerate(self._members)}

    @property
    def members(self) -> tuple[str, ...]:
        return self._members

    def __len__(self) -> int:
        return len(self._members)

    def __contains__(self, member_id: object) -> bool:
        return str(member_id).strip() in self._ranks

    def rank_of(self, member_id: object) -> int | None:
        """返回 member 在当前名单中的 rank；不在名单中返回 None。"""

        return self._ranks.get(str(member_id).strip())

    def require_rank(self, member_id: object) -> int:
        rank = self.rank_of(member_id)
        if rank is None:
            raise RosterError(f"成员 {member_id!r} 不在当前群名单中")
        return rank

    def copy(self) -> "Roster":
        return Roster(self._members)


def sort_member_ids(member_ids: Iterable[str | int]) -> tuple[str, ...]:
    """返回稳定的成员 ID 排序结果（供展示/测试）。"""

    return Roster(member_ids).members
