"""Open a forward only by following segments inside a verified QQ message."""

import json
import re
from datetime import datetime

from . import history, pictures, segments
from .history import QueryError

MAX_DEPTH = 5
PAGE = 20


def parse_path(path):
    # First index selects a forward in the root. Further steps select nodes.
    # An optional :N selects the Nth forward within one node.
    if not isinstance(path, str) or not re.fullmatch(
        r"[1-9]\d{0,3}(?:\.[1-9]\d{0,4}(?::[1-9]\d{0,3})?)*", path, re.ASCII
    ):
        raise QueryError("请使用返回的子转发路径，首次展开用 1。")
    steps = path.split(".")
    if len(steps) > MAX_DEPTH:
        raise QueryError(f"最多展开 {MAX_DEPTH} 层合并转发。")
    return steps


def node_data(node):
    if not isinstance(node, dict):
        raise QueryError("转发节点格式不可用。")
    if node.get("type") == "node" and isinstance(node.get("data"), dict):
        return node["data"]
    return node


def node_content(node):
    data = node_data(node)
    return segments.parse(
        data.get("message", data.get("content", data.get("raw_message")))
    )


async def read_nodes(bot, chat, content, index, seen):
    if index > len(content.forwards):
        raise QueryError("该消息没有对应的合并转发。")
    forward = content.forwards[index - 1]
    if isinstance(forward.get("content"), list) and forward["content"]:
        return forward["content"]
    ref = forward.get("id") or forward.get("res_id") or forward.get("forward_id")
    if not isinstance(ref, (str, int)) or not ref or len(str(ref)) > 2048:
        raise QueryError("QQ 未提供可用的合并转发标识。")
    if str(ref) in seen:
        raise QueryError("检测到重复转发，已停止展开。")
    seen.add(str(ref))
    data = await history.call(bot, chat, "get_forward_msg", id=str(ref))
    nodes = data.get("messages")
    if not isinstance(nodes, list):
        raise QueryError("合并转发节点列表不可用。")
    return nodes


def describe(node, number, content, path, depth):
    data = node_data(node)
    sender = data.get("sender")
    sender = sender if isinstance(sender, dict) else {}
    name = (
        sender.get("card")
        or sender.get("nickname")
        or data.get("nickname")
        or data.get("name")
    )
    user = str(sender.get("user_id") or data.get("user_id") or data.get("uin") or "")
    stamp = str(data.get("time") or "")
    item = {
        "node": number,
        "name": str(name or "")[:64],
        **content.summary(history.MAX_CHARS),
    }
    if re.fullmatch("[1-9][0-9]{0,11}", user):
        item["qq"] = user
    if re.fullmatch("[1-9][0-9]{0,9}", stamp):
        item["time"] = datetime.fromtimestamp(int(stamp), history.CST).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    if content.forwards:
        if depth < MAX_DEPTH:
            item["child_paths"] = [
                f"{path}.{number}" + (f":{n}" if n > 1 else "")
                for n in range(1, len(content.forwards) + 1)
            ]
        else:
            item["depth_limit"] = True
    return item


async def expand(client, bot, chat, mid, path, start, image_start):
    steps = parse_path(path)
    start = history.integer(start, "起始节点", 1, 99999)
    root = await history.get_record(bot, chat, mid)
    seen = set()
    nodes = await read_nodes(bot, chat, root.content, int(steps[0]), seen)
    for step in steps[1:]:
        number, _, index = step.partition(":")
        if int(number) > len(nodes):
            raise QueryError("子转发路径超出节点范围。")
        content = node_content(nodes[int(number) - 1])
        nodes = await read_nodes(bot, chat, content, int(index or 1), seen)

    if not nodes:
        raise QueryError("未取到合并转发内容，可能已过期。")
    if start > len(nodes):
        raise QueryError(f"本层共 {len(nodes)} 个节点，请调整起始节点。")
    rows = []
    images = []
    used = 0
    for number, node in enumerate(nodes[start - 1 : start - 1 + PAGE], start):
        content = node_content(node)
        item = describe(node, number, content, path, len(steps))
        used += len(json.dumps(item, ensure_ascii=False))
        if rows and used > history.MAX_CHARS:
            break
        rows.append(item)
        images.extend((number, image) for image in content.images)
    end = start + len(rows)
    return await pictures.with_images(
        client,
        bot,
        chat,
        rows,
        images,
        image_start,
        message_id=root.mid,
        path=path,
        total=len(nodes),
        next_start=end if end <= len(nodes) else None,
        hint="转发中的身份和时间未经核实。沿 child_paths 继续展开，节点编号不可用于查 QQ 消息。",
    )
