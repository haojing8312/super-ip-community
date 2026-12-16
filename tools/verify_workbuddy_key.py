"""Browser-level regression of the built workspace. Never submits credentials or visits external sites."""

from pathlib import Path
import os
import socket
import threading
import time

from playwright.sync_api import sync_playwright
import uvicorn

from superip.app import create_app


def verify():
    root = Path(os.environ["TEMP"]).resolve() / "wb-key-ui"
    assert root.drive.upper() == "E:"
    folder = root / str(time.time_ns())
    folder.mkdir(parents=True)
    print(folder, flush=True)
    os.environ["SIP_COMMUNITY_HOME"] = str(folder / "data")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = "http://127.0.0.1:" + str(sock.getsockname()[1])
    app = create_app()
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    errors, external, failed = [], [], []
    try:
        for _ in range(720):
            if not thread.is_alive():
                raise RuntimeError("local server stopped")
            if server.started:
                break
            time.sleep(0.5)
        assert server.started
        print("isolated server ready", flush=True)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv("SIP_QA_BROWSER"),
                headless=True,
                args=[
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--disk-cache-dir=" + str(folder / "cache"),
                ],
            )
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(150000)

            def local_only(route):
                if not route.request.url.startswith(url + "/"):
                    external.append(route.request.url)
                    route.abort()
                else:
                    route.continue_()

            def button(title):
                return page.get_by_role("button", name=title, exact=True).filter(visible=True).first

            def shoot(name):
                page.wait_for_timeout(240)
                page.screenshot(path=folder / (name + ".png"))
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

            page.route("**/*", local_only)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("response", lambda r: failed.append(r.status) if r.status >= 400 else None)
            page.goto(url, wait_until="domcontentloaded", timeout=180000)
            page.get_by_role("dialog",name="运营全景").get_by_role("button",name="返回工作台",exact=True).click()
            print("initial DOM ready", flush=True)
            import httpx
            from superip.community_runtime.workbuddy import BASE

            calls = []

            def network(req):
                calls.append(str(req.url))
                assert req.headers["authorization"] == "Bearer wb_" + "a" * 43
                assert str(req.url) in (BASE + "verify", BASE + "voices")
                return httpx.Response(
                    200,
                    json=dict(
                        subject="1" * 64,
                        operations=[
                            "tts",
                            "lip_sync",
                            "voice_clone",
                            "photo_avatar",
                            "image_generate",
                            "audio_generate",
                            "speech_transcribe",
                            "speech_align",
                        ],
                        models=["rh-indextts2", "rh-gpt-image-2"],
                        rates={"speech_transcribe": "1", "speech_align": "2"},
                        voices=[],
                    ),
                )

            app.state.cloud_media.network = httpx.MockTransport(network)
            try:
                page.locator(".sidebar").get_by_text("设置中心", exact=True).click(
                    timeout=240000, no_wait_after=True
                )
            except Exception:
                shoot("initial-screen")
                print("initial view failed", errors, failed, flush=True)
                raise
            button("API Key 管理").click()
            item = page.get_by_label("超级 IP API Key", exact=True)
            item.wait_for()
            print("key form ready", flush=True)
            page.evaluate(
                "window.pywebview={api:{open_community_api_keys:async()=>{window.opened=true;return true}}}"
            )
            button("WorkBuddy 资源站申请 Key ↗").click()
            page.wait_for_function("window.opened===true")
            advanced = page.locator(".key-advanced")
            assert advanced.count() == 1 and not advanced.evaluate("node=>node.open")
            assert not page.get_by_label("RunningHub API Key", exact=True).is_visible()
            shoot("keys")
            item.fill("wb_" + "a" * 43)
            item.locator("xpath=ancestor::article").get_by_role("button", name="保存", exact=True).click()
            button("确认保存").click()
            test = button("测试连接")
            test.wait_for()
            assert not calls and not item.input_value()
            test.click()
            page.get_by_text("连接成功，可用服务有", exact=False).wait_for()
            assert calls == [BASE + "verify", BASE + "voices"]
            page.set_viewport_size({"width": 1000, "height": 680})
            shoot("checked")
            advanced.locator("summary").click()
            rh = page.get_by_label("RunningHub API Key", exact=True)
            rh.fill("fixture-direct")
            rh.locator("xpath=ancestor::article").get_by_role("button", name="保存", exact=True).click()
            button("优先直连").click()
            button("确认切换").click()
            button("改用超级 IP API").wait_for()
            assert app.state.community_store.route("runninghub")[0] == "runninghub"
            assert app.state.community_store.route("volcengine")[0] == "workbuddy"
            shoot("advanced")
            button("改用超级 IP API").click()
            button("确认切换").click()
            button("优先直连").wait_for()
            assert app.state.community_store.route("runninghub")[0] == "workbuddy"
            assert not (errors or external or failed), (errors, external, failed)
            print("Key UI passed")
            browser.close()
    finally:
        server.should_exit = True
        thread.join(25)
        sock.close()


if __name__ == "__main__":
    verify()
