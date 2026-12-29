"""QQ工具箱 — read-only OneBot tools for AstrBot."""

import asyncio
import re
from contextlib import asynccontextmanager

import aiohttp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import At, Reply
from astrbot.api.platform import MessageType
from astrbot.api.star import Context, Star

from . import avatar, forwards, history, pictures
from .history import Chat, QueryError


def chat_for(event):
    if event.get_platform_name() not in ("aiocqhttp", "onebot"):
        raise QueryError("仅支持 QQ OneBot 会话。")
    bot = str(event.get_self_id())
    group = event.get_message_type() == MessageType.GROUP_MESSAGE
    if group:
        peer = str(event.get_group_id() or "")
    elif event.is_private_chat() and not event.get_group_id():
        peer = str(event.get_sender_id())
        raw = getattr(event.message_obj, "raw_message", None)
        if (
            peer != str(event.get_session_id())
            or bot == peer
            or (isinstance(raw, dict) and raw.get("sub_type") == "group")
        ):
            raise QueryError("无法确认当前好友会话。")
    else:
        raise QueryError("仅支持 QQ 群聊和好友私聊。")
    if not all(re.fullmatch(r"[1-9][0-9]{0,11}", value) for value in (bot, peer)):
        raise QueryError("当前消息缺少可用的 QQ 身份信息。")
    return Chat(bot, peer, group)


def reply_to(event):
    for part in event.get_messages() or []:
        if isinstance(part, Reply):
            return part
    raise QueryError("当前消息没有引用，请指定明确的目标。")


def anchor(event, message_id):
    return str(reply_to(event).id) if message_id == "reply" else message_id


def who(event, target):
    if not isinstance(target, (int, str)):
        raise QueryError("请指定 QQ 号或当前消息中的对象。")
    target = str(target).strip()
    if target == "sender":
        return str(event.get_sender_id())
    if target == "bot":
        return str(event.get_self_id())
    if target == "reply":
        uid = str(reply_to(event).sender_id or "")
        if not uid.isdecimal() or uid == "0":
            raise QueryError("引用消息缺少作者信息，请指定 QQ 号。")
        return uid
    if target == "mention":
        ids = {
            str(part.qq)
            for part in event.get_messages() or []
            if isinstance(part, At)
            and str(part.qq).isdecimal()
            and str(part.qq) != str(event.get_self_id())
        }
        if len(ids) != 1:
            raise QueryError("没有唯一的被 @ 成员（不含机器人），请明确指定 QQ 号。")
        return ids.pop()
    return target


class QQToolbox(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.config = config if config is not None else {}
        self.slots = asyncio.Semaphore(4)
        self.client = None

    async def initialize(self):
        self.client = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=6),
            cookie_jar=aiohttp.DummyCookieJar(),
        )

    async def terminate(self):
        if self.client:
            await self.client.close()

    def client_for(self, event, chat, *, history_access=True):
        if history_access and not self.config.get(
            "group_history" if chat.group else "private_history", True
        ):
            raise QueryError("当前会话未启用 QQ 聊天记录查询。")
        bot = getattr(event, "bot", None)
        if bot is None:
            platform = self.context.get_platform_inst(event.get_platform_id())
            if platform and platform.meta().name in ("aiocqhttp", "onebot"):
                bot = platform.get_client()
        if not callable(getattr(bot, "call_action", None)):
            raise QueryError("当前会话没有可用的 QQ 连接。")
        return bot

    @asynccontextmanager
    async def reading(self):
        try:
            async with asyncio.timeout(25), self.slots:
                yield
        except QueryError:
            raise
        except TimeoutError:
            raise QueryError("QQ 查询超时，请稍后再试。") from None
        except Exception as exc:  # noqa: BLE001 - never echo adapter payloads to the model
            logger.warning("QQ toolbox read failed (%s)", type(exc).__name__)
            raise QueryError("QQ 查询失败，记录可能已失效或接口不可用。") from None

    @filter.llm_tool(name="qq_history")
    async def qq_history(
        self,
        event: AstrMessageEvent,
        keyword: str = "",
        sender: str = "",
        limit: int = 20,
        before_id: str = "",
        since: str = "",
        until: str = "",
        message_type: str = "",
    ):
        """查当前 QQ 群或好友私聊的历史，含机器人发言、真实消息 ID、时间、作者和内容。可按类型和关键词组合查找。看图用 qq_message，展开转发用 qq_forward，上下文用 qq_context。按时间从旧到新返回最近的匹配项。一次最多扫描 3 页，筛选时间不跳页。未找到且有 next_before_id 时可继续向前翻，不能据此断言从未发生。不要用 AstrBot 本地群历史的编号。

        Args:
            keyword(string): 可选，消息内容中的字面关键词，留空不限。
            sender(string): 可选，发送者 QQ 号、群名片或昵称片段。sender 指提问者，mention 指唯一被 @ 的成员，reply 指引用作者，bot 指你自己。
            limit(number): 可选，最多返回 1 至 50 条，默认 20。
            before_id(string): 可选，上页 next_before_id 或 QQ 消息 ID，保留负号，不含该条。reply 从引用消息往前查。
            since(string): 可选，开始时间，北京时间 YYYY-MM-DD 或 YYYY-MM-DD HH:MM。
            until(string): 可选，截止时间，格式同 since，日期包含当天。
            message_type(string): 可选，单种类型 image 图片、file 文件、link 链接、forward 合并转发、video 视频、voice 语音、sticker 表情包、face 表情、text 文字、reply 引用、at 提及、card 卡片。
        """
        try:
            async with self.reading():
                chat = chat_for(event)
                bot = self.client_for(event, chat)
                return await history.search(
                    bot,
                    chat,
                    getattr(event.message_obj, "message_id", ""),
                    keyword,
                    who(event, sender),
                    limit,
                    anchor(event, before_id),
                    since,
                    until,
                    message_type,
                )
        except QueryError as exc:
            return str(exc)

    @filter.llm_tool(name="qq_message")
    async def qq_message(
        self, event: AstrMessageEvent, message_id: str = "reply", image_start: int = 1
    ):
        """回看当前 QQ 会话的一条消息、长文或图片。默认附上最多 4 张图片供你查看。合并转发请用 qq_forward。

        Args:
            message_id(string): reply 代表当前引用，也可填 qq_history 或 qq_context 返回的真实消息 ID，保留负号。
            image_start(number): 从第几张图开始，默认 1，填 0 只看文字。更多图片用返回的 next_image_start。
        """
        try:
            async with self.reading():
                chat = chat_for(event)
                bot = self.client_for(event, chat)
                return await pictures.message(
                    self.client, bot, chat, anchor(event, message_id), image_start
                )
        except QueryError as exc:
            return str(exc)

    @filter.llm_tool(name="qq_context")
    async def qq_context(
        self,
        event: AstrMessageEvent,
        message_id: str = "reply",
        before: int = 5,
        after: int = 5,
    ):
        """查当前 QQ 会话一条消息的前后文，含该条，按时间从旧到新排列。以 center_id 标记中心。看图或长文请再用 qq_message。

        Args:
            message_id(string): 当前引用用 reply，或提供 qq_history 返回的真实 QQ 消息 ID，保留负号。
            before(number): 前面几条，0 到 20，默认 5。
            after(number): 后面几条，0 到 20，默认 5。
        """
        try:
            async with self.reading():
                chat = chat_for(event)
                bot = self.client_for(event, chat)
                return await history.context(
                    bot, chat, anchor(event, message_id), before, after
                )
        except QueryError as exc:
            return str(exc)

    @filter.llm_tool(name="qq_forward")
    async def qq_forward(
        self,
        event: AstrMessageEvent,
        message_id: str = "reply",
        path: str = "1",
        start: int = 1,
        image_start: int = 1,
    ):
        """展开当前 QQ 会话的合并转发，查看文字和图片。遇到嵌套转发，保持原 message_id 并用 child_paths 中的路径继续，最多 5 层。

        Args:
            message_id(string): 当前引用用 reply，或提供外层消息的真实 QQ 消息 ID。不要填节点编号或资源 ID。
            path(string): 首次用 1，若原消息有多个转发可选对应序号。深入时用返回的 child_paths 之一，例如 1.3。
            start(number): 从第几个节点开始，默认 1。翻页用 next_start，最多每页 20 个节点。
            image_start(number): 本页从第几张图开始，默认 1，每次最多 4 张。续看用 next_image_start，填 0 只看文字。
        """
        try:
            async with self.reading():
                chat = chat_for(event)
                bot = self.client_for(event, chat)
                return await forwards.expand(
                    self.client,
                    bot,
                    chat,
                    anchor(event, message_id),
                    path,
                    start,
                    image_start,
                )
        except QueryError as exc:
            return str(exc)

    @filter.llm_tool(name="qq_avatar")
    async def qq_avatar(self, event: AstrMessageEvent, target: str = "sender"):
        """查看指定用户的 QQ 头像图片，用于描述头像或辨认画面。只交给你看，不发送给聊天对象。不要猜 QQ 号。

        Args:
            target(string): sender 查看提问者（默认），mention 查看唯一被 @ 的成员（不含你），reply 查看引用作者，bot 查看你自己，或指定纯数字 QQ 号。群内可用 name:完整群名片或昵称，需唯一匹配。
        """
        try:
            async with self.reading():
                chat = chat_for(event)
                if not self.config.get("avatar", True):
                    raise QueryError("未启用 QQ 头像查看。")
                uid = who(event, target)
                if uid.startswith("name:"):
                    bot = self.client_for(event, chat, history_access=False)
                    uid = await avatar.member(bot, chat, uid[5:])
                return await avatar.view(self.client, uid)
        except QueryError as exc:
            return str(exc)
