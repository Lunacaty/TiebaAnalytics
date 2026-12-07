"""一键启动：后端 API + 前端静态文件，全部在本机运行，无需编译。

用法（在仓库根目录）：
    .venv\Scripts\python.exe run_local.py

然后浏览器打开 http://127.0.0.1:8765
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FRONTEND_DIST = ROOT / "src" / "tieba-analytics-frontend" / "frontend" / "dist"
DB_PATH = ROOT / "data" / "tieba_analytics.db"

HOST = "127.0.0.1"
PORT = int(os.environ.get("TIEBA_LOCAL_PORT", "8765"))

sys.path.insert(0, str(ROOT / "src"))

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import FileResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from tieba_analytics.api.app import create_app  # noqa: E402
from tieba_analytics.config import AppConfig  # noqa: E402


def build_app() -> FastAPI:
    # 后端的数据路径固定到仓库 data/，与 CLI 和脚本共用同一个库。
    os.environ.setdefault("TIEBA_DB_PATH", str(DB_PATH))
    api = create_app(AppConfig.from_env())

    shell = FastAPI()

    @shell.get("/health")
    async def health() -> dict:
        return {"status": "ok", "mode": "local"}

    if not FRONTEND_DIST.is_dir():
        @shell.get("/")
        async def no_dist() -> Response:
            return Response(
                "<h1>前端尚未构建</h1><p>请先运行：</p>"
                "<pre>cd src/tieba-analytics-frontend/frontend\n"
                "npm install\nnpm run build</pre>",
                media_type="text/html; charset=utf-8",
            )

        shell.mount("/api", api)
        return shell

    # /api 走后端；其余全部交给静态文件（SPA 回退到 index.html）。
    # 用 ASGI 中间件转发而不是 mount：mount("/api", ...) 会被 /{full_path:path}
    # 抢先匹配，实测所有 /api/* 返回 404 {"detail":"Not Found"}。
    api_asgi = api

    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.is_dir():
        shell.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @shell.get("/{full_path:path}")
    async def spa(full_path: str) -> Response:
        target = (FRONTEND_DIST / full_path).resolve()
        if (
            full_path
            and target.is_file()
            and str(target).startswith(str(FRONTEND_DIST.resolve()))
        ):
            return FileResponse(target)
        index = FRONTEND_DIST / "index.html"
        if index.is_file():
            return FileResponse(index)
        return Response("Not Found", status_code=404)

    # ASGI 层直接把 /api/* 交给后端应用，不经路由匹配。
    async def routed(scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/"):
            await api_asgi(scope, receive, send)
            return
        await shell(scope, receive, send)

    return routed


def main() -> None:
    if not DB_PATH.is_file():
        print(f"[警告] 数据库不存在：{DB_PATH}")
        print("       采集功能会新建一个空库。")

    app = build_app()
    url = f"http://{HOST}:{PORT}"

    def _open() -> None:
        time.sleep(1.5)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()

    print("=" * 62)
    print(f"  贴吧分析 本地模式   {url}")
    print(f"  数据库：{DB_PATH}")
    print(f"  前端：  {FRONTEND_DIST}")
    print("  按 Ctrl+C 停止")
    print("=" * 62)

    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
