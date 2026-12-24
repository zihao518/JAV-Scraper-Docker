"""无头 Web 服务入口：python -m web"""
from web.app import app
from lib.logger import get_logger
import os

if __name__ == "__main__":
    port = int(os.environ.get("WEB_PORT", "8080"))
    get_logger(__name__).info("JAV SCRAPER Web 服务启动: http://0.0.0.0:%d", port)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True, use_reloader=False)
