"""Networkless Playwright process. One disposable context per public document."""

import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urldefrag

SOCKET = Path("/browser/render.sock")
LIMIT = 5_000_000


async def render(browser, reader, writer, job):
    from playwright.async_api import TimeoutError as BrowserTimeout

    context = await browser.new_context(
        accept_downloads=False, service_workers="block", user_agent=job["agent"], locale="en-US"
    )
    try:
        page = await context.new_page()
        original = await reader.readexactly(job["size"])
        first = True
        pipe = asyncio.Lock()

        closing = False

        async def forward(route, request):
            nonlocal first
            if first and request.resource_type == "document":
                first = False
                await route.fulfill(status=200, headers=job["headers"], body=original)
                return
            kind = request.resource_type
            msg = dict(url=request.url, kind=kind)
            if kind not in ("script", "xhr", "fetch") or len(request.url) > 2048:
                return await route.abort()
            if (
                request.method == "POST"
                and kind in ("xhr", "fetch")
                and request.url.endswith("/jobs")
            ):
                msg["query"] = (request.post_data or "")[:1025]
            elif request.method != "GET":
                return await route.abort()
            # Only Scrapy has network access. No request cookies, headers or
            # response credentials are transferred through this socket.
            async with pipe:
                if closing:
                    return await route.abort()
                writer.write(json.dumps(msg).encode() + b"\n")
                await writer.drain()
                meta = json.loads(await reader.readline())
                if not 0 < meta["size"] <= LIMIT:
                    return await route.abort()
                body = await reader.readexactly(meta["size"])
            await route.fulfill(status=200, headers=meta["headers"], body=body)

        async def handle(route, request):
            from playwright.async_api import Error

            try:
                await forward(route, request)
            except (Error, ConnectionError, asyncio.IncompleteReadError, ValueError):
                # A late optional asset can outlive a cancelled page.
                if not page.is_closed():
                    try:
                        await route.abort()
                    except Error:
                        pass

        await context.route("**/*", handle)
        started = asyncio.get_running_loop().time()
        try:
            await page.goto(job["url"], wait_until="load", timeout=28000)
        except BrowserTimeout:
            # Some pages never finish loading optional widgets.
            pass
        # Wait for asynchronously loaded openings and translation bundles too.
        await page.wait_for_timeout(1200)
        remaining = max(1, int(32500 - 1000 * (asyncio.get_running_loop().time() - started)))
        try:
            await page.wait_for_load_state("networkidle", timeout=remaining)
        except BrowserTimeout:
            pass
        closing = True
        async with pipe:
            pass
        if first or urldefrag(page.url).url != urldefrag(job["url"]).url:
            return b""
        # Serialize only the current main document. Frames remain outbound links.
        body = (await page.content()).encode()
        return body if len(body) <= LIMIT else b""
    finally:
        await context.close()


async def main():
    from playwright.async_api import async_playwright

    os.umask(0o077)
    if SOCKET.is_socket():
        SOCKET.unlink()
    async with async_playwright() as driver:
        browser = None
        launch = asyncio.Lock()
        slots = asyncio.Semaphore(2)

        async def serve(reader, writer):
            nonlocal browser
            try:
                line = await asyncio.wait_for(reader.readline(), 5)
                if line == b"health\n":
                    writer.write(b"ok\n")
                else:
                    job = json.loads(line)
                    if not 0 < job["size"] <= LIMIT:
                        return
                    async with asyncio.timeout(41), slots:
                        async with launch:
                            if not browser or not browser.is_connected():
                                browser = await driver.chromium.launch(headless=True)
                        result = await render(browser, reader, writer, job)
                        writer.write(
                            json.dumps(dict(done=True, size=len(result))).encode() + b"\n" + result
                        )
                await writer.drain()
            except Exception as exc:
                print("Rendering failed", type(exc).__name__, flush=True)
            finally:
                writer.close()

        server = await asyncio.start_unix_server(serve, SOCKET, limit=32_768)
        await server.serve_forever()


async def health():
    reader, writer = await asyncio.open_unix_connection(SOCKET)
    writer.write(b"health\n")
    await writer.drain()
    if await reader.readline() != b"ok\n":
        raise RuntimeError("renderer health")
    writer.close()


if __name__ == "__main__":
    asyncio.run(health() if sys.argv[1:] == ["health"] else main())
