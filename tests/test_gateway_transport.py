"""Tests for per-client _SessionNetCore transport in TiebaGateway."""

from __future__ import annotations

import socket
import ssl

import aiohttp
from aiohttp import web
import aiotieba
from aiotieba.core.net import NetCore
import pytest
import yarl

from tieba_analytics.collector.gateway import TiebaGateway, _SessionNetCore
from tieba_analytics.config import TiebaConfig


@pytest.mark.asyncio
async def test_gateway_replaces_net_core_per_instance_without_global_patch() -> None:
    orig_req2res = NetCore.req2res
    cfg = TiebaConfig(bduss="A" * 192, stoken="B" * 64, request_timeout=18.0)

    async with TiebaGateway(cfg) as gw:
        net_core = gw.client._http_core.net_core
        assert isinstance(net_core, _SessionNetCore)
        # Global NetCore must remain untouched.
        assert NetCore.req2res is orig_req2res

        session = net_core._ensure_session()
        assert session._trust_env is False
        assert session.connector._family == socket.AF_UNSPEC
        assert isinstance(session.connector._ssl, ssl.SSLContext)
        assert session.connector._ssl.verify_mode == ssl.CERT_NONE
        assert session.connector._ssl.check_hostname is False

    # Session must be closed on __aexit__.
    assert session.closed
    assert NetCore.req2res is orig_req2res


@pytest.mark.asyncio
async def test_session_net_core_handles_get_cookies_302_post_form_and_proto() -> None:
    received: dict[str, object] = {}

    async def handle_redirect(request: web.Request) -> web.Response:
        raise web.HTTPFound(location="/f/like/furank_final?kw=test")

    async def handle_final(request: web.Request) -> web.Response:
        received["cookie"] = request.headers.get("Cookie", "")
        received["query"] = dict(request.query)
        return web.Response(text="<html>ok-after-302</html>", content_type="text/html")

    async def handle_form(request: web.Request) -> web.Response:
        received["form_body"] = await request.read()
        received["form_ct"] = request.headers.get("Content-Type", "")
        return web.Response(text='{"error_code":"0","ok":true}', content_type="application/json")

    async def handle_proto(request: web.Request) -> web.Response:
        received["proto_body"] = await request.read()
        received["proto_ct"] = request.headers.get("Content-Type", "")
        return web.Response(body=b"\x08\x00")

    app = web.Application()
    app.router.add_get("/f/like/furank", handle_redirect)
    app.router.add_get("/f/like/furank_final", handle_final)
    app.router.add_post("/c/f/forum/like", handle_form)
    app.router.add_post("/c/f/frs/page", handle_proto)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    try:
        cfg = TiebaConfig(bduss="A" * 192, stoken="B" * 64, request_timeout=15.0)
        async with TiebaGateway(cfg) as gw:
            hc = gw.client._http_core
            # 1. GET with 302 redirect + cookies
            # Verify CookieJar attaches BDUSS for tieba.baidu.com
            tieba_req = hc.pack_web_get_request(
                yarl.URL("https://tieba.baidu.com/f/like/furank"),
                [("kw", "拉康"), ("pn", 1)],
            )
            assert f"BDUSS={'A' * 192}" in tieba_req.headers.get("Cookie", "")

            # On 127.0.0.1 pass Cookie via extra_headers to verify survival across 302
            get_req = hc.pack_web_get_request(
                yarl.URL(f"{base}/f/like/furank"),
                [("kw", "拉康"), ("pn", 1)],
                extra_headers={"Cookie": f"BDUSS={'A' * 192}"},
            )
            body = await hc.net_core.send(get_req)
            assert body == b"<html>ok-after-302</html>"
            assert received["query"] == {"kw": "test"}
            assert f"BDUSS={'A' * 192}" in str(received["cookie"])

            # 2. POST form preserves request.body verbatim
            post_req = hc.pack_app_form_request(
                yarl.URL(f"{base}/c/f/forum/like"),
                [("uid", 2470385096), ("page_no", 1)],
            )
            form_resp = await hc.net_core.send(post_req)
            assert form_resp == b'{"error_code":"0","ok":true}'
            assert b"uid=2470385096" in received["form_body"]
            assert b"sign=" in received["form_body"]
            assert "application/x-www-form-urlencoded" in str(received["form_ct"])

            # 3. POST multipart protobuf preserves boundary & binary payload
            proto_req = hc.pack_app_proto_request(
                yarl.URL(f"{base}/c/f/frs/page"),
                b"\x08\x96\x01",
            )
            proto_resp = await hc.net_core.send(proto_req)
            assert proto_resp == b"\x08\x00"
            assert b"\x08\x96\x01" in received["proto_body"]
            assert "-*endfield-" in str(received["proto_ct"])
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_session_net_core_passes_configured_proxy() -> None:
    cfg = TiebaConfig(proxy="http://127.0.0.1:7897", request_timeout=12.0)
    captured: dict[str, object] = {}

    class _FakeResponse:
        status = 200
        reason = "OK"

        async def read(self) -> bytes:
            return b"ok"

        def release(self) -> None:
            return None

    class _FakeSession:
        closed = False

        async def request(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = str(url)
            captured["kwargs"] = kwargs
            return _FakeResponse()

        async def close(self) -> None:
            self.closed = True

    async with TiebaGateway(cfg) as gw:
        net_core = gw.client._http_core.net_core
        assert isinstance(net_core, _SessionNetCore)
        net_core._session = _FakeSession()

        req = gw.client._http_core.pack_app_form_request(
            yarl.URL("https://tiebac.baidu.com/c/f/forum/like"),
            [("uid", 123)],
        )
        body = await net_core.send(req)
        assert body == b"ok"
        assert captured["kwargs"]["proxy"] == "http://127.0.0.1:7897"
        assert captured["kwargs"]["allow_redirects"] is True
        assert captured["kwargs"]["data"] is req.body
        # Host & Content-Length must be sanitized out
        sent_headers = {k.lower() for k in captured["kwargs"]["headers"]}
        assert "host" not in sent_headers
        assert "content-length" not in sent_headers
