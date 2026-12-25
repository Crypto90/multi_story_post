"""Pipes the VNC screen of a running browser to the web interface over the same port and login."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import WebSocket, WebSocketDisconnect

from .browser import Browsers


async def bridge(socket: WebSocket, browsers: Browsers, account_id: int, allowed: Callable[[], bool]) -> None:
    session = browsers.sessions.get(account_id)
    if not session or not session.alive:
        await socket.close(4404, "no browser is open for this account")
        return
    try:
        reader, writer = await asyncio.open_unix_connection(str(session.vnc))
    except OSError:
        await socket.close(4404, "the screen of this account is gone")
        return
    offered = socket.headers.get("sec-websocket-protocol", "")
    await socket.accept(subprotocol="binary" if "binary" in offered else None)
    browsers.viewers[account_id] = browsers.viewers.get(account_id, 0) + 1
    browsers.arrived(account_id)

    async def to_client() -> None:
        while data := await reader.read(65536):
            await socket.send_bytes(data)

    async def to_screen() -> None:
        while True:
            writer.write(await socket.receive_bytes())
            await writer.drain()

    async def until_signed_out() -> None:
        while allowed():
            await asyncio.sleep(5)

    tasks = [asyncio.create_task(part()) for part in (to_client, to_screen, until_signed_out)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        browsers.viewers[account_id] -= 1
        writer.close()
        if not any(isinstance(result, WebSocketDisconnect) for result in results):
            try:
                await socket.close()
            except RuntimeError:
                pass
