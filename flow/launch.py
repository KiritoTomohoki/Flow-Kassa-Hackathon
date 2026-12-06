import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .api import build


def port_busy(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    os.umask(0o077)
    port = int(os.getenv("FLOW_PORT") or os.getenv("PORT") or "8000")
    host = os.getenv("FLOW_HOST", "127.0.0.1")  # 0.0.0.0 only behind a hosting proxy
    public = os.getenv("FLOW_PUBLIC") == "1"
    if public and os.getenv("FLOW_GATEWAY") == "mcp" and not os.getenv("YOOKASSA_MCP_TOKEN"):
        print("YOOKASSA_MCP_TOKEN не задан: публичное демо работает с симулятором оплаты", flush=True)
        os.environ["FLOW_GATEWAY"] = "fixture"
    if not public and port_busy(port):
        sys.exit(
            f"Порт {port} занят, возможно старой версией Flow. Остановите её (Ctrl+C в её терминале "
            f"или kill $(lsof -ti tcp:{port})) либо запустите с FLOW_PORT=8001."
        )
    try:
        app = build()
    except RuntimeError as error:
        sys.exit(str(error))
    llm = os.getenv("FLOW_LLM_MODEL") if os.getenv("FLOW_LLM_BASE_URL") else None
    print(
        "Flow:",
        "агент", os.getenv("FLOW_AGENT", "module"),
        "· модель", llm or "не задана, сценарный разбор с пометкой",
        "· оплата", "тестовый магазин ЮKassa MCP" if os.getenv("FLOW_GATEWAY") == "mcp" else "симулятор",
        flush=True,
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=port, access_log=False)
    )

    def open_roles():
        while not server.started:
            time.sleep(0.05)
        page = Path(".flow/roles.html").resolve()
        page.parent.mkdir(exist_ok=True, mode=0o700)
        html = "<meta charset=utf-8><title>Flow</title><style>body{font:20px system-ui;margin:8%}a{display:inline-block;padding:16px}</style><h1>Flow · Выберите участника</h1>Каждая роль откроется в отдельной вкладке. Ссылки дают доступ к данным, не пересылайте их."
        for b in ["studio", "second"]:
            html += "<h2>" + b + "</h2>"
            for c, t in app.state.db.read(b)["tokens"].items():
                html += f'<a target="_blank" rel="noreferrer" href="http://127.0.0.1:{port}/#token={t}">{c}</a>'
        page.write_text(html)
        page.chmod(0o600)
        print("Локальный выбор роли", page, flush=True)
        if os.getenv("FLOW_OPEN", "1") == "1":
            webbrowser.open(page.as_uri())

    if not public:
        threading.Thread(target=open_roles, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
