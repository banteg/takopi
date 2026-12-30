"""Deliver explicit Codex output links once, before rich/plain rendering."""

from __future__ import annotations

import os
import re
import secrets
import stat
from pathlib import Path
from urllib.parse import unquote

from anyio.to_thread import run_sync

from ..runner_bridge import FinalRenderer, IncomingMessage
from ..transport import RenderedMessage
from ..settings import TelegramTransportSettings
from .client import BotClient
from .files import deny_reason
from .render import _MD_RENDERER
from .rich_message import markdown_has_gfm_table, rich_limit_exceeded

_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\(sandbox:([^()\n]+)\)")


def _protect_examples(answer: str, marker: str) -> str:
    """Keep code examples out of both upload discovery and link replacement."""
    lines = answer.splitlines(keepends=True)
    for token in _MD_RENDERER.parse(answer):
        if not token.map:
            continue
        start, end = token.map
        if token.type in {"fence", "code_block"}:
            for i in range(start, end):
                lines[i] = lines[i].replace("sandbox:", marker)
        elif token.type == "inline" and "`" in token.content:
            text = re.sub(
                r"(`+)(.+?)\1",
                lambda m: m[0].replace("sandbox:", marker),
                "".join(lines[start:end]),
                flags=re.DOTALL,
            )
            lines[start:end] = text.splitlines(keepends=True)
    return "".join(lines)


def _read(directory: Path, name: str, limit: int) -> bytes:
    folder = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError
        data = stream.read(limit + 1)
        if not data or len(data) > limit:
            raise ValueError
        return data


def _photo(name: str, data: bytes) -> bool:
    if len(data) > 10 * 1024 * 1024:
        return False
    suffix = Path(name).suffix.lower()
    return (
        (suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"))
        or (suffix in {".jpg", ".jpeg"} and data.startswith(b"\xff\xd8\xff"))
        or (suffix == ".webp" and data.startswith(b"RIFF") and data[8:12] == b"WEBP")
    )


def _media_type(name: str, data: bytes) -> str | None:
    if _photo(name, data):
        return "photo"
    suffix = Path(name).suffix.lower()
    if suffix == ".mp4" and data[4:8] == b"ftyp":
        return "video"
    if suffix == ".gif" and data.startswith((b"GIF87a", b"GIF89a")):
        return "animation"
    if suffix == ".mp3" and data.startswith(
        (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")
    ):
        return "audio"
    if suffix == ".m4a" and data[4:8] == b"ftyp":
        return "audio"
    if (
        suffix in {".ogg", ".opus"}
        and data.startswith(b"OggS")
        and b"OpusHead" in data[:64]
    ):
        return "voice_note"
    return None


def attachment_handler(bot: BotClient, settings: TelegramTransportSettings):
    files = settings.files
    root = files.outputs_dir
    # The update loop filters senders before queueing. Jobs no longer carry sender IDs.
    if not (
        files.enabled
        and root is not None
        and os.name == "posix"
        and settings.allowed_user_ids
        and set(settings.allowed_user_ids) <= set(files.allowed_user_ids)
    ):
        return None

    def prepare(msg: IncomingMessage):
        directory = root / f"takopi-{secrets.token_hex(16)}"
        hint = (
            f"[Telegram: for requested files only, create {directory} and place final "
            f"outputs there. Use [label](sandbox:{directory}/filename) in your final "
            "answer. Takopi uploads them automatically. Do not link files already sent. "
            "For a slideshow put one photo/video link per line without blank lines. "
            "For a collage use one line or table. Separate groups with a blank line. "
            "Use <details><summary>Title</summary>...</details> for long notes and a copy fence for short snippets.]"
        )

        async def deliver(answer: str, render: FinalRenderer) -> RenderedMessage:
            media: dict[str, tuple[str, str, bytes]] = {}
            results: dict[str, str | None] = {}
            remaining = files.max_download_bytes

            async def document(path: str, name: str, data: bytes) -> None:
                try:
                    sent = await bot.send_document(
                        chat_id=int(msg.channel_id),
                        filename=name,
                        content=data,
                        reply_to_message_id=int(msg.message_id),
                        message_thread_id=int(msg.thread_id)
                        if msg.thread_id is not None
                        else None,
                    )
                    if (
                        sent
                        and sent.message_id > 0
                        and sent.chat.id == msg.channel_id
                        and sent.message_thread_id == msg.thread_id
                    ):
                        chat = str(sent.chat.id)
                        results[path] = (
                            f"https://t.me/c/{chat[4:]}/{sent.message_id}"
                            if chat.startswith("-100")
                            else ""
                        )
                except Exception:  # noqa: BLE001
                    # An ambiguous upload must not be retried on rich message fallback.
                    return

            marker = f"protected-{secrets.token_hex(16)}:"
            answer = _protect_examples(answer, marker)
            for match in _LINK.finditer(answer):
                path = unquote(match[2])
                if path in results or len(results) >= 10:
                    continue
                results[path] = None
                name = path.rsplit("/", 1)[-1]
                if (
                    path != f"{directory}/{name}"
                    or not name
                    or name.startswith(".")
                    or not name.isprintable()
                    or "\\" in name
                    or deny_reason(Path(name), files.deny_globs)
                ):
                    continue
                try:
                    data = await run_sync(_read, directory, name, remaining)
                    remaining -= len(data)
                    kind = _media_type(name, data)
                    if settings.rich_messages != "off" and kind:
                        media[path] = (kind, name, data)
                    else:
                        await document(path, name, data)
                except (OSError, ValueError):
                    continue

            def replace(match: re.Match[str]) -> str:
                label = match[1] or "File"
                url = results.get(unquote(match[2]))
                if url is None:
                    return f"{label} (delivery unconfirmed)"
                return f"[{label}]({url})" if url else f"{label} (attached)"

            async def fallback() -> RenderedMessage:
                for path, (_, name, data) in media.items():
                    await document(path, name, data)
                return render(_LINK.sub(replace, answer).replace(marker, "sandbox:"))

            if not media:
                return await fallback()

            # Media blocks belong between paragraphs, including after a table.
            shown = set()
            uploads = {}
            paragraphs = []
            galleries = []
            inputs = []

            def label(match: re.Match[str]) -> str:
                path = unquote(match[2])
                if path not in media:
                    return replace(match)
                if path not in shown:
                    key = f"pic{len(uploads)}"
                    kind, name, data = media[path]
                    uploads[key] = (name, data)
                    inputs.append(
                        {"id": key, "media": {"type": kind, "media": f"attach://{key}"}}
                    )
                    shown.add(path)
                    scheme = {"animation": "video", "voice_note": "audio"}.get(
                        kind, kind
                    )
                    group.append(f"![](tg://{scheme}?id={key})")
                return match[1] or "Media"

            for paragraph in answer.split("\n\n"):
                group = []
                caption = _LINK.sub(label, paragraph)
                lines = paragraph.splitlines()
                if group and len(lines) == 3 and markdown_has_gfm_table(paragraph):
                    headers = [
                        cell.strip() for cell in lines[0].strip().strip("|").split("|")
                    ]
                    cells = lines[2].strip().strip("|").split("|")
                    if (
                        len(headers) == len(cells) == len(group)
                        and all(headers)
                        and all(_LINK.fullmatch(cell.strip()) for cell in cells)
                    ):
                        caption = " · ".join(headers)
                paragraphs.append(caption)
                if len(group) > 1 and all(
                    item.startswith(("![](tg://photo", "![](tg://video"))
                    for item in group
                ):
                    gallery = "\n".join(group)
                    slides = len(lines) == len(group) and all(
                        _LINK.fullmatch(line.strip()) for line in lines
                    )
                    galleries.append(
                        (gallery, "tg-slideshow" if slides else "tg-collage")
                    )
                    paragraphs.append(gallery)
                else:
                    paragraphs.extend(group)

            message = render("\n\n".join(paragraphs).replace(marker, "sandbox:"))
            rich = message.extra.get("rich_message")
            if not rich:
                return await fallback()
            for gallery, tag in galleries:
                rich["markdown"] = rich["markdown"].replace(
                    gallery, f"<{tag}>\n\n{gallery}\n\n</{tag}>", 1
                )
            if rich_limit_exceeded(rich["markdown"]):
                return await fallback()
            rich["media"] = inputs
            rich["_uploads"] = uploads
            message.extra["media_fallback"] = fallback
            return message

        return hint, deliver

    return prepare
