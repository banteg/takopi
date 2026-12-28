import msgspec

from takopi.telegram.api_schemas import Update
from takopi.telegram.parsing import parse_incoming_update
from takopi.telegram.types import TelegramIncomingMessage


def _update(blocks: list, **fields: object) -> Update:
    return msgspec.convert(
        {
            "update_id": 1,
            "message": {
                "message_id": 7,
                "chat": {"id": 42, "type": "private"},
                "rich_message": {"blocks": blocks},
                **fields,
            },
        },
        type=Update,
    )


def test_forwarded_rich_message() -> None:
    article = _update(
        [
            {"type": "heading", "size": 2, "text": "News"},
            {
                "type": "paragraph",
                "text": [
                    "Read ",
                    {
                        "type": "url",
                        "url": "https://example.org",
                        "text": {"type": "bold", "text": "this"},
                    },
                ],
            },
            {
                "type": "list",
                "items": [{"blocks": [{"type": "paragraph", "text": "one"}]}],
            },
            {
                "type": "table",
                "cells": [
                    [{"text": "A"}, {"text": "B"}],
                    [{"text": "1"}, {"text": "2"}],
                ],
            },
            {"type": "photo", "caption": {"text": "View", "credit": "Sam"}},
            {"type": "future"},
        ],
        forward_date=123,
        message_thread_id=3,
    )
    assert parse_incoming_update(article, chat_id=41) is None
    msg = parse_incoming_update(article, chat_id=42)
    assert isinstance(msg, TelegramIncomingMessage)
    assert msg.thread_id == 3
    assert (
        msg.text
        == "## News\n\nRead [this](https://example.org)\n\n- one\n\nA | B\n1 | 2\n\nView\nSam"
    )


def test_reply_and_plain_text_precedence() -> None:
    blocks = [
        {
            "type": "details",
            "summary": "Summary",
            "blocks": [
                {
                    "type": "blockquote",
                    "blocks": [{"type": "paragraph", "text": "Hello"}],
                }
            ],
        }
    ]
    msg = parse_incoming_update(
        _update(
            blocks,
            text="plain",
            reply_to_message={"message_id": 6, "rich_message": {"blocks": blocks}},
        )
    )
    assert isinstance(msg, TelegramIncomingMessage)
    assert msg.text == "plain"
    assert msg.reply_to_text == "Summary\n> Hello"


def test_empty_and_command_like_articles() -> None:
    assert (
        parse_incoming_update(
            _update([{"type": "photo"}, {"type": "table", "cells": 42}])
        )
        is None
    )
    msg = parse_incoming_update(_update([{"type": "paragraph", "text": " /cancel"}]))
    assert isinstance(msg, TelegramIncomingMessage)
    assert msg.text == "> /cancel"
