from unittest.mock import AsyncMock

import pytest

from takopi.runner_bridge import ExecBridgeConfig, IncomingMessage, handle_message
from takopi.runners.mock import Return, ScriptRunner
from takopi.settings import TelegramFilesSettings, TelegramTransportSettings
from takopi.telegram import attachments
from takopi.telegram.api_schemas import Chat, Message
from takopi.telegram.bridge import TelegramPresenter
from tests.test_exec_bridge import FakeTransport, _return_runner


@pytest.fixture
def settings(tmp_path):
    return TelegramTransportSettings(
        bot_token="test",
        chat_id=-100123,
        allowed_user_ids=[42],
        rich_messages="auto",
        files=TelegramFilesSettings(
            enabled=True, allowed_user_ids=[42], outputs_dir=tmp_path
        ),
    )


def test_outputs_are_opt_in(settings):
    settings.files.outputs_dir = None
    assert attachments.attachment_handler(AsyncMock(), settings) is None
    with pytest.raises(ValueError, match="absolute path"):
        TelegramFilesSettings.model_validate({"outputs_dir": "relative"})


def test_permissions(settings):
    settings.allowed_user_ids.append(43)
    assert attachments.attachment_handler(AsyncMock(), settings) is None
    settings.allowed_user_ids.clear()
    assert attachments.attachment_handler(AsyncMock(), settings) is None


@pytest.mark.anyio
async def test_table_and_download(tmp_path, monkeypatch, settings):
    monkeypatch.setattr(attachments.secrets, "token_hex", lambda _: "turn")
    directory = tmp_path / "takopi-turn"
    directory.mkdir()
    bot = AsyncMock()
    bot.send_document.side_effect = [
        Message(i, Chat(-100123, "supergroup"), message_thread_id=7) for i in (27, 28)
    ]
    for name in ("app.html", "screen.png"):
        (directory / name).write_bytes(b"output")
    transport = FakeTransport()
    cfg = ExecBridgeConfig(
        transport,
        TelegramPresenter(rich_messages="auto"),
        True,
        attachments.attachment_handler(bot, settings),
    )
    image = f"![screen](sandbox:{directory}/screen.png)"
    answer = f"[download](sandbox:{directory}/app.html)\n\n| A | B |\n|---|---|\n| {image} | {image} |"
    await handle_message(
        cfg,
        runner=_return_runner(answer=answer),
        incoming=IncomingMessage(-100123, 17, "send", thread_id=7),
        resume_token=None,
    )
    assert bot.send_document.await_count == 2
    assert bot.send_document.await_args.kwargs == {
        "chat_id": -100123,
        "filename": "screen.png",
        "content": b"output",
        "reply_to_message_id": 17,
        "message_thread_id": 7,
    }
    message = transport.send_calls[-1]["message"]
    rich = message.extra["rich_message"]["markdown"]
    assert rich.count("[screen](https://t.me/c/123/28)") == 2
    assert "[download](https://t.me/c/123/27)" in rich
    assert "sandbox:" not in str(message)


@pytest.mark.anyio
async def test_isolation_and_failed_receipts(tmp_path, monkeypatch, settings):
    bot = AsyncMock()
    bot.send_document.side_effect = [
        TimeoutError(),
        None,
        Message(9, Chat(-100123, "supergroup"), message_thread_id=8),
    ]
    prepare = attachments.attachment_handler(bot, settings)
    msg = IncomingMessage(-100123, 17, "send", thread_id=7)
    hint, deliver = prepare(msg)
    directory = tmp_path / hint.split("create ")[1].split(" ")[0]
    directory.mkdir()
    outside = tmp_path / "other"
    outside.write_bytes(b"private")
    (directory / "link").symlink_to(outside)
    (directory / "hard").hardlink_to(outside)
    for name in ("a", "b", "c", "key.pem"):
        (directory / name).write_bytes(b"output")
    links = " ".join(
        f"[x](sandbox:{directory}/{name})"
        for name in (
            "link",
            "hard",
            "%2e%2e/other",
            "key.pem",
            "missing",
            "a",
            "a",
            "b",
            "c",
        )
    )
    example = f"```\n{links}\n```\n`{links}`"
    assert await deliver(example, str) == example
    bot.send_document.assert_not_awaited()
    _, other = prepare(msg)
    assert (await other(links, str)).count("delivery unconfirmed") == 9
    assert (await deliver(links, str)).count("delivery unconfirmed") == 9
    assert bot.send_document.await_count == 3


@pytest.mark.anyio
@pytest.mark.parametrize("engine", ["codex", "claude", "opencode", "pi"])
async def test_inline_gallery_and_rejected_upload(
    tmp_path, monkeypatch, settings, engine
):
    from takopi.telegram.bridge import TelegramTransport
    from takopi.transport import SendOptions

    monkeypatch.setattr(attachments.secrets, "token_hex", lambda _: "photos")
    directory = tmp_path / "takopi-photos"
    directory.mkdir()
    bot = AsyncMock()
    chat = Chat(-100123, "supergroup")
    bot.send_document.side_effect = [Message(i, chat, 7) for i in range(10, 14)]
    names = ["app.zip", "home.png", "cost.jpg", "dark.webp"]
    for name, data in zip(
        names,
        [b"zip", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF1234WEBP"],
        strict=True,
    ):
        (directory / name).write_bytes(data)
    doc, a, b, dark = [f"[{name}](sandbox:{directory}/{name})" for name in names]
    answer = f"{doc}\n\n| A | B |\n|---|---|\n| !{a} | !{b} |\n\nDark mode {dark}"
    transport = FakeTransport()
    cfg = ExecBridgeConfig(
        transport,
        TelegramPresenter(rich_messages="auto"),
        False,
        attachments.attachment_handler(bot, settings),
    )
    runner = ScriptRunner([Return(answer=answer)], engine=engine)
    await handle_message(
        cfg,
        runner=runner,
        incoming=IncomingMessage(chat.id, 17, "send", thread_id=7),
        resume_token=None,
    )
    assert f"sandbox:{directory}/filename" in runner.calls[0][0]
    message = transport.send_calls[-1]["message"]
    rich = message.extra["rich_message"]
    assert "A · B" in rich["markdown"] and "home.png" not in rich["markdown"]
    assert rich["markdown"].count("tg://photo?id=") == 3
    assert (
        rich["markdown"].index("</tg-collage>")
        < rich["markdown"].index("Dark mode")
        < rich["markdown"].index("id=pic2")
    )
    assert len(rich["media"]) == 3
    assert bot.send_document.await_count == 1
    bot.send_rich_message.return_value = None
    bot.send_message.return_value = Message(44, chat, 7)
    await TelegramTransport(bot).send(
        channel_id=chat.id, message=message, options=SendOptions(thread_id=7)
    )
    assert [c.kwargs["filename"] for c in bot.send_document.await_args_list] == names
    assert "tg://photo" not in bot.send_message.await_args.kwargs["text"]
    assert (
        len(
            [
                e
                for e in bot.send_message.await_args.kwargs["entities"]
                if e["type"] == "text_link"
            ]
        )
        == 4
    )


@pytest.mark.anyio
async def test_photo_multipart():
    import httpx
    from takopi.telegram.client_api import HttpBotClient

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {"message_id": 19, "chat": {"id": 1, "type": "supergroup"}},
            },
        )

    rich = {
        "markdown": "![](tg://photo?id=pic0)",
        "media": [{"id": "pic0", "media": {"type": "photo", "media": "attach://pic0"}}],
        "_uploads": {"pic0": ("photo.png", b"image-bytes")},
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bot = HttpBotClient("test", http_client=client)
        await bot.send_rich_message(1, rich, reply_to_message_id=7, message_thread_id=9)
    (request,) = requests
    assert "multipart/form-data" in request.headers["content-type"]
    assert b'name="pic0"; filename="photo.png"' in request.content
    assert b"attach://pic0" in request.content and b"image-bytes" in request.content
    assert b"_uploads" not in request.content
    assert (
        b'"message_id":7' in request.content
        and b'message_thread_id"\r\n\r\n9' in request.content
    )


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["auto", "off"])
async def test_single_photo(tmp_path, monkeypatch, settings, mode):
    from takopi.progress import ProgressTracker

    monkeypatch.setattr(attachments.secrets, "token_hex", lambda _: "one")
    directory = tmp_path / "takopi-one"
    directory.mkdir()
    (directory / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    settings.rich_messages = mode
    bot = AsyncMock()
    bot.send_document.return_value = Message(10, Chat(-100123, "supergroup"), 7)
    _, deliver = attachments.attachment_handler(bot, settings)(
        IncomingMessage(-100123, 17, "send", thread_id=7)
    )
    presenter = TelegramPresenter(rich_messages=mode)

    def render(answer):
        return presenter.render_final(
            ProgressTracker(engine="codex").snapshot(),
            elapsed_s=1,
            status="done",
            answer=answer,
        )

    message = await deliver(f"![Screen](sandbox:{directory}/a.png)", render)
    if mode == "auto":
        assert "![](tg://photo?id=pic0)" in message.extra["rich_message"]["markdown"]
        bot.send_document.assert_not_awaited()
    else:
        assert "rich_message" not in message.extra
        bot.send_document.assert_awaited_once()


@pytest.mark.anyio
async def test_slides_and_media_types(tmp_path, monkeypatch, settings):
    from takopi.progress import ProgressTracker

    monkeypatch.setattr(attachments.secrets, "token_hex", lambda _: "slides")
    directory = tmp_path / "takopi-slides"
    directory.mkdir()
    bot = AsyncMock()
    _, deliver = attachments.attachment_handler(bot, settings)(
        IncomingMessage(-100123, 17, "send", thread_id=7)
    )
    presenter = TelegramPresenter(rich_messages="auto")

    def render(answer):
        return presenter.render_final(
            ProgressTracker(engine="codex").snapshot(),
            elapsed_s=1,
            status="done",
            answer=answer,
        )

    files = {
        "one.png": b"\x89PNG\r\n\x1a\n",
        "two.mp4": b"0000ftypisom",
        "three.mp3": b"ID3",
        "four.ogg": b"OggSOpusHead",
        "five.gif": b"GIF89a",
        "six.m4a": b"0000ftypM4A ",
    }
    for name, data in files.items():
        (directory / name).write_bytes(data)
    links = [f"![{name}](sandbox:{directory}/{name})" for name in files]
    msg = await deliver("\n".join(links[:2]) + "\n\n" + "\n\n".join(links[2:]), render)
    rich = msg.extra["rich_message"]
    assert rich["markdown"].count("<tg-slideshow>") == 1
    assert "</tg-slideshow>" in rich["markdown"]
    assert "<tg-collage>" not in rich["markdown"]
    assert [m["media"]["type"] for m in rich["media"]] == [
        "photo",
        "video",
        "audio",
        "voice_note",
        "animation",
        "audio",
    ]
    assert "![](tg://video?id=pic4)" in rich["markdown"]
    assert "tg://video?id=" in rich["markdown"] and "tg://audio?id=" in rich["markdown"]
    bot.send_document.assert_not_awaited()
    assert attachments._media_type("fake.mp4", b"no") is None


@pytest.mark.anyio
async def test_mixed_code_and_output(tmp_path, settings):
    bot = AsyncMock()
    bot.send_document.return_value = Message(10, Chat(-100123, "supergroup"), 7)
    hint, deliver = attachments.attachment_handler(bot, settings)(
        IncomingMessage(-100123, 17, "send", thread_id=7)
    )
    folder = tmp_path / hint.split("create ")[1].split(" ")[0]
    folder.mkdir()
    (folder / "report.txt").write_text("ok")
    link = f"[report](sandbox:{folder}/report.txt)"
    example = f"`{link}`\n\n```md\n{link}\n\n[demo](sandbox:/example)\n```"
    assert (
        await deliver(f"{example}\n\n{link}", str)
        == f"{example}\n\n[report](https://t.me/c/123/10)"
    )
    bot.send_document.assert_awaited_once()
