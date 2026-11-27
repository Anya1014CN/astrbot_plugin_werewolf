import asyncio
import random
import unittest

from engine import BAN_SECONDS, GameManager, Settings, allowed, unique_top
from onebot import OneBotIO, command_parts, mentioned_user


class FakeIO:
    def __init__(self, friends=None, fail_friend=False, fail_private=None, fail_whole=False, fail_ban=False):
        self.friends = set(friends or [])
        self.fail_friend = fail_friend
        self.fail_private = fail_private
        self.fail_whole = fail_whole
        self.fail_ban = fail_ban
        self.groups = []
        self.privates = []
        self.events = []

    async def is_friend(self, user_id):
        await asyncio.sleep(0)
        if self.fail_friend:
            raise RuntimeError("lookup failed")
        return user_id in self.friends

    async def member_name(self, user_id):
        return f"群昵称{user_id}"

    async def group(self, message):
        self.groups.append(message)
        self.events.append(("group", message))

    async def private(self, user_id, message):
        if user_id == self.fail_private:
            raise RuntimeError("send failed")
        self.privates.append((user_id, message))

    async def whole_ban(self, enabled):
        self.events.append(("whole", enabled))
        if enabled and self.fail_whole:
            raise RuntimeError("whole ban failed")

    async def ban(self, user_id, seconds):
        self.events.append(("ban", user_id, seconds))
        if seconds and self.fail_ban:
            raise RuntimeError("ban failed")


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 0.0
        self.manager = GameManager(clock=lambda: self.now, rng=random.Random(3))
        self.settings = Settings()
        self.key = ("bot", "group")
        self.io = FakeIO(friends={"1", "2", "3", "4"})

    async def asyncTearDown(self):
        await self.manager.shutdown()

    async def start(self, key=None, io=None):
        key = key or self.key
        io = io or self.io
        await self.manager.create(key, "1", io, self.settings)
        for user_id in ("2", "3", "4"):
            await self.manager.join(key, user_id)
        return self.manager.games[key]

    async def test_friend_check_and_single_game_per_group(self):
        self.assertIn("添加", await self.manager.create(self.key, "9", self.io, self.settings))
        self.assertNotIn(self.key, self.manager.games)
        self.io.fail_friend = True
        self.assertIn("查询失败", await self.manager.create(self.key, "1", self.io, self.settings))
        self.io.fail_friend = False
        await self.manager.create(self.key, "1", self.io, self.settings)
        self.assertIn("已有游戏", await self.manager.create(self.key, "2", self.io, self.settings))
        self.assertIn("添加", await self.manager.join(self.key, "9"))
        self.assertEqual(self.manager.games[self.key].players, ["1"])

    async def test_concurrent_join_deals_once_and_keeps_roles_private(self):
        await self.manager.create(self.key, "1", self.io, self.settings)
        results = await asyncio.gather(*(self.manager.join(self.key, uid) for uid in ("2", "3", "4", "4")))
        game = self.manager.games[self.key]
        self.assertEqual(len(game.players), 4)
        self.assertEqual(game.phase, "night")
        self.assertEqual(len(self.io.privates), 4)
        solo_wolf = next(uid for uid, role in game.roles.items() if role == "狼人")
        self.assertIn("本局只有你一名狼人", next(text for uid, text in self.io.privates if uid == solo_wolf))
        self.assertTrue(any("已报名" in result or "报名已满" in result for result in results))
        self.assertFalse(any("身份：" in msg for msg in self.io.groups))

    async def test_private_send_failure_aborts_game(self):
        self.io.fail_private = "4"
        await self.manager.create(self.key, "1", self.io, self.settings)
        for uid in ("2", "3"):
            await self.manager.join(self.key, uid)
        self.assertIn("作废", await self.manager.join(self.key, "4"))
        self.assertNotIn(self.key, self.manager.games)
        self.assertIn("作废", self.io.groups[-1])

    async def test_moderation_permission_failure_aborts_game(self):
        self.io.fail_whole = True
        await self.manager.create(self.key, "1", self.io, self.settings)
        for uid in ("2", "3", "4"):
            await self.manager.join(self.key, uid)
        self.assertNotIn(self.key, self.manager.games)
        self.assertIn("开局失败", self.io.groups[-1])

    async def test_player_ban_failure_aborts_game_after_announcement(self):
        game = await self.start()
        wolf = next(uid for uid, role in game.roles.items() if role == "狼人")
        victim = next(uid for uid, role in game.roles.items() if role == "村民")
        game.wolf_votes[wolf] = victim
        self.io.fail_ban = True
        await self.manager.advance(self.key)
        self.assertNotIn(self.key, self.manager.games)
        self.assertEqual(self.io.events[-2][0], "ban")
        self.assertIn("本局已结束", self.io.groups[-1])

    async def test_parallel_groups_private_routing(self):
        first = await self.start()
        second_key = ("bot", "other")
        second_io = FakeIO(friends={"1", "2", "3", "4"})
        second = await self.start(second_key, second_io)
        player = next(uid for uid, role in first.roles.items() if role == "狼人")
        target = next(uid for uid, role in first.roles.items() if role == "村民")
        self.assertIn("加群号", await self.manager.night_action("bot", player, "狼人", target))
        self.assertIn("已记录", await self.manager.night_action("bot", player, "狼人", target, "group"))
        self.assertEqual(first.wolf_votes[player], target)
        self.assertEqual(second.wolf_votes, {})

    async def test_night_day_vote_and_wins(self):
        game = await self.start()
        wolf = next(uid for uid, role in game.roles.items() if role == "狼人")
        seer = next(uid for uid, role in game.roles.items() if role == "预言家")
        village = next(uid for uid, role in game.roles.items() if role == "村民")
        self.assertIn("不能执行", await self.manager.night_action("bot", village, "狼人", seer))
        self.assertIn("查验完成", await self.manager.night_action("bot", seer, "预言家", wolf))
        self.assertTrue(any(uid == seer and f"群昵称{wolf} 是狼人" in msg for uid, msg in self.io.privates))
        self.assertIn(f"群昵称{village}", await self.manager.night_action("bot", wolf, "狼人", village))
        self.assertEqual(game.phase, "discussion")
        self.assertNotIn(village, game.alive)
        self.assertFalse(game.whole_banned)
        self.assertEqual(game.banned, {village})
        night_report = next(message for message in self.io.groups if isinstance(message, list))
        self.assertEqual(night_report[1], {"type": "at", "data": {"qq": village}})
        self.assertFalse(any(village in segment["data"].get("text", "") for segment in night_report))
        unmute_at = self.io.events.index(("whole", False))
        report_at = self.io.events.index(("group", night_report))
        ban_at = self.io.events.index(("ban", village, BAN_SECONDS))
        self.assertLess(unmute_at, report_at)
        self.assertLess(report_at, ban_at)
        await self.manager.advance(self.key)
        self.assertIn("只有存活", await self.manager.vote(self.key, village, wolf))
        for uid in list(game.alive):
            await self.manager.vote(self.key, uid, wolf)
        self.assertNotIn(self.key, self.manager.games)
        self.assertIn("好人阵营获胜", self.io.groups[-1])
        self.assertIn(("ban", village, 0), self.io.events)
        self.assertIn(("ban", wolf, 0), self.io.events)
        vote_report = [message for message in self.io.groups if isinstance(message, list)][-1]
        self.assertEqual(vote_report[1], {"type": "at", "data": {"qq": wolf}})

    async def test_wolves_receive_other_wolf_names(self):
        self.settings = Settings(player_count=5, wolf_count=2)
        self.io.friends.add("5")
        await self.manager.create(self.key, "1", self.io, self.settings)
        for uid in ("2", "3", "4", "5"):
            await self.manager.join(self.key, uid)
        game = self.manager.games[self.key]
        wolves = [uid for uid, role in game.roles.items() if role == "狼人"]
        for wolf in wolves:
            message = next(text for uid, text in self.io.privates if uid == wolf)
            teammate = next(uid for uid in wolves if uid != wolf)
            self.assertIn(f"狼人队友：群昵称{teammate}（QQ {teammate}）", message)
            self.assertNotIn(f"群昵称{wolf}（QQ {wolf}）", message)

    async def test_wolf_win_and_ties_and_no_votes(self):
        game = await self.start()
        wolf = next(uid for uid, role in game.roles.items() if role == "狼人")
        villagers = [uid for uid, role in game.roles.items() if role != "狼人"]
        game.wolf_votes[wolf] = villagers[0]
        await self.manager.advance(self.key)
        await self.manager.advance(self.key)
        await self.manager.advance(self.key)
        self.assertIn("无人出局", self.io.groups[-2])
        self.assertEqual(game.phase, "night")
        for victim in villagers[1:]:
            game.wolf_votes[wolf] = victim
            await self.manager.advance(self.key)
            if self.key not in self.manager.games:
                break
            await self.manager.advance(self.key)
            await self.manager.advance(self.key)
        self.assertNotIn(self.key, self.manager.games)
        self.assertIn("狼人阵营获胜", self.io.groups[-1])
        self.assertIsNone(unique_top({"a": "1", "b": "2"}))

    async def test_timeout_exit_and_restart_shutdown(self):
        await self.manager.create(self.key, "1", self.io, self.settings)
        self.assertIn("退出", await self.manager.leave(self.key, "1"))
        self.assertNotIn(self.key, self.manager.games)
        await self.manager.create(self.key, "1", self.io, self.settings)
        self.now = 60 * 60
        await self.manager.expire_inactive(self.key)
        self.assertNotIn(self.key, self.manager.games)
        self.assertIn("自动结束", self.io.groups[-1])
        await self.manager.create(self.key, "1", self.io, self.settings)
        await self.manager.shutdown()
        self.assertFalse(self.manager.games)

    async def test_inactivity_and_shutdown_lift_whole_ban(self):
        await self.start()
        self.now = 60 * 60
        await self.manager.expire_inactive(self.key)
        self.assertEqual(self.io.events[-2], ("whole", False))
        self.assertIn("自动结束", self.io.groups[-1])
        await self.start()
        await self.manager.shutdown()
        self.assertEqual(self.io.events[-1], ("whole", False))

    async def test_stage_timer_and_day_tie(self):
        game = await self.start()
        self.assertIn("阶段：夜晚", await self.manager.status(self.key))
        await self.manager._stage_timer(game, "night", 0)
        self.assertEqual(game.phase, "discussion")
        self.assertIn("阶段：白天讨论", await self.manager.status(self.key))
        await self.manager._stage_timer(game, "discussion", 0)
        self.assertEqual(game.phase, "vote")
        self.assertIn("阶段：白天投票", await self.manager.status(self.key))
        players = list(game.alive)
        self.assertEqual(await self.manager.vote(self.key, players[0], players[1]), f"群昵称{players[1]}：1票")
        self.assertEqual(await self.manager.vote(self.key, players[2], players[3]), f"群昵称{players[3]}：1票")
        await self.manager._stage_timer(game, "vote", 0)
        self.assertEqual(len(game.alive), 4)
        self.assertEqual(game.phase, "night")

    async def test_vote_tally_updates_after_changing_vote(self):
        game = await self.start()
        await self.manager.advance(self.key)
        await self.manager.advance(self.key)
        voters = list(game.alive)
        target = voters[2]
        other = voters[1]
        self.assertEqual(await self.manager.vote(self.key, voters[0], target), f"群昵称{target}：1票")
        self.assertEqual(await self.manager.vote(self.key, other, target), f"群昵称{target}：2票")
        self.assertEqual(await self.manager.vote(self.key, voters[0], other), f"群昵称{other}：1票")
        self.assertEqual(await self.manager.vote(self.key, voters[0], target), f"群昵称{target}：2票")

    async def test_end_releases_group_slot(self):
        game = await self.start()
        wolf = next(uid for uid, role in game.roles.items() if role == "狼人")
        victim = next(uid for uid, role in game.roles.items() if role == "村民")
        game.wolf_votes[wolf] = victim
        await self.manager.advance(self.key)
        self.assertIn("已结束", await self.manager.end(self.key))
        self.assertIn(("ban", victim, 0), self.io.events)
        self.assertNotIn(self.key, self.manager.games)
        self.assertIn("报名开始", await self.manager.create(self.key, "1", self.io, self.settings))

    async def test_ending_at_night_lifts_whole_ban(self):
        await self.start()
        self.assertIn(("whole", True), self.io.events)
        self.assertIn("只有本局玩家", await self.manager.end(self.key, private_user="999"))
        self.assertIn(self.key, self.manager.games)
        self.assertIn("已结束", await self.manager.end(self.key, private_user="1"))
        self.assertEqual(self.io.events[-1], ("whole", False))

    async def test_day_vote_announced_before_ban(self):
        game = await self.start()
        await self.manager.advance(self.key)
        await self.manager.advance(self.key)
        target = next(uid for uid, role in game.roles.items() if role == "村民")
        game.day_votes = {game.players[0]: target}
        await self.manager.advance(self.key)
        report = next(message for message in reversed(self.io.groups) if isinstance(message, list))
        self.assertEqual(report[1]["data"]["qq"], target)
        self.assertLess(self.io.events.index(("group", report)), self.io.events.index(("ban", target, BAN_SECONDS)))

    async def test_config_and_access_lists(self):
        self.assertFalse(allowed("1", ["2"], []))
        self.assertTrue(allowed("1", ["1"], ["1"]))
        self.assertFalse(allowed("1", [], ["1"]))
        self.assertTrue(allowed("1", [], []))
        self.assertTrue(allowed("1", [""], []))
        with self.assertRaises(ValueError):
            Settings.from_mapping({"player_count": 4, "wolf_count": 3, "seer_count": 1})


class FakeBot:
    def __init__(self):
        self.calls = []
        self.friends = [{"user_id": 42}]
        self.members = {42: {"card": "群名片", "nickname": "QQ昵称"}}

    async def call_action(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if action == "get_group_member_info":
            return self.members[kwargs["user_id"]]
        return self.friends

    async def send_group_msg(self, **kwargs):
        self.calls.append(("group", kwargs))

    async def send_private_msg(self, **kwargs):
        self.calls.append(("private", kwargs))


class OneBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_friend_and_send_routing(self):
        bot = FakeBot()
        io = OneBotIO(bot, "7", "8")
        self.assertTrue(await io.is_friend("42"))
        self.assertFalse(await io.is_friend("43"))
        await io.group("public")
        await io.private("42", "secret")
        self.assertEqual(bot.calls[-1][1]["self_id"], 7)
        self.assertEqual(bot.calls[-1][1]["user_id"], 42)
        self.assertEqual(bot.calls[-1][1]["message"], [{"type": "text", "data": {"text": "secret"}}])
        self.assertEqual(bot.calls[-2][1]["group_id"], 8)
        self.assertEqual(await io.member_name("42"), "群名片")
        self.assertEqual(bot.calls[-1][1]["group_id"], 8)
        self.assertTrue(bot.calls[-1][1]["no_cache"])
        bot.members[42]["card"] = ""
        self.assertEqual(await io.member_name("42"), "QQ昵称")

    async def test_moderation_actions(self):
        bot = FakeBot()
        io = OneBotIO(bot, "7", "8")
        await io.whole_ban(True)
        await io.whole_ban(False)
        await io.ban("42", BAN_SECONDS)
        await io.ban("42", 0)
        self.assertEqual(bot.calls[0], ("set_group_whole_ban", {"group_id": 8, "enable": True, "self_id": 7}))
        self.assertEqual(bot.calls[1], ("set_group_whole_ban", {"group_id": 8, "enable": False, "self_id": 7}))
        self.assertEqual(bot.calls[2], ("set_group_ban", {"group_id": 8, "user_id": 42, "duration": BAN_SECONDS, "self_id": 7}))
        self.assertEqual(bot.calls[3], ("set_group_ban", {"group_id": 8, "user_id": 42, "duration": 0, "self_id": 7}))

    async def test_plain_command_parts(self):
        self.assertEqual(command_parts("狼人杀"), [])
        self.assertEqual(command_parts("/狼人杀 查验 123 456"), ["查验", "123", "456"])
        self.assertEqual(command_parts("创建"), ["创建"])

    async def test_mention_segments(self):
        self.assertEqual(mentioned_user([{"type": "at", "data": {"qq": "42"}}]), "42")
        self.assertEqual(mentioned_user([{"type": "at", "data": {"qq": "7"}}, {"type": "at", "data": {"qq": "42"}}], "7"), "42")
        self.assertIsNone(mentioned_user([{"type": "at", "data": {"qq": "42"}}, {"type": "at", "data": {"qq": "43"}}]))
        self.assertIsNone(mentioned_user([{"type": "text", "data": {"text": "@42"}}]))

    async def test_failed_onebot_result_is_not_treated_as_success(self):
        bot = FakeBot()
        bot.friends = {"status": "failed", "retcode": 100, "data": []}
        with self.assertRaises(RuntimeError):
            await OneBotIO(bot, "7", "8").is_friend("42")
