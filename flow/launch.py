import os
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .api import build


def main():
    os.umask(0o077)
    app = build()
    port = int(os.getenv("FLOW_PORT", "8000"))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False)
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

    threading.Thread(target=open_roles, daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
