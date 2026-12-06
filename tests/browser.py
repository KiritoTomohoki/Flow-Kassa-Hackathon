"""Run from the repository root. Isolated fixture database and Chrome profile."""

import os
import socket
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from flow.api import build


def run(folder):
    os.environ.update(FLOW_AGENT="fixture", FLOW_GATEWAY="fixture")
    app = build(Path(folder) / "browser.sqlite", 0.2)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="error", access_log=False)
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        try:
            with sync_playwright() as pw:
                exe = os.getenv("FLOW_CHROME")
                browser = (
                    pw.chromium.launch(executable_path=exe)
                    if exe
                    else pw.chromium.launch(channel="chrome")
                )
                errors = []

                def page(c, b="studio", width=1100):
                    p = browser.new_page(viewport={"width": width, "height": 850})
                    p.on("pageerror", lambda e: errors.append(str(e)))
                    token = app.state.db.read(b)["tokens"][c]
                    p.goto(f"http://127.0.0.1:{port}/console#token=" + token)
                    expect(p.locator("#mode")).to_contain_text(b)
                    assert "#" not in p.url
                    return p

                def click(p, label):
                    p.get_by_role("button", name=label, exact=True).first.click(
                        timeout=6000
                    )

                a = page("alex", width=375)
                b = page("anna")
                admin = page("admin")
                for p in [a, b]:
                    click(p, "Отправить")
                click(admin, "Отменить бронь")
                expect(b.locator("main")).to_contain_text("Белый фон")
                b.locator("textarea").fill("Теперь до 3 000 ₽")
                click(b, "Отправить")
                expect(b.get_by_text("Принять")).to_have_count(0)
                b.locator("textarea").fill("Согласна до 4 000 ₽")
                click(b, "Отправить")
                for p in [a, b]:
                    click(p, "Принять")
                    click(p, "Оплатить в симуляторе")
                    expect(p.locator("main")).to_contain_text("Оплачено")
                    click(p, "Сверить")
                    click(p, "Сверить")
                rid = app.state.db.read("studio")["refunds"][0]["id"]
                assert (
                    a.evaluate(
                        """async id=>(await fetch('/api/v1/refunds/'+id+'/approve',{method:'POST',headers:{Authorization:'Bearer '+sessionStorage.token,'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:'{}'})).status""",
                        rid,
                    )
                    == 403
                )
                click(admin, "Одобрить возврат")
                expect(admin.locator("main")).to_contain_text("Возвращено")
                assert [
                    t.replace(chr(160), " ")
                    for t in admin.locator(".stats b").all_text_contents()
                ] == ["3 ч", "6 000 ₽", "4 000 ₽", "2 000 ₽"]
                assert a.evaluate("document.documentElement.scrollWidth<=innerWidth")
                if os.getenv("FLOW_CAPTURE"):
                    admin.screenshot(path="/private/tmp/flow-admin.png", full_page=True)
                    a.screenshot(path="/private/tmp/flow-guest.png", full_page=True)
                second = page("admin", "second")
                guest = page("anna", "second")
                waiting = page("next", "second")
                for p in (guest, waiting):
                    click(p, "Отправить")
                click(second, "Отменить бронь")
                click(guest, "Принять")
                click(guest, "Истечение")
                click(waiting, "Принять")
                click(waiting, "Отказ")
                expect(waiting.locator("main")).to_contain_text("Отменено")
                assert not errors
                browser.close()
                print(
                    "Chrome fixture OK: budget, automatic payment, repeated refresh, guest 403, refund, report, expiry, queue, cancellation"
                )
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(folder)
