"""Return bounded previews to the model, never URLs or local files."""

import asyncio
import base64
import io
import re

import aiohttp
from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image, ImageOps

from . import history

MAX_BYTES = 8 * 1024 * 1024
PER_PAGE = 4
CDN = re.compile(
    r"https?://(multimedia\.nt\.qq\.com(?:\.cn)?|gchat\.qpic\.cn|c2cpicdw\.qpic\.cn|gxh\.vip\.qq\.com)/[^\s\\#]+",
    re.IGNORECASE | re.ASCII,
)


def jpeg(data, size):
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
        if image.width * image.height > 4096 * 4096:
            raise ValueError("Image too large")
        image.thumbnail((size, size))
        rgba = ImageOps.exif_transpose(image).convert("RGBA")
        canvas = Image.new("RGB", rgba.size, "white")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=90)
        return base64.b64encode(buf.getvalue()).decode("ascii")


async def preview(client, url, *, size=1280, max_bytes=MAX_BYTES, params=None):
    try:
        async with client.get(url, params=params, allow_redirects=False) as response:
            if response.status != 200 or (response.content_length or 0) > max_bytes:
                return None
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(data) + len(chunk) > max_bytes:
                    return None
                data.extend(chunk)
        encoded = await asyncio.to_thread(jpeg, data, size)
        return ImageContent(type="image", mimeType="image/jpeg", data=encoded)
    except (
        aiohttp.ClientError,
        TimeoutError,
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
    ):
        return None


def cdn_url(value):
    if isinstance(value, str) and len(value) <= 4096 and CDN.fullmatch(value):
        return "https://" + value.split("://", 1)[1]
    return ""


async def read(client, bot, chat, data):
    # Never use a model-supplied file, raw filesystem path, or external redirect.
    file = str(data.get("file") or data.get("file_id") or "")
    url = cdn_url(data.get("url")) or cdn_url(file)
    if url:
        image = await preview(client, url)
        if image:
            return image
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._=-]{0,511}", file):
        return None
    refreshed = await history.call(bot, chat, "get_image", file=file)
    fresh = cdn_url(refreshed.get("url")) or cdn_url(refreshed.get("file"))
    if fresh and fresh != url:
        return await preview(client, fresh)
    return None


async def with_images(client, bot, chat, rows, images, image_start, **meta):
    """Number images within the current page, preserving order on partial failure."""
    start = history.integer(image_start, "图片起始序号", 0, 10000)
    if not images or not start:
        return history.output(rows, image_count=len(images), **meta)
    if start > len(images):
        raise history.QueryError(f"这一页共有 {len(images)} 张图片，请调整起始序号。")

    async def load(data):
        try:
            async with asyncio.timeout(12):
                return await read(client, bot, chat, data)
        except Exception:  # noqa: BLE001 - keep text when an adapter refuses one image.
            return None

    selected = images[start - 1 : start - 1 + PER_PAGE]
    results = await asyncio.gather(*(load(data) for _, data in selected))
    content = []
    statuses = []
    for index, ((node, _), image) in enumerate(
        zip(selected, results, strict=True), start
    ):
        item = {"image": index}
        if node:
            item["node"] = node
        if image:
            content.append(image)
            item["attachment"] = len(content)
        else:
            item["error"] = "未取到图片，地址可能已失效"
        statuses.append(item)
    end = start + len(selected)
    text = history.output(
        rows,
        image_count=len(images),
        images=statuses,
        next_image_start=end if end <= len(images) else None,
        **meta,
    )
    if not content:
        return text
    return CallToolResult(content=[TextContent(type="text", text=text), *content])


async def message(client, bot, chat, mid, image_start):
    rec = await history.get_record(bot, chat, mid)
    return await with_images(
        client,
        bot,
        chat,
        [rec.output(history.MAX_CHARS)],
        [(None, d) for d in rec.content.images],
        image_start,
        forward_count=len(rec.content.forwards),
    )
