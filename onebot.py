"""Small OneBot v11 boundary used by the game engine."""

from __future__ import annotations

from typing import Any


def mentioned_user(message: list[Any], bot_id: str | None = None) -> str | None:
    mentions: list[str] = []
    for segment in message:
        segment_type = segment.get("type", "") if isinstance(segment, dict) else getattr(segment, "type", "")
        if str(segment_type).lower().split(".")[-1] != "at":
            continue
        qq = segment.get("data", {}).get("qq") if isinstance(segment, dict) else getattr(segment, "qq", None)
        if qq is not None and str(qq).isdecimal() and str(qq) != bot_id:
            mentions.append(str(qq))
    return mentions[0] if len(mentions) == 1 else None


class OneBotIO:
    def __init__(self, bot: Any, self_id: str, group_id: str) -> None:
        self.bot = bot
        self.self_id = str(self_id)
        self.group_id = str(group_id)

    @property
    def routing(self) -> dict[str, int]:
        return {"self_id": int(self.self_id)} if self.self_id.isdecimal() else {}

    @staticmethod
    def _check_result(result: Any) -> Any:
        if isinstance(result, dict) and (result.get("status") == "failed" or result.get("retcode", 0) != 0):
            raise RuntimeError("OneBot action failed")
        return result

    async def is_friend(self, user_id: str) -> bool:
        result = self._check_result(await self.bot.call_action("get_friend_list", **self.routing))
        if isinstance(result, dict):
            result = result.get("data")
        if not isinstance(result, list):
            raise ValueError("OneBot get_friend_list did not return a list")
        return any(isinstance(friend, dict) and str(friend.get("user_id")) == str(user_id) for friend in result)

    async def group(self, message: str) -> None:
        self._check_result(await self.bot.send_group_msg(group_id=int(self.group_id), message=message, **self.routing))

    async def private(self, user_id: str, message: str) -> None:
        self._check_result(await self.bot.send_private_msg(user_id=int(user_id), message=message, **self.routing))
