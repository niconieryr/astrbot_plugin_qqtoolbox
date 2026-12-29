"""Synthetic OneBot histories, forwards and CDN responses."""

import base64
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astrbot_plugin_qqtoolbox import forwards, history, pictures, segments
from test_tools import row


def segment(kind, **data):
    return {"type": kind, "data": data}


def image(**kwargs):
    return segment("image", **kwargs)


def forward(ref):
    return segment("forward", id=ref)


def result(value):
    return json.loads(value if isinstance(value, str) else value.content[0].text)


class ReadbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.chat = history.Chat("10001", "30001", True)
        self.api = AsyncMock()
        self.bot = SimpleNamespace(call_action=self.api)
        self.client = MagicMock()
        self.url = "https://multimedia.nt.qq.com.cn/download?fileid=redacted"
        buf = io.BytesIO()
        Image.new("RGBA", (1600, 800), "blue").save(buf, "PNG")

        async def chunks(_):
            yield buf.getvalue()

        self.response = self.client.get.return_value.__aenter__.return_value
        self.response.status = 200
        self.response.content_length = None
        self.response.content.iter_chunked = chunks

    async def search(self, kind, keyword="", sender=""):
        data = await history.search(
            self.bot, self.chat, "", keyword, sender, 20, "", "", "", kind
        )
        return result(data)["messages"]

    async def test_filter_real_segments_and_filename(self):
        mixed = row(
            2, message=[segment("text", text="照片"), image(url=self.url, sub_type=1)]
        )
        self.api.return_value = {
            "messages": [
                row(1, "[图片]"),
                mixed,
                row(3, message=[segment("file", name="课程.pdf", url=self.url)]),
                row(4, "https://example.invalid/notes"),
                row(5, message=[forward("hidden")]),
            ]
        }
        self.assertEqual(
            await self.search("image", "照片", "10002"), await self.search("表情包")
        )
        self.assertEqual((await self.search("图片"))[0]["message_id"], "2")
        self.assertEqual(
            (await self.search("file", "pdf"))[0]["text"], "[文件 课程.pdf]"
        )
        self.assertEqual([x["message_id"] for x in await self.search("link")], ["4"])
        self.assertEqual([x["message_id"] for x in await self.search("forward")], ["5"])
        self.assertNotIn("redacted", str(await self.search("")))
        with self.assertRaises(history.QueryError):
            await self.search("unknown")

    async def test_cq_and_card_links(self):
        data = segments.parse(
            "&#91;CQ:image,file=fake&#93;[CQ:record,file=a][CQ:forward,id=token]"
        )
        self.assertEqual(data.types, {"text", "forward", "voice"})
        self.assertNotIn("token", data.text)
        card = {
            "meta": {
                "news": {
                    "jumpUrl": "https://example.invalid/story",
                    "preview": "secret",
                }
            }
        }
        data = segments.parse([segment("json", data=json.dumps(card))])
        self.assertEqual(data.types, {"card", "link"})
        self.assertNotIn("secret", data.text)
        self.assertIn("story", data.text)
        self.assertNotIn("link", segments.parse([image(url=self.url)]).types)

    async def test_context_same_second_anchor_inclusive(self):
        self.api.side_effect = [
            row(-2),
            {"messages": [row(4), row(3, group_id=10004), row(1), row(-2)]},
            {"messages": [row(-2), row(-3), row(-3), row(5)]},
        ]
        data = result(await history.context(self.bot, self.chat, "-2", 3, 3.0))
        self.assertEqual(
            [r["message_id"] for r in data["messages"]], ["4", "1", "-2", "-3", "5"]
        )
        self.assertEqual(
            (data["before"], data["after"], data["center_id"]), (2, 2, "-2")
        )
        self.assertEqual(
            self.api.await_args_list[1:],
            [
                call(
                    "get_group_msg_history",
                    self_id="10001",
                    group_id=30001,
                    message_id=-2,
                    count=4,
                    reverse_order=older,
                )
                for older in (True, False)
            ],
        )

    async def test_private_context_one_side_and_range(self):
        chat = history.Chat("10001", "10002", False)
        center = row(1, message_type="private", group_id=None)
        self.api.side_effect = [
            center,
            {
                "messages": [
                    dict(center, message_id=2),
                    dict(center, message_id=3, target_id=10004),
                ]
            },
        ]
        data = result(await history.context(self.bot, chat, "1", 0, 2))
        self.assertEqual([r["message_id"] for r in data["messages"]], ["1", "2"])
        self.assertEqual(self.api.await_args.args[0], "get_friend_msg_history")
        for bad in (True, -1, 21, 1.4):
            with self.assertRaises(history.QueryError):
                await history.context(self.bot, chat, "1", bad, 0)
        self.assertEqual(self.api.await_count, 2)

    async def test_foreign_root_never_fetches_neighbors_forward_or_image(self):
        self.api.return_value = row(
            1, group_id=30002, message=[image(url=self.url), forward("not-ours")]
        )
        with self.assertRaises(history.QueryError):
            await history.context(self.bot, self.chat, "1", 5, 5)
        with self.assertRaises(history.QueryError):
            await self.expand()
        with self.assertRaises(history.QueryError):
            await self.message()
        self.assertEqual(
            self.api.await_args_list,
            [call("get_msg", message_id=1, self_id="10001")] * 3,
        )
        self.client.get.assert_not_called()

    async def message(self, start=1):
        return await pictures.message(self.client, self.bot, self.chat, "1", start)

    async def expand(self, path="1", start=1):
        return await forwards.expand(
            self.client, self.bot, self.chat, "1", path, start, 1
        )

    async def test_image_page_positions_and_omissions(self):
        self.api.return_value = row(
            1, message=[image(file="file:///tmp/local"), *[image(url=self.url)] * 4]
        )
        self.assertEqual(result(await self.message(0))["image_count"], 5)
        self.client.get.assert_not_called()
        value = await self.message()
        meta = result(value)
        self.assertEqual(len(value.content), 4)
        self.assertIn("error", meta["images"][0])
        self.assertEqual(meta["images"][1], {"image": 2, "attachment": 1})
        self.assertEqual(meta["next_image_start"], 5)
        self.assertNotIn("redacted", str(meta))
        tail = await self.message(5)
        self.assertIsNone(result(tail)["next_image_start"])
        self.assertEqual(
            Image.open(io.BytesIO(base64.b64decode(tail.content[1].data))).size,
            (1280, 640),
        )
        self.assertFalse(self.client.get.call_args.kwargs["allow_redirects"])

    async def test_image_refresh_and_size_limit(self):
        self.api.side_effect = [
            row(1, message=[image(file="test.png")]),
            {"url": self.url},
        ]
        self.assertEqual((await self.message()).content[1].mimeType, "image/jpeg")
        self.api.assert_awaited_with("get_image", self_id="10001", file="test.png")
        self.api.side_effect = None
        self.api.return_value = row(1, message=[image(url=self.url)])
        self.response.content_length = pictures.MAX_BYTES + 1
        self.assertIn("error", result(await self.message())["images"][0])
        self.response.content_length = None
        self.response.status = 302
        self.assertIn("error", result(await self.message())["images"][0])

    async def test_only_qq_cdn(self):
        for url in [
            "file:///a",
            "http://127.0.0.1/test",
            "https://gchat.qpic.cn@evil.invalid/a",
            "https://gchat.qpic.cn.evil.invalid/a",
            "https://gchat.qpic.cn:9090/a",
            "https://gchat.qpic.cn\\@evil.invalid/a",
        ]:
            self.assertFalse(pictures.cdn_url(url))
        self.assertEqual(
            pictures.cdn_url("http://gchat.qpic.cn/p"), "https://gchat.qpic.cn/p"
        )

    async def test_nested_forward_node_images_and_ids(self):
        root = row(1, message=[forward("outer")])
        first = {"messages": [row(42), row(43, message=[forward("inner")])]}
        inner = {
            "messages": [
                {
                    "type": "node",
                    "data": {"nickname": "样例", "content": [image(url=self.url)]},
                }
            ]
        }
        self.api.side_effect = [root, first, root, first, inner]
        top = result(await self.expand())
        self.assertEqual(top["messages"][1]["child_paths"], ["1.2"])
        self.assertNotIn("message_id", top["messages"][0])
        value = await self.expand("1.2")
        self.assertEqual(value.content[1].type, "image")
        self.assertEqual(result(value)["images"][0]["node"], 1)
        self.assertEqual(result(value)["messages"][0]["name"], "样例")
        self.api.assert_awaited_with("get_forward_msg", id="inner", self_id="10001")

    async def test_forward_paging_depth_and_cycle(self):
        for invalid in ("0", "1.0", "arbitrary-ref", "1.1.1.1.1.1"):
            with self.assertRaises(history.QueryError):
                await self.expand(invalid)
        self.api.assert_not_awaited()
        root = row(1, message=[forward("outer")])
        data = {"messages": [row(i) for i in range(21)]}
        self.api.side_effect = [root, data, root, data, root, {"messages": [root]}]
        self.assertEqual(result(await self.expand())["next_start"], 21)
        self.assertEqual(result(await self.expand(start=21))["messages"][0]["node"], 21)
        with self.assertRaisesRegex(history.QueryError, "重复"):
            await self.expand("1.1")
        self.assertEqual(self.api.await_count, 6)
