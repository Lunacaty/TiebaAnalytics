"""PyInstaller 入口：把 uvicorn 启动的 API 服务打成独立 exe。"""
import os
import sys

# Electron 会通过环境变量传入端口；默认 8000。
port = os.environ.get("TIEBA_ANALYTICS_PORT", "8000")
host = os.environ.get("TIEBA_ANALYTICS_HOST", "127.0.0.1")

from tieba_analytics.config import AppConfig
from tieba_analytics.api.app import create_app

import uvicorn

if __name__ == "__main__":
    cfg = AppConfig.from_env()
    uvicorn.run(create_app(cfg), host=host, port=int(port), log_level="warning")
