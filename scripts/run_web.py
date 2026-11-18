"""启动演示页面。

    python scripts/run_web.py
    # 打开 http://127.0.0.1:8077
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uvicorn  # noqa: E402

if __name__ == "__main__":
    uvicorn.run("web.app:app", host="127.0.0.1", port=8077, log_level="warning")
