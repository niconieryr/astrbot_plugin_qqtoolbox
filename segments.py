"""Normalize OneBot arrays and CQ strings without exposing attachment data."""

import html
import json
import re
from dataclasses import dataclass, field

TYPES = {
    "text": "文字",
    "image": "图片",
    "file": "文件",
    "link": "链接",
    "forward": "合并转发",
    "video": "视频",
    "voice": "语音",
    "sticker": "表情包",
    "face": "表情",
    "reply": "引用",
    "at": "提及",
    "card": "卡片",
}
TAGS = {
    **TYPES,
    "share": "分享",
    "dice": "骰子",
    "rps": "猜拳",
    "poke": "戳一戳",
    "location": "位置",
    "music": "音乐",
}
ALIASES = {
    "record": "voice",
    "mface": "sticker",
    "json": "card",
    "xml": "card",
    "markdown": "text",
}
LINK = re.compile(r"(?:https?://|www\.)[a-z0-9][^\s<>]*", re.IGNORECASE)


def filter_type(value):
    if not isinstance(value, str):
        return None
    key = value.strip().casefold()
    if not key or key == "all":
        return ""
    key = ALIASES.get(key, key)
    return next((k for k, v in TYPES.items() if key in (k, v)), None)


def message_id(value):
    text = str(value)
    return text if re.fullmatch(r"-?[1-9][0-9]{0,18}", text) else ""


def parts(raw):
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("data"), dict):
                yield str(item.get("type")), item["data"]
    elif isinstance(raw, str):
        # Split before decoding escaped brackets so literal CQ examples stay text.
        end = 0
        for match in re.finditer(r"\[CQ:(\w+)([^\]]*)\]", raw):
            if match.start() > end:
                yield "text", {"text": html.unescape(raw[end : match.start()])}
            data = {
                k: html.unescape(v) for k, v in re.findall(r",(\w+)=([^,]*)", match[2])
            }
            yield match[1], data
            end = match.end()
        if end < len(raw):
            yield "text", {"text": html.unescape(raw[end:])}


def shared_link(kind, data):
    """Read explicit share targets only, never image URLs or the full card."""
    if kind == "share":
        value = data.get("url")
    else:
        card = data.get("data")
        if isinstance(card, str) and len(card) <= 65536:
            try:
                card = json.loads(card)
            except (ValueError, RecursionError):
                return ""
        meta = card.get("meta") if isinstance(card, dict) else None
        if not isinstance(meta, dict):
            return ""
        for key in ("news", "detail_1", "detail"):
            obj = meta.get(key)
            if isinstance(obj, dict):
                value = obj.get("jumpUrl") or obj.get("qqdocurl") or obj.get("url")
                if isinstance(value, str) and LINK.fullmatch(value):
                    return value[:1024]
        return ""
    return value[:1024] if isinstance(value, str) and LINK.fullmatch(value) else ""


@dataclass
class Content:
    text: str = ""
    types: set[str] = field(default_factory=set)
    images: list[dict] = field(default_factory=list, repr=False)
    forwards: list[dict] = field(default_factory=list, repr=False)

    def summary(self, size):
        return {
            "types": sorted(self.types),
            "text": self.text
            if len(self.text) <= size
            else self.text[:size] + "…[已截断]",
        }


def parse(raw):
    result = Content()
    chunks = []
    for original, data in parts(raw):
        kind = ALIASES.get(original, original)
        result.types.add(kind if kind in TYPES else "other")
        label = TAGS.get(kind, "其他消息")
        if kind == "text":
            text = str(data.get("text") or data.get("content") or "")
            if LINK.search(text):
                result.types.add("link")
            chunks.append(text)
            continue
        if kind == "at":
            target = str(data.get("qq", ""))
            chunks.append(
                "@全体成员"
                if target == "all"
                else "@" + (target if target.isdecimal() else "成员")
            )
            continue
        if kind in ("reply", "face"):
            label += " " + message_id(data.get("id"))
        elif kind == "file":
            name = data.get("name") or data.get("file_name")
            if isinstance(name, str) and name and not re.search(r"[/\\\r\n]", name):
                label += " " + name[:200]
        elif kind == "image" or original == "mface":
            result.images.append(data)
            if kind == "image" and str(data.get("sub_type", 0)) == "1":
                result.types.add("sticker")
        elif kind == "forward":
            result.forwards.append(data)
        elif original in ("share", "json"):
            link = shared_link(original, data)
            if link:
                result.types.add("link")
                label += " " + link
        chunks.append("[" + label + "]")
    result.text = "".join(chunks) or "[无文字内容]"
    return result
