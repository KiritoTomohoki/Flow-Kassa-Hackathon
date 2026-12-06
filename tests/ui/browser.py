"""Browser acceptance of web/ against the real FastAPI build. Run from the repo root:
    .venv/bin/python -m tests.ui.browser
FLOW_CHROME=<path> picks a browser binary, otherwise installed Google Chrome."""

import os
import socket
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from flow.api import build


def run(folder, shots=None):
    os.environ.update(FLOW_AGENT="module", FLOW_GATEWAY="fixture")
    live = os.getenv("FLOW_UI_LIVE") == "1"  # keep FLOW_LLM_* to drive the real model
    if not live:
        for k in ("FLOW_LLM_BASE_URL", "FLOW_LLM_MODEL"):
            os.environ.pop(k, None)
    if live:
        expect.set_options(timeout=40000)
    app = build(Path(folder) / "ui.sqlite", 0.2)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        try:
            with sync_playwright() as pw:
                exe = os.getenv("FLOW_CHROME")
                browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch(channel="chrome")
                errors = []

                def page(c, b="studio", width=1100):
                    p = browser.new_page(viewport={"width": width, "height": 900})
                    p.on("pageerror", lambda e: errors.append(str(e)))
                    p.goto(f"http://127.0.0.1:{port}/#token=" + app.state.db.read(b)["tokens"][c])
                    expect(p.locator("#who")).to_contain_text(b)
                    assert "#" not in p.url
                    return p

                def click(p, label):
                    p.get_by_role("button", name=label, exact=True).first.click(timeout=40000 if os.getenv("FLOW_UI_LIVE") == "1" else 6000)

                alex, anna, admin = page("alex", width=375), page("anna"), page("admin")
                expect(admin.locator("#modes")).to_contain_text("симулятор")
                for p in (alex, anna):
                    assert p.locator("#text").input_value() == ""  # free text, no canned request
                    click(p, "Подставить пример")
                    click(p, "Отправить")
                    expect(p.locator("#thread")).to_contain_text("Заявка принята")
                    expect(p.locator("#thread")).to_contain_text("Разбор" if not live else "ИИ понял")
                click(admin, "Отменить бронь")
                expect(alex.locator("#offers")).to_contain_text("Продление в том же зале")
                expect(anna.locator("#offers")).to_contain_text("Белый фон")
                expect(anna.locator("#modes")).to_contain_text("ИИ-агент" if live else "не LLM")
                # budget change removes the 4 000 ₽ offer until consent
                anna.locator("#text").fill("Теперь до 3 000 ₽")
                click(anna, "Отправить")
                expect(anna.locator("#offers")).to_have_count(1)
                expect(anna.get_by_role("button", name="Принять предложение")).to_have_count(0)
                expect(anna.locator("#thread")).to_contain_text("Согласны поднять")
                anna.locator("#text").fill("Согласна до 4 000 ₽")
                click(anna, "Отправить")
                for p in (alex, anna):
                    click(p, "Принять предложение")
                    click(p, "Оплатить в симуляторе")
                    expect(p.locator("#pay")).to_contain_text("Оплачено")
                # guest has no admin controls and the server refuses refund approval
                expect(alex.get_by_role("button", name="Одобрить возврат")).to_have_count(0)
                rid = app.state.db.read("studio")["refunds"][0]["id"]
                code = alex.evaluate(
                    """async id=>(await fetch('/api/v1/refunds/'+id+'/approve',{method:'POST',headers:{Authorization:'Bearer '+sessionStorage.token,'Content-Type':'application/json','Idempotency-Key':crypto.randomUUID()},body:'{}'})).status""", rid)
                assert code == 403
                click(admin, "Одобрить возврат")
                expect(admin.locator("#refunds")).to_contain_text("Возвращено")
                vals = [t.replace(chr(160), " ") for t in admin.locator(".stat b").all_text_contents()]
                assert vals == ["3 ч", "6 000 ₽", "4 000 ₽", "2 000 ₽"], vals
                # narrow screen, no sideways scroll; keyboard reaches the send button
                for p in (alex, anna, admin):
                    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
                alex.locator("#text").focus()
                alex.keyboard.press("Tab")
                assert alex.evaluate("document.activeElement.textContent") == "Отправить"
                if shots:
                    admin.screenshot(path=f"{shots}/admin.png", full_page=True)
                    alex.screenshot(path=f"{shots}/guest-375.png", full_page=True)
                    anna.screenshot(path=f"{shots}/guest-anna.png", full_page=True)
                # second branch: its own tariff, 1 500 ₽/h (2 ч = 3 000 ₽), 30% = 900 ₽
                second, g2 = page("admin", "second"), page("anna", "second")
                click(g2, "Подставить пример")
                click(g2, "Отправить")
                click(second, "Отменить бронь")
                expect(g2.locator("#offers")).to_contain_text("3 000 ₽")
                expect(g2.locator("#offers")).to_contain_text("Сейчас платите 900 ₽")
                expect(g2.locator("#offers")).not_to_contain_text("2 000 ₽")
                assert not errors, errors
                browser.close()
                print("UI OK: chats, budget change, payment, guest 403, refund, report 3 ч / 6 000 / 4 000 / 2 000, 375 px, second tariff 3 000 ₽ and 900 ₽")
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        shots = os.getenv("FLOW_SHOTS")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        run(folder, shots)
