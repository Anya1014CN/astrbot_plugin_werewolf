"""AstrBot command entry points for the OneBot v11 Werewolf game."""

from __future__ import annotations

import astrbot.api.star as star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.config.astrbot_config import AstrBotConfig

from .engine import GameManager, Settings, allowed
from .onebot import OneBotIO, mentioned_user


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

    @filter.command_group("狼人杀")
    def werewolf(self):
        pass

    @werewolf.command("帮助")
    async def help(self, event: AstrMessageEvent):
        yield event.plain_result("群内：创建、加入、退出、状态、投票 @某人、结束、重置。夜间私聊：刀/查验 <QQ号>，多群时在目标前加群号。")

    @werewolf.command("创建")
    async def create(self, event: AstrMessageEvent):
        if not self._supported(event) or not self._is_group(event):
            yield event.plain_result("请在 OneBot v11 群聊中使用此指令。")
            return
        if not self._authorized(event, "create"):
            yield event.plain_result("你没有创建游戏的权限。")
            return
        try:
            settings = Settings.from_mapping(self.config)
        except (ValueError, TypeError) as exc:
            yield event.plain_result(f"插件配置无效：{exc}")
            return
        result = await self.manager.create(self._key(event), str(event.get_sender_id()), self._io(event), settings)
        yield event.plain_result(result)

    @werewolf.command("加入")
    async def join(self, event: AstrMessageEvent):
        if not self._supported(event) or not self._is_group(event):
            yield event.plain_result("请在 OneBot v11 群聊中使用此指令。")
            return
        result = await self.manager.join(self._key(event), str(event.get_sender_id()))
        yield event.plain_result(result)

    @werewolf.command("退出")
    async def leave(self, event: AstrMessageEvent):
        if not self._is_group(event):
            yield event.plain_result("请在群聊中使用此指令。")
            return
        yield event.plain_result(await self.manager.leave(self._key(event), str(event.get_sender_id())))

    @werewolf.command("状态")
    async def status(self, event: AstrMessageEvent):
        if not self._is_group(event):
            yield event.plain_result("请在群聊中使用此指令。")
            return
        yield event.plain_result(await self.manager.status(self._key(event)))

    @werewolf.command("结束")
    async def end(self, event: AstrMessageEvent):
        if not self._is_group(event):
            yield event.plain_result("请在群聊中使用此指令。")
            return
        if not self._authorized(event, "end"):
            yield event.plain_result("你没有结束游戏的权限。")
            return
        yield event.plain_result(await self.manager.end(self._key(event)))

    @werewolf.command("重置")
    async def reset(self, event: AstrMessageEvent):
        if not self._is_group(event):
            yield event.plain_result("请在群聊中使用此指令。")
            return
        if not self._authorized(event, "end"):
            yield event.plain_result("你没有重置游戏的权限。")
            return
        yield event.plain_result(await self.manager.end(self._key(event)))

    @werewolf.command("投票")
    async def vote(self, event: AstrMessageEvent):
        if not self._is_group(event):
            yield event.plain_result("请在群聊中投票。")
            return
        target = mentioned_user(event.message_obj.message, self._bot_id(event))
        if target is None:
            yield event.plain_result("请只 @ 一名存活玩家：/狼人杀 投票 @某人。")
            return
        result = await self.manager.vote(self._key(event), str(event.get_sender_id()), target)
        yield event.plain_result(result)

    async def _night(self, event: AstrMessageEvent, role: str, target: str, second: str):
        if not self._supported(event) or self._is_group(event):
            return "请私聊机器人提交夜间行动。"
        if second:
            if not target.isdecimal() or not second.isdecimal():
                return "格式：/狼人杀 刀 <群号> <目标QQ号>（查验同理）。"
            group_hint, user_target = target, second
        else:
            if not target.isdecimal():
                return "请填写目标 QQ 号；参加多局时先填写群号。"
            group_hint, user_target = None, target
        return await self.manager.night_action(self._bot_id(event), str(event.get_sender_id()), role, user_target, group_hint)

    @werewolf.command("刀")
    async def wolf(self, event: AstrMessageEvent, target: str = "", second: str = ""):
        yield event.plain_result(await self._night(event, "狼人", target, second))

    @werewolf.command("查验")
    async def seer(self, event: AstrMessageEvent, target: str = "", second: str = ""):
        yield event.plain_result(await self._night(event, "预言家", target, second))
