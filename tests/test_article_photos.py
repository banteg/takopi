import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from takopi.config import ProjectConfig, ProjectsConfig
from takopi.runners.mock import Return, ScriptRunner
from takopi.settings import TelegramFilesSettings
from takopi.telegram.api_models import File
from takopi.telegram.api_schemas import decode_update
from takopi.telegram.bridge import run_main_loop
from takopi.telegram.parsing import parse_incoming_update
from takopi.telegram.types import TelegramIncomingMessage
from takopi.transport_runtime import TransportRuntime
from tests.telegram_fakes import FakeBot, FakeTransport, _make_router, make_cfg


def incoming(mid, **fields):
    message = {
        "message_id": mid,
        "chat": {"id": 123, "type": "private"},
        "from": {"id": 7, "is_bot": False},
        **fields,
    }
    update = decode_update(json.dumps({"update_id": mid, "message": message}))
    parsed = parse_incoming_update(update)
    assert isinstance(parsed, TelegramIncomingMessage)
    return parsed


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["direct", "comment", "denied", "disabled"])
async def test_article_photos(tmp_path: Path, kind: str, monkeypatch):
    bot = FakeBot()
    get_file = AsyncMock(side_effect=[File(file_path="photos/x.jpg"), None])
    download = AsyncMock(return_value=b"photo bytes")
    monkeypatch.setattr(bot, "get_file", get_file)
    monkeypatch.setattr(bot, "download_file", download)
    runner = ScriptRunner([Return(answer="ok")], engine="codex")
    runtime = TransportRuntime(
        router=_make_router(runner),
        projects=ProjectsConfig(
            projects={
                "proj": ProjectConfig(
                    alias="proj", path=tmp_path, worktrees_dir=Path(".worktrees")
                )
            },
            default_project="proj",
        ),
    )
    cfg = replace(
        make_cfg(FakeTransport(), runner, forward_coalesce_s=0.02),
        bot=bot,
        runtime=runtime,
        files=TelegramFilesSettings(
            enabled=kind != "disabled",
            auto_put_mode="prompt",
            allowed_user_ids=[8] if kind == "denied" else [7],
        ),
    )
    article = {
        "blocks": [
            {"type": "paragraph", "text": "Before"},
            {
                "type": "photo",
                "photo": [
                    {"file_id": "small", "width": 1, "height": 1},
                    {"file_id": "big", "width": 20, "height": 10},
                ],
                "caption": {"text": "A"},
            },
            {
                "type": "details",
                "summary": "More",
                "blocks": [
                    {
                        "type": "photo",
                        "photo": [{"file_id": "missing", "width": 2, "height": 2}],
                    }
                ],
            },
            {"type": "paragraph", "text": "After"},
        ]
    }

    async def poller(_cfg):
        if kind == "comment":
            yield incoming(1, text="Explain")
            # Another sender cannot use this prompt to upload photos.
            yield replace(
                incoming(3, rich_message=article, forward_date=123), sender_id=8
            )
        yield incoming(
            2,
            rich_message=article,
            forward_date=123 if kind == "comment" else None,
        )

    await run_main_loop(cfg, poller)
    assert len(runner.calls) == 1
    text = runner.calls[0][0]
    assert "Before" in text and "After" in text
    if kind == "comment":
        assert text.startswith("Explain")
    if kind in {"denied", "disabled"}:
        get_file.assert_not_called()
        assert "unavailable article photos: 2" in text
        return
    assert [c.args[0] for c in get_file.await_args_list] == ["big", "missing"]
    files = list((tmp_path / "incoming").glob("*.jpg"))
    assert len(files) == 1 and files[0].read_bytes() == b"photo bytes"
    assert text.index("Before") < text.index(files[0].name) < text.index("After")
    assert f"[uploaded file: incoming/{files[0].name}]" in text
    assert "unavailable article photos: 1" in text
