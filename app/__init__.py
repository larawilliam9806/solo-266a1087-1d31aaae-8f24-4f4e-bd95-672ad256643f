"""Flask 应用工厂：跨主机时钟偏差复盘页。"""

from __future__ import annotations

import os

from flask import Flask, render_template

from .api import bp as api_bp
from .store import WorkspaceStore


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["SECRET_KEY"] = os.environ.get(
        "FLASK_SECRET_KEY", "clock-review-demo-secret-key-change-in-production",
    )
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 上传上限 16MB
    # 中文 JSON 直接输出 UTF-8，便于 curl / 日志阅读。
    app.json.ensure_ascii = False

    app.extensions["workspace_store"] = WorkspaceStore()
    app.register_blueprint(api_bp)

    @app.get("/")
    def index():
        return render_template("index.html")

    return app


# gunicorn 入口：gunicorn -w 1 -b 0.0.0.0:8000 app:app
app = create_app()
