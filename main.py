"""AstrBot command entry points for the OneBot v11 Werewolf game."""

from __future__ import annotations

import astrbot.api.star as star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.config.astrbot_config import AstrBotConfig

from .engine import GameManager, Settings, allowed
from .onebot import OneBotIO, command_parts, mentioned_user


class WerewolfPlugin(star.Star):
    def __init__(self, context: star.Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self.manager = GameManager()

    async def terminate(self) -> None:
        await self.manager.shutdown()

    @staticmethod
    def _is_group(event: AstrMessageEvent) -> bool:
        return bool(event.get_group_id())

    @staticmethod
    def _bot_id(event: AstrMessageEvent) -> str:
        return str(event.message_obj.self_id)

    def _key(self, event: AstrMessageEvent) -> tuple[str, str]:
        return self._bot_id(event), str(event.get_group_id())

    def _io(self, event: AstrMessageEvent) -> OneBotIO:
        return OneBotIO(event.bot, self._bot_id(event), str(event.get_group_id()))

    def _supported(self, event: AstrMessageEvent) -> bool:
        return hasattr(event, "bot") and hasattr(event.bot, "call_action")

    def _authorized(self, event: AstrMessageEvent, prefix: str) -> bool:
        return allowed(
            str(event.get_sender_id()),
            self.config.get(f"{prefix}_whitelist", []),
            self.config.get(f"{prefix}_blacklist", []),
        )

    @staticmethod
    def _help() -> str:
        return (
            "狼人杀玩法：先加机器人好友，再在群里发送 /狼人杀 创建。发起人自动报名，"
            "其他人发送 /狼人杀 加入；满员后机器人私发身份。\n"
            "群里可用：/狼人杀 状态、/狼人杀 退出（报名时）、/狼人杀 投票 @玩家（白天）、"
            "/狼人杀 结束 或 /狼人杀 重置。\n"
            "夜间私聊机器人：狼人发 /狼人杀 刀 <目标QQ号>；预言家发 /狼人杀 查验 <目标QQ号>。"
            "同时参加多个群时，在目标 QQ 号前加群号。夜晚全员禁言时，可私聊 "
            "/狼人杀 结束 <群号>。"
        )

    @filter.command("狼人杀")
    async def werewolf(self, event: AstrMessageEvent):
        parts = command_parts(event.get_message_str())
        result = await self._dispatch(event, parts)
        yield event.plain_result(result)

    async def _dispatch(self, event: AstrMessageEvent, parts: list[str]) -> str:
        if not parts or parts[0] == "帮助":
            return self._help()
        command, *args = parts
        if not self._supported(event):
            return "此插件仅支持 OneBot v11。"
        group = self._is_group(event)
        user_id = str(event.get_sender_id())
        if command in {"刀", "查验"}:
            if group:
                return "请私聊机器人提交夜间行动。"
            if len(args) not in {1, 2} or not all(arg.isdecimal() for arg in args):
                return f"格式：/狼人杀 {command} <目标QQ号>；多群时：/狼人杀 {command} <群号> <目标QQ号>。"
            group_hint = args[0] if len(args) == 2 else None
            target = args[-1]
            return await self.manager.night_action(
                self._bot_id(event), user_id, "狼人" if command == "刀" else "预言家", target, group_hint
            )
        if command in {"结束", "重置"} and not group:
            if not self._authorized(event, "end"):
                return "你没有结束或重置游戏的权限。"
            if len(args) != 1 or not args[0].isdecimal():
                return f"私聊格式：/狼人杀 {command} <群号>。"
            return await self.manager.end((self._bot_id(event), args[0]), private_user=user_id)
        if not group:
            return "此指令请在群聊中使用。夜间行动请私聊发送。"
        key = self._key(event)
        if command == "创建":
            if not self._authorized(event, "create"):
                return "你没有创建游戏的权限。"
            try:
                settings = Settings.from_mapping(self.config)
            except (ValueError, TypeError) as exc:
                return f"插件配置无效：{exc}"
            return await self.manager.create(key, user_id, self._io(event), settings)
        if command == "加入":
            return await self.manager.join(key, user_id)
        if command == "退出":
            return await self.manager.leave(key, user_id)
        if command == "状态":
            return await self.manager.status(key)
        if command in {"结束", "重置"}:
            if not self._authorized(event, "end"):
                return "你没有结束或重置游戏的权限。"
            return await self.manager.end(key)
        if command == "投票":
            target = mentioned_user(event.message_obj.message, self._bot_id(event))
            if target is None:
                return "请只 @ 一名存活玩家：/狼人杀 投票 @某人。"
            return await self.manager.vote(key, user_id, target)
        return f"未知指令：{command}。\n{self._help()}"
