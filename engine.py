"""In-memory game rules and timers, independent of AstrBot's command parser."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol

LOG = logging.getLogger(__name__)
Key = tuple[str, str]
PHASE_LABELS = {"night": "夜晚", "discussion": "白天讨论", "vote": "白天投票"}
BAN_SECONDS = 14 * 24 * 60 * 60


class GameIO(Protocol):
    async def is_friend(self, user_id: str) -> bool: ...
    async def member_name(self, user_id: str) -> str: ...
    async def group(self, message: str | list[dict[str, Any]]) -> None: ...
    async def private(self, user_id: str, message: str) -> None: ...
    async def whole_ban(self, enabled: bool) -> None: ...
    async def ban(self, user_id: str, seconds: int) -> None: ...


def at_message(prefix: str, user_id: str, suffix: str) -> list[dict[str, Any]]:
    return [
        {"type": "text", "data": {"text": prefix}},
        {"type": "at", "data": {"qq": str(user_id)}},
        {"type": "text", "data": {"text": suffix}},
    ]


@dataclass(frozen=True)
class Settings:
    player_count: int = 4
    wolf_count: int = 1
    seer_count: int = 1
    night_minutes: int = 3
    discussion_minutes: int = 5
    vote_minutes: int = 2
    inactivity_minutes: int = 60

    @classmethod
    def from_mapping(cls, values: Any) -> "Settings":
        settings = cls(**{name: int(values.get(name, getattr(cls, name))) for name in cls.__dataclass_fields__})
        if settings.player_count < 3:
            raise ValueError("游戏人数须至少为 3 人")
        if settings.wolf_count < 1 or settings.seer_count < 1:
            raise ValueError("狼人和预言家均至少 1 人")
        if settings.player_count - settings.wolf_count - settings.seer_count < 1:
            raise ValueError("配置至少需要 1 名村民")
        if min(settings.night_minutes, settings.discussion_minutes, settings.vote_minutes, settings.inactivity_minutes) < 1:
            raise ValueError("所有时长须至少为 1 分钟")
        return settings


def allowed(user_id: str, whitelist: list[Any], blacklist: list[Any]) -> bool:
    whites = {value for item in whitelist if (value := str(item).strip())}
    blacks = {value for item in blacklist if (value := str(item).strip())}
    return str(user_id) in whites if whites else str(user_id) not in blacks


def unique_top(votes: dict[str, str]) -> str | None:
    counts = Counter(votes.values())
    if not counts:
        return None
    highest = counts.most_common()
    return highest[0][0] if len(highest) == 1 or highest[0][1] > highest[1][1] else None


@dataclass
class Game:
    key: Key
    io: GameIO
    settings: Settings
    players: list[str]
    phase: str = "lobby"
    round_number: int = 0
    roles: dict[str, str] = field(default_factory=dict)
    alive: set[str] = field(default_factory=set)
    wolf_votes: dict[str, str] = field(default_factory=dict)
    day_votes: dict[str, str] = field(default_factory=dict)
    seer_checks: set[str] = field(default_factory=set)
    last_action: float = field(default_factory=time.monotonic)
    whole_banned: bool = False
    banned: set[str] = field(default_factory=set)
    stage_task: asyncio.Task[None] | None = None
    idle_task: asyncio.Task[None] | None = None


class GameManager:
    def __init__(self, *, clock=time.monotonic, rng: random.Random | None = None) -> None:
        self.games: dict[Key, Game] = {}
        self.lock = asyncio.Lock()
        self.clock = clock
        self.rng = rng or random.SystemRandom()

    def _touch(self, game: Game) -> None:
        game.last_action = self.clock()
        self._cancel(game.idle_task)
        game.idle_task = asyncio.create_task(self._idle_timer(game))

    @staticmethod
    def _cancel(task: asyncio.Task[None] | None) -> None:
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _cleanup(self, game: Game) -> bool:
        if game.whole_banned:
            try:
                await game.io.whole_ban(False)
                game.whole_banned = False
            except Exception:
                LOG.exception("Could not lift whole-group ban for %s", game.key)
        for user_id in list(game.banned):
            try:
                await game.io.ban(user_id, 0)
                game.banned.discard(user_id)
            except Exception:
                LOG.exception("Could not unban %s in %s", user_id, game.key)
        return not game.whole_banned and not game.banned

    async def _close(self, game: Game) -> bool:
        self._cancel(game.stage_task)
        self._cancel(game.idle_task)
        if self.games.get(game.key) is game:
            del self.games[game.key]
        return await self._cleanup(game)

    async def _whole_ban(self, game: Game, enabled: bool) -> None:
        await game.io.whole_ban(enabled)
        game.whole_banned = enabled

    async def _ban_out(self, game: Game, user_id: str) -> None:
        await game.io.ban(user_id, BAN_SECONDS)
        game.banned.add(user_id)

    async def _announce(self, game: Game, message: str | list[dict[str, Any]]) -> None:
        try:
            await game.io.group(message)
        except Exception:
            await self._close(game)
            raise

    async def _idle_timer(self, game: Game) -> None:
        try:
            await asyncio.sleep(game.settings.inactivity_minutes * 60)
            async with self.lock:
                if self.games.get(game.key) is game and self.clock() - game.last_action >= game.settings.inactivity_minutes * 60:
                    cleaned = await self._close(game)
                    await game.io.group("本局因长时间无人进行有效操作，已自动结束。" + ("" if cleaned else " 部分禁言解除失败，请管理员手动处理。"))
        except asyncio.CancelledError:
            pass
        except Exception:
            LOG.exception("Werewolf inactivity timer failed")

    async def _stage_timer(self, game: Game, phase: str, seconds: int) -> None:
        try:
            await asyncio.sleep(seconds)
            async with self.lock:
                if self.games.get(game.key) is game and game.phase == phase:
                    await self._advance(game)
        except asyncio.CancelledError:
            pass
        except Exception:
            LOG.exception("Werewolf stage timer failed")

    async def _phase(self, game: Game, phase: str, message: str, minutes: int) -> None:
        self._cancel(game.stage_task)
        game.phase = phase
        await self._announce(game, message)
        game.stage_task = asyncio.create_task(self._stage_timer(game, phase, minutes * 60))

    async def create(self, key: Key, user_id: str, io: GameIO, settings: Settings) -> str:
        async with self.lock:
            if key in self.games:
                return "本群已有游戏；请先结束或重置。"
            try:
                if not await io.is_friend(user_id):
                    return "请先添加机器人为好友，再创建游戏。"
            except Exception:
                LOG.exception("Friend lookup failed")
                return "好友关系查询失败，请稍后重试。"
            game = Game(key=key, io=io, settings=settings, players=[user_id], last_action=self.clock())
            self.games[key] = game
            self._touch(game)
            return f"狼人杀报名开始。发起人已加入（1/{settings.player_count}）。其他玩家发送 /狼人杀 加入。"

    async def join(self, key: Key, user_id: str) -> str:
        async with self.lock:
            game = self.games.get(key)
            if not game:
                return "本群没有进行中的游戏。"
            if game.phase != "lobby":
                return "报名已结束。"
            if user_id in game.players:
                return "你已经报名。"
            try:
                if not await game.io.is_friend(user_id):
                    return "请先添加机器人为好友，再加入游戏。"
            except Exception:
                LOG.exception("Friend lookup failed")
                return "好友关系查询失败，请稍后重试。"
            game.players.append(user_id)
            self._touch(game)
            if len(game.players) == game.settings.player_count:
                success = await self._deal(game)
                return "报名已满，身份已私发，第一夜开始。" if success else "身份私信失败，本局已作废；请重新创建。"
            return f"加入成功（{len(game.players)}/{game.settings.player_count}）。"

    async def leave(self, key: Key, user_id: str) -> str:
        async with self.lock:
            game = self.games.get(key)
            if not game or game.phase != "lobby":
                return "只有报名阶段可以退出。"
            if user_id not in game.players:
                return "你尚未报名。"
            game.players.remove(user_id)
            if not game.players:
                await self._close(game)
                return "所有玩家已退出，报名结束。"
            self._touch(game)
            return f"已退出报名，当前 {len(game.players)}/{game.settings.player_count} 人。"

    async def status(self, key: Key) -> str:
        async with self.lock:
            game = self.games.get(key)
            if not game:
                return "本群没有进行中的游戏。"
            if game.phase == "lobby":
                return f"报名中：{len(game.players)}/{game.settings.player_count} 人。"
            return f"第 {game.round_number} 天，阶段：{PHASE_LABELS[game.phase]}；存活 {len(game.alive)} 人。"

    async def end(self, key: Key, private_user: str | None = None) -> str:
        async with self.lock:
            game = self.games.get(key)
            if not game:
                return "本群没有进行中的游戏。"
            if private_user is not None and private_user not in game.players:
                return "只有本局玩家可以私聊结束游戏。"
            cleaned = await self._close(game)
            return "本群狼人杀已结束，禁言已解除，可重新创建。" if cleaned else "本群狼人杀已结束，但部分禁言解除失败；请管理员手动处理。"

    async def _deal(self, game: Game) -> bool:
        roles = (["狼人"] * game.settings.wolf_count + ["预言家"] * game.settings.seer_count
                 + ["村民"] * (game.settings.player_count - game.settings.wolf_count - game.settings.seer_count))
        self.rng.shuffle(roles)
        game.roles = dict(zip(game.players, roles))
        game.alive = set(game.players)
        wolves = [player for player in game.players if game.roles[player] == "狼人"]
        try:
            wolf_names = {player: await self._name(game, player) for player in wolves}
            for player in game.players:
                role = game.roles[player]
                text = f"你在本局狼人杀中的身份：{role}。"
                if role == "狼人":
                    teammates = [
                        f"{wolf_names[other]}（QQ {other}）" if wolf_names[other] != f"QQ {other}" else wolf_names[other]
                        for other in wolves if other != player
                    ]
                    text += f" 狼人队友：{'、'.join(teammates)}。" if teammates else " 本局只有你一名狼人。"
                await game.io.private(player, text)
            await self._start_night(game)
            return True
        except Exception:
            LOG.exception("Dealing or opening night failed")
            await self._close(game)
            try:
                await game.io.group("开局失败（身份私信或群禁言操作），本局已作废。已收到身份的玩家请忽略此前私信。")
            except Exception:
                LOG.exception("Could not announce aborted deal")
            return False

    async def _name(self, game: Game, user_id: str) -> str:
        try:
            return await game.io.member_name(user_id)
        except Exception:
            LOG.warning("Could not resolve group nickname for %s", user_id, exc_info=True)
            return f"QQ {user_id}"

    async def _start_night(self, game: Game) -> None:
        game.round_number += 1
        game.wolf_votes.clear()
        game.seer_checks.clear()
        await self._whole_ban(game, True)
        await self._phase(game, "night", f"第 {game.round_number} 夜开始，已开启全员禁言。狼人私聊 /狼人杀 刀 <QQ号>，预言家私聊 /狼人杀 查验 <QQ号>。夜间 {game.settings.night_minutes} 分钟后结束。", game.settings.night_minutes)

    def _winner(self, game: Game) -> str | None:
        wolves = any(game.roles[p] == "狼人" for p in game.alive)
        good = any(game.roles[p] != "狼人" for p in game.alive)
        if not wolves:
            return "好人"
        if not good:
            return "狼人"
        return None

    async def _finish_if_won(self, game: Game) -> bool:
        winner = self._winner(game)
        if winner:
            cleaned = await self._close(game)
            await game.io.group(f"游戏结束，{winner}阵营获胜。" + (" 禁言已解除。" if cleaned else " 部分禁言解除失败，请管理员手动处理。"))
        return bool(winner)

    async def _advance(self, game: Game) -> None:
        try:
            await self._advance_step(game)
        except Exception:
            LOG.exception("Game phase transition failed for %s", game.key)
            if self.games.get(game.key) is game:
                await self._close(game)
            try:
                await game.io.group("群禁言或游戏流程操作失败，本局已结束。若禁言尚未解除，请管理员手动处理。")
            except Exception:
                LOG.exception("Could not announce aborted game")

    async def _advance_step(self, game: Game) -> None:
        if game.phase == "night":
            await self._whole_ban(game, False)
            target = unique_top(game.wolf_votes)
            if target:
                game.alive.remove(target)
            result = at_message("昨夜 ", target, " 出局。") if target else "昨夜无人出局。"
            await self._announce(game, result)
            if target:
                await self._ban_out(game, target)
            if await self._finish_if_won(game):
                return
            await self._phase(game, "discussion", f"全员禁言已解除。第 {game.round_number} 天讨论开始，{game.settings.discussion_minutes} 分钟后进入投票。", game.settings.discussion_minutes)
        elif game.phase == "discussion":
            game.day_votes.clear()
            await self._phase(game, "vote", f"讨论结束。存活玩家请在 {game.settings.vote_minutes} 分钟内发送 /狼人杀 投票 @某人。", game.settings.vote_minutes)
        elif game.phase == "vote":
            target = unique_top(game.day_votes)
            if target:
                game.alive.remove(target)
            await self._announce(game, at_message("投票结果：", target, " 出局。") if target else "投票平票或无人投票，无人出局。")
            if target:
                await self._ban_out(game, target)
            if not await self._finish_if_won(game):
                await self._start_night(game)

    async def advance(self, key: Key) -> None:
        """Advance the current phase (also useful for deterministic tests)."""
        async with self.lock:
            game = self.games.get(key)
            if game and game.phase != "lobby":
                await self._advance(game)

    async def expire_inactive(self, key: Key) -> None:
        async with self.lock:
            game = self.games.get(key)
            if game and self.clock() - game.last_action >= game.settings.inactivity_minutes * 60:
                cleaned = await self._close(game)
                await game.io.group("本局因长时间无人进行有效操作，已自动结束。" + ("" if cleaned else " 部分禁言解除失败，请管理员手动处理。"))

    async def vote(self, key: Key, user_id: str, target: str) -> str:
        async with self.lock:
            game = self.games.get(key)
            if not game or game.phase != "vote":
                return "当前不是白天投票阶段。"
            if user_id not in game.alive:
                return "只有存活玩家可以投票。"
            if target not in game.alive:
                return "目标不在本局存活名单中。"
            game.day_votes[user_id] = target
            self._touch(game)
            votes = Counter(game.day_votes.values())[target]
            try:
                name = await game.io.member_name(target)
            except Exception:
                LOG.warning("Could not resolve vote target nickname for %s", target, exc_info=True)
                name = "群昵称获取失败"
            if len(game.day_votes) == len(game.alive):
                await self._advance(game)
            return f"{name}：{votes}票"

    async def night_action(self, bot_id: str, user_id: str, role: str, target: str, group_hint: str | None = None) -> str:
        async with self.lock:
            matches = [g for g in self.games.values() if g.key[0] == bot_id and user_id in g.players]
            if group_hint:
                matches = [g for g in matches if g.key[1] == group_hint]
            if not matches:
                return "未找到你参加的对应群游戏。"
            if len(matches) > 1:
                return "你同时参加多局游戏，请在目标前加群号：/狼人杀 刀 <群号> <QQ号>。"
            game = matches[0]
            if game.phase != "night":
                return "当前不是夜间行动阶段。"
            if user_id not in game.alive or game.roles.get(user_id) != role:
                return "你不能执行该夜间行动。"
            if target not in game.alive:
                return "目标不在本局存活名单中。"
            if role == "狼人":
                if game.roles[target] == "狼人":
                    return "不能击杀狼人队友。"
                game.wolf_votes[user_id] = target
                result = f"击杀目标已记录：{await self._name(game, target)}。夜间结束前可更改。"
            else:
                try:
                    name = await self._name(game, target)
                    await game.io.private(user_id, f"查验结果：{name} 是{'狼人' if game.roles[target] == '狼人' else '好人'}。")
                except Exception:
                    LOG.exception("Seer result delivery failed")
                    return "查验结果私信失败，本次行动未记录，请重试。"
                game.seer_checks.add(user_id)
                result = "查验完成。"
            self._touch(game)
            wolves = {p for p in game.alive if game.roles[p] == "狼人"}
            seers = {p for p in game.alive if game.roles[p] == "预言家"}
            if wolves <= game.wolf_votes.keys() and seers <= game.seer_checks:
                await self._advance(game)
            return result

    async def shutdown(self) -> None:
        async with self.lock:
            for game in list(self.games.values()):
                await self._close(game)
