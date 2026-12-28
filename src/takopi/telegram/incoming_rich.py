"""Extract visible content from Telegram RichMessage blocks for agent prompts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

PhotoHandler = Callable[[list], str]


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_text(part) for part in value)
    if not isinstance(value, dict):
        return ""
    if value.get("type") == "button":
        return _text(value.get("button"))
    label = _text(
        value.get("text") or value.get("alternative_text") or value.get("expression")
    )
    url = value.get("url")
    if isinstance(url, str) and url and url != label:
        return f"[{label}]({url})" if label else url
    return label


def _blocks(value: object, photo: PhotoHandler | None) -> str:
    if not isinstance(value, list):
        return ""
    return "\n\n".join(
        filter(None, (_block(b, photo) for b in value if isinstance(b, dict)))
    )


def _block(block: dict, photo: PhotoHandler | None) -> str:
    kind = block.get("type")
    text = _text(block)
    if kind == "heading" and text:
        size = block.get("size")
        level = size if isinstance(size, int) and 1 <= size <= 6 else 1
        return "#" * level + " " + text
    if kind == "pre" and text:
        return f"```\n{text}\n```"
    if kind == "divider":
        return "---"
    lines = [_text(block.get("summary")), text, _blocks(block.get("blocks"), photo)]
    sizes = block.get("photo")
    if kind == "photo" and photo and isinstance(sizes, list):
        lines.append(photo(sizes))
    items = block.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and (body := _blocks(item.get("blocks"), photo)):
                label = _text(item.get("label")) or "-"
                if item.get("has_checkbox"):
                    label = "- [x]" if item.get("is_checked") else "- [ ]"
                lines.append(f"{label} {body}")
    rows = block.get("cells")
    if isinstance(rows, list):
        lines.extend(
            " | ".join(_text(cell) for cell in row)
            for row in rows
            if isinstance(row, list) and row
        )
    buttons = block.get("buttons")
    if isinstance(buttons, list):
        lines.extend(_text(button) for button in buttons)
    caption = block.get("caption")
    lines.extend((_text(caption), _text(block.get("credit"))))
    if isinstance(caption, dict):
        lines.append(_text(caption.get("credit")))
    result = "\n".join(filter(None, lines))
    if kind in ("blockquote", "expandable_blockquote", "pullquote"):
        return "\n".join("> " + line for line in result.splitlines())
    return result


def rich_message_text(
    message: dict | None, photo: PhotoHandler | None = None
) -> str | None:
    if not message:
        return None
    text = _blocks(message.get("blocks"), photo).strip()
    # Article content must not dispatch a bot command.
    if text.startswith("/"):
        return "> " + text
    return text or None
