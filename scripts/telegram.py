from __future__ import annotations

import asyncio
import atexit
import html
import os
from datetime import datetime, timezone
from pathlib import Path

from config import ROOT

MIME_TYPES = {
    ".zip": "application/zip",
    ".apk": "application/vnd.android.package-archive",
    ".log": "text/plain",
    ".txt": "text/plain",
}


def load_env(path: Path | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    path = path or (ROOT / ".env")
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _row(*cells: str) -> str:
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def card_html(
    kind: str,
    phase: str,
    elapsed_seconds: int,
    details: str = "",
    started_at: datetime | None = None,
    percent: float | None = None,
    done: int = 0,
    total: int = 0,
    summary: dict[str, str] | None = None,
    commits: dict[str, dict[str, str]] | None = None,
    device: str = "marble",
) -> str:
    started_at = started_at or datetime.now(timezone.utc)
    status = {"failure": "FAILED", "complete": "DONE"}.get(kind, "RUNNING")
    duration = f"{elapsed_seconds // 60}m {elapsed_seconds % 60}s"
    rows = [
        _row("<b>Device</b>", f"<code>{html.escape(device)}</code>"),
        _row("<b>Phase</b>", f"<code>{html.escape(phase)}</code>"),
        _row("<b>Status</b>", f"<b>{status}</b>"),
        _row("<b>Build date</b>", started_at.strftime("%Y-%m-%d")),
        _row("<b>Build time</b>", started_at.strftime("%H:%M UTC")),
    ]
    if kind != "start":
        rows.append(_row("<b>Duration</b>", duration))
    if total:
        pct = percent if percent is not None else done / total * 100
        rows.append(_row("<b>Progress</b>", f"<code>{pct:.1f}%</code>"))
        rows.append(_row("<b>Steps</b>", f"{done}/{total}"))
    for k, v in (summary or {}).items():
        rows.append(_row(f"<b>{html.escape(k)}</b>", html.escape(v)))
    heading = {
        "start": "Builds Started Take it Easy, Buddy",
        "complete": "Build Finished Great Job, Buddy",
        "failure": "Build Failed, Don't Worry Buddy",
    }.get(kind, "Marble Kernel Build")
    out = f"<p><b>{html.escape(heading)}</b></p><table>{''.join(rows)}</table>"
    if commits:
        lines = []
        for name, info in commits.items():
            lines.append(
                f"<b>{html.escape(name)}</b> <code>{html.escape(info.get('sha', ''))}</code> "
                f"{html.escape(info.get('subject', ''))} "
                f"({html.escape(info.get('author', ''))}, {html.escape(info.get('date', ''))})"
            )
        out += "<details><summary>Last commits</summary>" + "<br>".join(lines) + "</details>"
    if details:
        out += f"<details><summary>Build details</summary>{html.escape(details)}</details>"
    return out


def _sent_message_id(result) -> int | None:
    from telethon.tl import types
    for upd in getattr(result, "updates", []):
        if isinstance(upd, types.UpdateNewMessage):
            return upd.message.id
        if isinstance(upd, (types.UpdateShortSentMessage, types.UpdateMessageID)):
            return upd.id
    return None


def _inline_markup(buttons: list[tuple[str, str]] | None):
    if not buttons:
        return None
    from telethon.tl import types
    return types.ReplyInlineMarkup(rows=[
        types.KeyboardInlineButtonRow(buttons=[
            types.KeyboardInlineButton(text=label, type=types.InlineButtonTypeUrl(url=url))
            for label, url in buttons
        ])
    ])


def _strip_html(text: str) -> str:
    for tag in ("<b>", "</b>", "<code>", "</code>", "<p>", "</p>"):
        text = text.replace(tag, "")
    return text.replace("<br>", "\n")


class Notifier:

    def __init__(self, env: dict[str, str] | None = None):
        base = load_env() if env is None else dict(env)
        if env is None:
            base.update(os.environ)
        self._api_id = base.get("TG_API_ID")
        self._api_hash = base.get("TG_API_HASH")
        self._chat = base.get("CHAT_ID") or base.get("TG_CHAT_ID")
        self._token = base.get("BOT_TOKEN") or base.get("TG_BOT_TOKEN")
        self._session = base.get("TG_SESSION", "")
        self.enabled = bool(self._api_id and self._api_hash and self._chat)
        self._client = None
        self._loop = None
        self.message_id: int | None = None

    async def _client_ready(self):
        if self._client is None:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
            session_path = ROOT / ".tg.session"
            session_str = self._session
            if not session_str and session_path.exists():
                session_str = session_path.read_text().strip()
            session = StringSession(session_str) if session_str else StringSession()
            self._client = TelegramClient(session, int(self._api_id), self._api_hash)
            await (self._client.start(bot_token=self._token)
                   if self._token else self._client.start())
            saved = self._client.session.save()
            if saved:
                session_path.write_text(saved)
                try:
                    session_path.chmod(0o600)
                except OSError:
                    pass
        return self._client

    async def send(self, text_html: str, buttons: list[tuple[str, str]] | None = None) -> None:
        if not self.enabled:
            return
        from telethon.helpers import generate_random_long
        from telethon.tl import functions
        from telethon.tl.types import InputRichMessageHTML

        client = await self._client_ready()
        peer = await client.get_input_entity(int(self._chat))
        kwargs: dict = dict(peer=peer, message="", no_webpage=True, random_id=generate_random_long())
        markup = _inline_markup(buttons)
        if markup:
            kwargs["reply_markup"] = markup
        try:
            res = await client(functions.messages.SendMessageRequest(
                rich_message=InputRichMessageHTML(text_html), **kwargs))
        except Exception:
            kwargs["message"] = _strip_html(text_html)
            res = await client(functions.messages.SendMessageRequest(**kwargs))
        mid = _sent_message_id(res)
        if mid:
            self.message_id = mid

    async def edit(self, text_html: str, buttons: list[tuple[str, str]] | None = None) -> None:
        if not self.enabled or not self.message_id:
            await self.send(text_html, buttons)
            return
        from telethon.tl.functions.messages import EditMessageRequest
        from telethon.tl.types import InputRichMessageHTML

        client = await self._client_ready()
        peer = await client.get_input_entity(int(self._chat))
        kwargs: dict = dict(peer=peer, id=self.message_id)
        markup = _inline_markup(buttons)
        if markup:
            kwargs["reply_markup"] = markup
        try:
            await client(EditMessageRequest(rich_message=InputRichMessageHTML(text_html), **kwargs))
        except Exception:
            await client(EditMessageRequest(message=_strip_html(text_html), **kwargs))

    async def send_file(self, path: Path, caption_html: str = "") -> None:
        if not self.enabled:
            return
        from telethon.helpers import generate_random_long
        from telethon.tl import functions, types
        from telethon.tl.types import InputRichFileDocument, InputRichMessageHTML

        client = await self._client_ready()
        peer = await client.get_input_entity(int(self._chat))
        path = Path(path)
        uploaded = await client.upload_file(str(path))
        media = await client(functions.messages.UploadMediaRequest(
            peer=peer,
            media=types.InputMediaUploadedDocument(
                file=uploaded,
                mime_type=MIME_TYPES.get(path.suffix.lower(), "application/octet-stream"),
                attributes=[types.DocumentAttributeFilename(path.name)],
            ),
        ))
        doc = media.document
        files = [InputRichFileDocument(
            id="file",
            document=types.InputDocument(
                id=doc.id, access_hash=doc.access_hash, file_reference=doc.file_reference),
        )]
        body = '<tg-document src="tg://document?id=file"></tg-document>'
        body += ("\n" + caption_html) if caption_html else f"\n<b>File:</b> <code>{html.escape(path.name)}</code>"
        try:
            res = await client(functions.messages.SendMessageRequest(
                peer=peer, message="", random_id=generate_random_long(),
                rich_message=InputRichMessageHTML(body, files=files), no_webpage=True))
            mid = _sent_message_id(res)
            if mid:
                self.message_id = mid
        except Exception:
            await client.send_file(peer, str(path), caption=caption_html or None, parse_mode="html")

    def _run(self, coro):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
        return self._loop.run_until_complete(coro)

    def close(self) -> None:
        if self._client is not None and self._loop is not None:
            try:
                self._loop.run_until_complete(self._client.disconnect())
            except Exception:
                pass
            self._client = None
        if self._loop is not None:
            self._loop.close()
            self._loop = None

    def send_now(self, text_html: str, buttons=None) -> None:
        if self.enabled:
            self._run(self.send(text_html, buttons))

    def edit_now(self, text_html: str, buttons=None) -> None:
        if self.enabled:
            self._run(self.edit(text_html, buttons))

    def send_file_now(self, path: Path, caption_html: str = "") -> None:
        if self.enabled:
            self._run(self.send_file(path, caption_html))


_shared: Notifier | None = None


def shared() -> Notifier:
    global _shared
    if _shared is None:
        _shared = Notifier()
        atexit.register(_shared.close)
    return _shared
