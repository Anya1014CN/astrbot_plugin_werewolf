"""Small OneBot v11 boundary used by the game engine."""

from __future__ import annotations

from typing import Any


def command_parts(message: str) -> list[str]:
    parts = message.strip().split()
    if parts and parts[0].lstrip("/") == "狼人杀":
        return parts[1:]
    return parts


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

    async def member_name(self, user_id: str) -> str:
        result = self._check_result(await self.bot.call_action(
            "get_group_member_info",
            group_id=int(self.group_id),
            user_id=int(user_id),
            no_cache=True,
            **self.routing,
        ))
        if isinstance(result, dict) and "data" in result:
            result = result["data"]
        if not isinstance(result, dict):
            raise ValueError("OneBot get_group_member_info did not return an object")
        name = result.get("card") or result.get("nickname")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("OneBot group member has no nickname")
        return name.strip()

    async def group(self, message: str | list[dict[str, Any]]) -> None:
        self._check_result(await self.bot.send_group_msg(group_id=int(self.group_id), message=message, **self.routing))

    async def private(self, user_id: str, message: str) -> None:
        self._check_result(await self.bot.send_private_msg(
            user_id=int(user_id),
            message=[{"type": "text", "data": {"text": message}}],
            **self.routing,
        ))

    async def whole_ban(self, enabled: bool) -> None:
        self._check_result(await self.bot.call_action(
            "set_group_whole_ban", group_id=int(self.group_id), enable=enabled, **self.routing
        ))

    async def ban(self, user_id: str, seconds: int) -> None:
        self._check_result(await self.bot.call_action(
            "set_group_ban", group_id=int(self.group_id), user_id=int(user_id), duration=seconds, **self.routing
        ))
