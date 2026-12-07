"""PyInstaller 入口：把 uvicorn 启动的 API 服务打成独立 exe。"""
import os
import sys
import threading

# Electron 会通过环境变量传入端口；默认 8000。
port = os.environ.get("TIEBA_ANALYTICS_PORT", "8000")
host = os.environ.get("TIEBA_ANALYTICS_HOST", "127.0.0.1")

from tieba_analytics.config import AppConfig
from tieba_analytics.api.app import create_app

import uvicorn


def _stdin_death_watch() -> None:
    """stdin 关闭（EOF）→ 立即退出整个后端进程。

    Electron 以 stdio=['pipe',...] 启动本进程。无论 Electron 是正常退出、
    用户直接杀掉窗口，还是崩溃，操作系统都会关闭这根管道，读到这里立即
    返回 EOF——比依赖 Electron 侧 before-quit/taskkill 可靠得多（实测
    taskkill /F /T 对 PyInstaller onefile 的 python 子进程不可靠）。

    直接用 os._exit：uvicorn 的事件循环不响应跨线程的优雅关闭请求。
    """
    try:
        while sys.stdin.buffer.read(1):
            pass
    except Exception:
        pass
    os._exit(0)


if __name__ == "__main__":
    # 仅在由 Electron 以管道方式启动时挂看门狗；交互终端下 stdin 是控制台，
    # 阻塞读取会吞掉用户输入，不挂。
    if not sys.stdin.isatty() and os.environ.get("TIEBA_ANALYTICS_PORT"):
        threading.Thread(target=_stdin_death_watch, daemon=True).start()

    cfg = AppConfig.from_env()
    uvicorn.run(create_app(cfg), host=host, port=int(port), log_level="warning")
