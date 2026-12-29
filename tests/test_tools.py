"""Run from the repository root with python -m unittest discover -s tests."""

import base64
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_qqtoolbox import avatar, history, pictures, segments


def row(mid, text="hello", **extra):
    return {
        "message_type": "group",
        "group_id": 30001,
        "message_id": mid,
        "time": 1700000000,
        "user_id": 10002,
        "sender": {"user_id": 10002, "card": "示例", "nickname": "Demo"},
        "message": [{"type": "text", "data": {"text": text}}],
        **extra,
    }


class HistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.chat = history.Chat("10001", "30001", True)
        self.bot = SimpleNamespace(call_action=AsyncMock())

    async def read(self, **kwargs):
        params = {
            "current": 999,
            "keyword": "",
            "sender": "",
            "limit": 20,
            "before_id": "",
            "since": "",
            "until": "",
        }
        return json.loads(
            await history.search(self.bot, self.chat, **(params | kwargs))
        )

    async def test_pagination_same_second_negative_ids_and_duplicates(self):
        self.bot.call_action.side_effect = [
            {"messages": [row(-11), row(-10), row(999)]},
            {"messages": [row(5), row(-12), row(-11)]},
        ]
        with patch.object(history, "PAGE", 3):
            result = await self.read(limit=3.0)
        self.assertEqual(
            [r["message_id"] for r in result["messages"]], ["-12", "-11", "-10"]
        )
        self.assertEqual(result["next_before_id"], "-12")
        self.bot.call_action.assert_awaited_with(
            "get_group_msg_history",
            self_id="10001",
            group_id=30001,
            count=3,
            reverse_order=True,
            message_id=-11,
        )

    async def test_filters_and_continuation(self):
        self.bot.call_action.return_value = {
            "data": {
                "messages": [
                    row(-21, "MATCH"),
                    row(22, "other"),
                    row(23, "match", time=1700000060),
                ]
            }
        }
        result = await self.read(
            keyword="match", sender="示", since="2023-11-15", until="2023-11-15 06:13"
        )
        self.assertEqual([r["message_id"] for r in result["messages"]], ["-21"])
        result = await self.read(sender="1000")
        self.assertEqual(result["messages"], [])
        self.assertEqual(result["next_before_id"], "-21")
        self.assertEqual(len((await self.read(sender="demo"))["messages"]), 3)

    async def test_scan_ceiling_and_no_progress(self):
        self.bot.call_action.side_effect = [
            {"messages": [row(i), row(i + 1)]} for i in [9, 8, 7, 6]
        ]
        with patch.object(history, "PAGE", 2):
            result = await self.read(keyword="missing")
        self.assertEqual(self.bot.call_action.await_count, 3)
        self.assertEqual(result["next_before_id"], "7")
        self.bot.call_action.side_effect = None
        self.bot.call_action.return_value = {"messages": [row(7)]}
        self.assertEqual((await self.read(before_id="7"))["next_before_id"], "")

    async def test_group_scope_and_single_message(self):
        self.bot.call_action.return_value = {
            "messages": [
                row(-1, "ok"),
                row(2, "wrong", group_id=30002),
                row(3, "wrong", self_id=10003),
                row(4, "wrong", message_type="private"),
            ]
        }
        self.assertEqual([r["text"] for r in (await self.read())["messages"]], ["ok"])
        for wrong in (row(1, group_id=30002), row(1, self_id=10003), row(2)):
            self.bot.call_action.return_value = wrong
            with self.assertRaises(history.QueryError):
                await pictures.message(None, self.bot, self.chat, "1", 1)

    async def test_private_scope(self):
        self.chat = history.Chat("10001", "10002", False)
        peer = row(-1, group_id=None, message_type="private")
        outgoing = dict(
            peer,
            message_id=-2,
            user_id=10001,
            sender={"user_id": 10001},
            target_id=10002,
        )
        bad = [
            dict(outgoing, target_id=10003),
            dict(outgoing, target_id=None),
            dict(peer, user_id=10003),
            dict(peer, target_id=10003),
            dict(peer, sub_type="group"),
            dict(peer, peer_id=10003),
            row(-5),
        ]
        for item in bad:
            self.assertIsNone(self.chat.record(item))
        self.bot.call_action.return_value = {"messages": [peer, outgoing, *bad]}
        self.assertEqual(
            [r["is_bot"] for r in (await self.read())["messages"]], [False, True]
        )
        self.bot.call_action.assert_awaited_with(
            "get_friend_msg_history",
            self_id="10001",
            user_id=10002,
            count=50,
            reverse_order=True,
        )

    async def test_bad_arguments_and_errors(self):
        for kw in (
            {"limit": 51},
            {"limit": True},
            {"before_id": "1x"},
            {"since": "yesterday"},
            {"since": "2026-02-01", "until": "2026-01-31"},
        ):
            with self.assertRaises(history.QueryError):
                await self.read(**kw)
        self.bot.call_action.assert_not_awaited()
        self.bot.call_action.return_value = {"status": "failed", "message": "sensitive"}
        with self.assertRaises(history.QueryError) as exc:
            await self.read()
        self.assertNotIn("sensitive", str(exc.exception))

    async def test_attachments_and_long_text(self):
        parts = [
            {"type": "reply", "data": {"id": -123}},
            {"type": "at", "data": {"qq": 10003}},
            {"type": "image", "data": {"url": "private", "file": "private"}},
            {"type": "json", "data": {"data": "private"}},
        ]
        self.assertEqual(segments.parse(parts).text, "[引用 -123]@10003[图片][卡片]")
        self.assertEqual(
            segments.parse("[CQ:image,file=private]文本").text, "[图片]文本"
        )
        self.bot.call_action.return_value = {
            "messages": [row(i, "a" * 2000) for i in range(1, 50)]
        }
        result = await self.read(limit=50)
        self.assertIn("已截断", result["messages"][0]["text"])
        self.assertLess(len(result["messages"]), 20)
        self.bot.call_action.return_value = row(-12, "b" * 2000)
        detail = json.loads(await pictures.message(None, self.bot, self.chat, "-12", 1))
        self.assertEqual(len(detail["messages"][0]["text"]), 2000)


class AvatarTests(unittest.IsolatedAsyncioTestCase):
    async def test_unique_group_member(self):
        group = history.Chat("10001", "30001", True)
        bot = SimpleNamespace(call_action=AsyncMock())
        rows = [
            {"user_id": 10002, "nickname": "Alice", "card": "One", "group_id": 30001},
            {"user_id": 10003, "nickname": "Bob", "card": "Alice", "group_id": 30001},
            {"user_id": 10004, "nickname": "Bob", "group_id": 30002},
        ]
        bot.call_action.return_value = rows
        self.assertEqual(await avatar.member(bot, group, "bob"), "10003")
        self.assertEqual(await avatar.member(bot, group, "One"), "10002")
        for target in ("Alice", "Ali", ""):
            with self.assertRaises(history.QueryError):
                await avatar.member(bot, group, target)
        with self.assertRaises(history.QueryError):
            await avatar.member(bot, history.Chat("10001", "10002", False), "Bob")

    async def test_image_and_origin(self):
        # Use a real decoder and a simulated HTTP transport.
        buf = io.BytesIO()
        Image.new("RGBA", (1024, 512), (30, 50, 70, 100)).save(buf, "PNG")

        async def chunks(_):
            yield buf.getvalue()

        client = MagicMock()
        response = client.get.return_value.__aenter__.return_value
        response.status = 200
        response.content_length = None
        response.content.iter_chunked = chunks
        for invalid in ("all", "1234", "10001&x=bad", "https://example.invalid/"):
            with self.assertRaises(history.QueryError):
                await avatar.view(client, invalid)
        client.get.assert_not_called()
        result = await avatar.view(client, "10002")
        image = result.content[1]
        self.assertFalse(client.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(image.mimeType, "image/jpeg")
        self.assertEqual(
            Image.open(io.BytesIO(base64.b64decode(image.data))).size, (768, 384)
        )
        response.content_length = avatar.MAX_BYTES + 1
        with self.assertRaises(history.QueryError):
            await avatar.view(client, "10002")
