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
    root = Path(os.environ["TEMP"]).resolve() / "motiongit-ui"
    assert root.drive.upper() == "E:"
    folder = root / str(time.time_ns())
    folder.mkdir(parents=True)
    print(folder, flush=True)
    os.environ["SIP_COMMUNITY_HOME"] = str(folder / "data")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = "http://127.0.0.1:" + str(sock.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    errors, external, failed = [], [], []
    try:
        for _ in range(180):
            if server.started:
                break
            time.sleep(0.5)
        assert server.started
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
            page.set_default_timeout(60000)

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
            page.goto(url, wait_until="domcontentloaded")
            page.get_by_role("dialog",name="运营全景").get_by_role("button",name="返回工作台",exact=True).click()
            page.locator(".sidebar").get_by_text("AI 剪辑", exact=True).click()
            action = button("获取 MotionGit 模板")
            action.wait_for()
            shoot("ai-edit")
            action.click()
            guide = page.locator("dialog[open] .mg-guide")
            guide.wait_for()
            assert guide.locator("a.mg-go").get_attribute("href") == "https://motiongit.com/templates?lang=zh"
            shoot("guide")
            page.evaluate("""() => {
                window.testPages = []; window.testText = '';
                window.pywebview = {api:{open_motiongit:async (key)=>{window.testPages.push(key);return key !== 'clients'}}};
                Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async t=>window.testText=t}});
            }""")
            guide.locator("details>summary").click()
            for shape, title in [("portrait", "9:16 竖屏"), ("landscape", "16:9 横屏")]:
                guide.get_by_role("button", name=title, exact=True).click()
                guide.locator("a.mg-go").click()
                assert page.evaluate("window.testPages.at(-1)") == shape
                button("复制网址").click()
                assert (
                    page.evaluate("window.testText")
                    == f"https://motiongit.com/templates?shape={shape}&lang=zh"
                )
                button("复制给 AI 的说明").click()
                assert title in page.evaluate("window.testText")
            guide.get_by_role("link", name="查看兼容客户端").click()
            assert guide.locator("textarea").input_value() == "https://motiongit.com/clients?lang=zh"
            page.evaluate("() => {navigator.clipboard.writeText=async()=>{throw Error('denied')}}")
            button("复制给 AI 的说明").click()
            assert ".motion" in guide.locator("textarea").input_value()
            page.keyboard.press("Escape")
            guide.wait_for(state="hidden")
            assert action.evaluate("(el)=>document.activeElement===el")
            page.locator(".aes-empty").evaluate("""el=>{
              const d=new DataTransfer(); d.items.add(new File(['local-test'],'not-uploaded.motion'));
              el.dispatchEvent(new DragEvent('drop',{dataTransfer:d,bubbles:true,cancelable:true}));
            }""")
            guide.locator(".mg-drop").get_by_text("not-uploaded.motion").wait_for()
            from playwright.sync_api import expect

            expect(button("确认并导入")).to_be_enabled(timeout=10000)
            page.keyboard.press("Escape")
            if os.getenv("SIP_QA_MOTION"):
                button("导入本地模板").click()
                guide.locator('input[accept=".motion,.zip"]').set_input_files(os.environ["SIP_QA_MOTION"])
                button("确认并导入").click()
                guide.locator(".mg-feedback:not(:empty)").wait_for()
                page.wait_for_function(
                    "() => !document.querySelector('.mg-local .mg-drop:disabled')", timeout=180000
                )
                shoot("imported")
                assert guide.locator(".mg-record").count() == 1, guide.locator(".mg-feedback").inner_text()
                button("隐藏此版本").click()
                button("恢复此版本").wait_for()
                button("恢复此版本").click()
                button("隐藏此版本").wait_for()
                button("返回工作台").click()
            page.locator(".sidebar").get_by_text("爆款流水线", exact=True).click()
            page.get_by_text("新建制作", exact=True).filter(visible=True).first.click()
            pick = page.locator(".tb-compact:visible .mg-trigger").first
            pick.wait_for()
            pick.scroll_into_view_if_needed()
            page.locator(".tb-compact:visible .tb-card").first.wait_for()
            if os.getenv("SIP_QA_MOTION"):
                card = page.locator('.tb-compact:visible [data-effect-id^="tpl.motiongit-local-"]').first
                card.wait_for()
                card.locator(".tb-use").click()
                card.get_by_text("已选用", exact=True).wait_for()
                assert card.get_attribute("data-template-state") == "ready"
            shoot("compact")
            pick.click()
            guide.wait_for()
            assert "shape=portrait" in guide.locator("a.mg-go").get_attribute("href")
            shoot("vertical")
            page.keyboard.press("Escape")
            page.locator(".tb-compact:visible .tb-browse-all").first.click()
            library = page.locator("dialog[open] .tb-library:visible").first
            library.get_by_role("button", name="获取 MotionGit 模板").click()
            guide.wait_for()
            page.set_viewport_size({"width": 1000, "height": 680})
            shoot("nested")
            assert guide.locator("li").last.evaluate("(el)=>el.getBoundingClientRect().bottom < innerHeight")
            page.keyboard.press("Escape")
            assert library.is_visible()
            assert not guide.is_visible()
            assert not (errors or external or failed), (errors, external, failed)
            print(
                "Guide entry points, aspect, desktop/browser destinations, copy fallback, drop, picker, focus and nested dialogs passed."
            )
            browser.close()
    finally:
        server.should_exit = True
        thread.join(25)
        sock.close()


if __name__ == "__main__":
    verify()
