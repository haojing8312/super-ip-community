"""Browser-level regression of the built workspace. Never submits credentials or visits external sites."""

from io import BytesIO
from pathlib import Path
import os
import re
import socket
import threading
import time

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright
import uvicorn

from superip.app import create_app


def assert_autoplay(dialog):
    """Restrict this check to display controls. Monitors must still be pausable."""
    forbidden = re.compile(r"^(播放|暂停|继续)(动画|显示)?$")
    assert not dialog.get_by_role("button", name=forbidden).count()
    assert not dialog.locator(".hq-play, .hq-paused").count()
    assert not dialog.get_by_text("已暂停显示", exact=True).count()


def motion_samples(page, board):
    """Compare the room and radar independently so a lively spider can't mask a still room."""
    assert_autoplay(board)
    page.mouse.move(2, 2)
    page.wait_for_timeout(350)
    zones = {}
    for name in ("room", "radar"):
        bounds = board.locator(".hq-" + name).bounding_box()
        assert bounds, name
        x, y = bounds["x"], bounds["y"]
        zones[name] = tuple(map(round, (x, y, x + bounds["width"], y + bounds["height"])))

    changes = {name: [] for name in zones}
    previous = None
    for index in range(6):
        if index:
            page.wait_for_timeout(410)
        with Image.open(BytesIO(page.screenshot())) as image:
            frame = image.convert("RGB")
        if previous is not None:
            for name, rect in zones.items():
                diff = ImageChops.difference(previous.crop(rect), frame.crop(rect))
                r, g, b = diff.split()
                # Ignore tiny channel differences from antialiasing.
                changed = sum(ImageChops.lighter(r, ImageChops.lighter(g, b)).histogram()[17:])
                changes[name].append(changed / (diff.width * diff.height))
        previous = frame
    print("Studio motion", page.viewport_size, page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"), changes, flush=True)
    for name, fractions in changes.items():
        minimum = 0.001 if name == "room" else 0.01
        assert sum(fractions) / len(fractions) > minimum, (name, fractions)
    assert board.locator(".hq-lane b").all_text_contents() == ["0"] * 4
    assert board.locator(".hq-rail > button:first-child b").inner_text() == "0"
    assert not board.locator(".hq-desk.busy, .hq-crew .busy, .hq-step.busy, .hq-note, .hq-parcel").count()
    assert board.get_by_role("button", name="工作回放", exact=True).is_disabled()


def verify():
    root = Path(os.environ["TEMP"]).resolve() / "lead-ui"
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
        started=time.monotonic()
        # Default remains 90 seconds. A separate slow-disk diagnostic can
        # measure cold setup without changing the UI action deadlines.
        budget=int(os.environ.get("SIP_QA_STARTUP_SECONDS","90"))
        print("Cold startup budget (seconds):",budget,flush=True)
        for _ in range(2*budget):
            if server.started:
                break
            time.sleep(0.5)
        print("Cold startup elapsed (seconds):",round(time.monotonic()-started,1),flush=True)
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
            # No network: exercise the actual host extractor against a synthetic rendered page.
            import json
            from superip.browser_extract import DOM_SCRIPT
            from superip.community_runtime.lead_browser import comment_script

            fixture = browser.new_page()
            video = "https://www.douyin.com/video/2345678"
            fixture.route(
                "**/*",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html; charset=utf-8",
                    body="""
            <div data-e2e="comment-list"><div data-e2e="comment-item">
            <a href="/user/local_x">提问者</a><span data-e2e="comment-content">怎么预约？</span>
            <span data-e2e="comment-time">昨天·上海</span>
            <div data-e2e="comment-item"><a href="/user/local_y">另一位</a><div>准备周六去</div><button>回复</button></div>
            </div></div>""",
                ),
            )
            fixture.goto(video)
            records = json.loads(fixture.evaluate(comment_script(DOM_SCRIPT, video)))["lead_comments"]
            assert [r["text"] for r in records] == ["怎么预约？", "准备周六去"], records
            assert records[0]["region"] == "上海" and records[0]["profile"].endswith("/local_x")
            assert not json.loads(fixture.evaluate(comment_script(DOM_SCRIPT, video + "9"))).get(
                "lead_comments"
            )
            fixture.close()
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
            writes = []
            def record_write(req):
                if ("/api/acquisition" in req.url or "/api/task-activity/" in req.url) and req.method!="GET":
                    writes.append(req.method)
            page.on("request",record_write)
            page.emulate_media(reduced_motion="reduce")
            page.goto(url, wait_until="domcontentloaded")
            board = page.get_by_role("dialog", name="运营全景")
            board.locator(".hq-board").wait_for()
            assert page.evaluate("document.querySelector('.overview-dialog').matches(':modal')")
            assert board.evaluate("el => el.clientWidth===innerWidth && el.clientHeight===innerHeight")
            page.wait_for_function("document.querySelector('.hq-status')?.textContent==='实时更新'")
            page.wait_for_timeout(650)
            shoot("studio-launch")
            assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
            motion_samples(page, board)
            page.emulate_media(reduced_motion="no-preference")
            motion_samples(page, board)
            page.emulate_media(reduced_motion="reduce")
            motion_samples(page, board)
            if page.evaluate("document.fullscreenEnabled"):
                board.get_by_title("全屏",exact=True).click()
                board.get_by_title("退出全屏",exact=True).click()
                board.get_by_title("全屏",exact=True).wait_for()
            board.get_by_role("button", name="返回工作台", exact=True).click()
            workflow = page.locator('.app-layout[data-page="video_copy"]')
            workflow.wait_for()
            assert not page.locator(".sidebar").get_by_text("工作台总览", exact=True).count()
            assert not page.locator(".workbench-home, .home-hq").count()
            assert page.locator(".sidebar").get_by_text("AI 传媒总部", exact=True).count() == 1

            def enter_studio():
                page.locator(".sidebar").get_by_text("AI 传媒总部", exact=True).click()
                board.locator(".hq-board").wait_for()
                assert_autoplay(board)

            page.set_viewport_size({"width":1428,"height":730})
            page.locator("button.chrome-brand").click()
            board.locator(".hq-board").wait_for()
            assert_autoplay(board)
            shoot("studio-brand")
            page.keyboard.press("Escape")
            board.wait_for(state="detached")
            workflow.wait_for()

            page.set_viewport_size({"width":1000,"height":680})
            page.emulate_media(reduced_motion="reduce")
            page.goto(url+"/?open=studio#studio",wait_until="domcontentloaded")
            board.locator(".hq-board").wait_for()
            page.wait_for_function("document.querySelector('.hq-status')?.textContent==='实时更新'")
            motion_samples(page, board)
            shoot("studio-narrow-reduced")
            page.keyboard.press("Escape")
            board.wait_for(state="detached")
            workflow.wait_for()
            assert not writes
            page.set_viewport_size({"width":1280,"height":800})
            enter_studio()
            board.locator(".hq-crew button").nth(3).click()
            writing=page.locator('.app-layout[data-page="creation"] .topic-view-tabs .active').filter(has_text="我的稿件")
            writing.wait_for()
            enter_studio()
            board.get_by_role("button", name="返回工作台", exact=True).click()
            board.wait_for(state="detached")
            writing.wait_for()
            enter_studio()
            board.get_by_role("button",name="后期剪辑",exact=True).click()
            editing=page.locator('.app-layout[data-page="ai_edit"]')
            editing.wait_for()
            enter_studio()
            page.keyboard.press("Escape")
            board.wait_for(state="detached")
            editing.wait_for()
            enter_studio()
            board.locator(".hq-crew button").last.click()
            board.wait_for(state="detached")
            root = page.locator(".lead-desk")
            root.get_by_text("新建任务", exact=True).wait_for()
            shoot("start")
            # Verify the integrated read-only dashboard against the local application.
            button("获客雷达").click()
            web=page.get_by_role("dialog",name="获客雷达")
            web.locator('canvas[aria-label="等待新评论"]').wait_for()
            web.locator(".radar-loading").wait_for(state="detached")
            assert_autoplay(web)
            assert not web.locator('input[type="range"]').count()
            assert not web.get_by_text("模拟",exact=False).count()
            web.get_by_role("button",name="查看全部评论").click()
            web.get_by_text("全部评论 · 0",exact=True).wait_for()
            web.get_by_role("button",name="返回雷达").click()
            shoot("weaver-waiting")
            canvas = web.locator("canvas")
            initial = canvas.screenshot()
            page.wait_for_timeout(450)
            assert canvas.screenshot() != initial, "independent radar should move before pointer input"
            canvas.hover(position={"x": 500, "y": 330})
            page.wait_for_timeout(400)
            assert canvas.screenshot() != initial, "idle spider must move without inventing comments"
            assert not web.locator('input[type="range"]').count()
            web.get_by_role("button",name="运营全景").click()
            radar=page.get_by_role("dialog",name="运营全景")
            radar.wait_for()
            def studio_view():
                radar.locator(".hq-board").wait_for()
                assert radar.locator(".hq-crew button").count()==14
                assert radar.locator(".hq-step").count()==6
                assert radar.locator(".hq-radar canvas").count()==1
                page.wait_for_function("document.querySelector('.hq-status')?.textContent==='实时更新'")
                page.wait_for_timeout(700)
            studio_view()
            assert button("工作回放").is_disabled()
            assert radar.locator(".hq-lane b").all_text_contents()==["0"]*4
            shoot("studio-empty")
            radar.locator(".hq-step").first.click()
            radar.get_by_text("暂无记录",exact=True).wait_for()
            button("返回全景").click()
            button("数据明细").click()
            page.wait_for_function("document.querySelector('.flow-sync')?.textContent.includes('正在同步')===false")
            shoot("flow-initial")
            radar.get_by_text("实时更新",exact=True).wait_for()
            radar.get_by_text("暂无任务记录",exact=True).wait_for()
            assert radar.locator(".flow-stage").count()==6
            assert radar.locator(".flow-summary b").all_text_contents()==["0"]*6
            assert radar.locator(".flow-intent-rows b").all_text_contents()==["0"]*6
            assert not radar.get_by_text("模拟",exact=False).count()
            assert not radar.locator(".flow-rows button").count()
            assert not radar.locator(".flow-stage.is-active").count()
            assert_autoplay(radar)
            radar.get_by_text("实时更新",exact=True).wait_for()
            page.wait_for_function("Array.from(document.querySelectorAll('.flow-shell img')).every(img=>img.naturalWidth>0)")
            def counts():
                return radar.locator(".flow-intent-rows b").all_text_contents()
            def summary():
                return radar.locator(".flow-summary b").all_text_contents()
            shoot("flow-empty")
            button("关闭").click()
            assert not writes
            page.remove_listener("request",record_write)
            button("导入评论").click()
            root.locator("textarea").fill(
                "小林|上海|周末能不能来店里，怎么预约？\n阿禾|成都|想了解具体价格\n青松|杭州|在家冲咖啡总是有点苦\n南山|杭州|好看"
            )
            button("导入并判定").click()
            root.get_by_text("已完成", exact=False).first.wait_for()
            page.on("request",record_write)
            button("获客雷达").click()
            web.get_by_text("最近 4 条回放",exact=False).wait_for()
            web.locator(".radar-loading").wait_for(state="detached")
            assert_autoplay(web)
            bar = web.get_by_label("回放进度")
            page.wait_for_function("Number(document.querySelector('.radar-seek')?.value) > 0.15")
            rect = bar.bounding_box()
            assert rect
            y = rect["y"] + rect["height"] / 2
            page.mouse.move(rect["x"] + rect["width"] * 0.2, y)
            page.mouse.down()
            try:
                page.mouse.move(rect["x"] + rect["width"] * 0.405, y, steps=4)
                page.wait_for_function("document.querySelector('.radar-seek')?.getAttribute('aria-valuetext') === '00:02'")
                held = float(bar.input_value())
                assert 2.5 < held < 3, held
                shoot("weaver-pick")
                assert float(bar.input_value()) == held
            finally:
                page.mouse.up()
            page.wait_for_function("held => Number(document.querySelector('.radar-seek')?.value) > held + 0.15", arg=held)
            web.get_by_role("button",name="查看高意向",exact=True).click()
            web.get_by_text("高意向 · 2",exact=True).wait_for()
            web.get_by_role("button",name="返回雷达").click()
            web.get_by_role("button",name="切换倍速").click()
            web.get_by_role("button",name="从头回放").click()
            page.wait_for_function("() => {const v=Number(document.querySelector('.radar-seek')?.value);return v>.38 && v<2.5}")
            page.wait_for_function("() => {const b=document.querySelector('.radar-seek');return b.value===b.max}", timeout=20000)
            final_frame = canvas.screenshot()
            page.wait_for_timeout(450)
            assert canvas.screenshot() != final_frame, "idle patrol should continue after the last flight"
            assert bar.input_value() == bar.get_attribute("max")
            assert_autoplay(web)
            button("关闭雷达").click()
            button("运营全景").click()
            studio_view()
            assert radar.locator(".hq-lane b").all_text_contents()==["2","1","1","4"]
            page.set_viewport_size({"width":1600,"height":900})
            button("工作回放").click()
            page.wait_for_timeout(1880)
            shoot("studio-pick")
            assert_autoplay(radar)
            button("导演模式").click()
            assert button("导演模式").get_attribute("aria-pressed")=="true"
            button("返回实时").click()
            radar.locator(".hq-lane").first.click()
            radar.locator(".flow-details article").first.wait_for()
            assert radar.locator(".flow-details article").count()==2
            button("返回全景").click()
            button("进入独立获客雷达").click()
            web.get_by_text("最近 4 条回放",exact=False).wait_for()
            web.get_by_role("button", name="运营全景", exact=True).click()
            page.set_viewport_size({"width":1280,"height":800})
            button("数据明细").click()
            radar.get_by_text("实时更新",exact=True).wait_for()
            radar.get_by_text("全部评论 · 4",exact=False).first.wait_for()
            assert counts()==["2","0","0","1","0","1"]
            radar.locator(".flow-rows button").first.wait_for()
            radar.locator(".flow-stage").last.click()
            radar.locator(".flow-details article").first.wait_for()
            assert "导入评论" in radar.locator(".flow-details").inner_text()
            button("返回全景").click()
            shoot("flow-real")
            radar.get_by_role("button",name="查看全部评论",exact=True).click()
            radar.locator(".flow-sheet").get_by_text("全部评论 · 4",exact=True).wait_for()
            radar.get_by_text("想了解具体价格",exact=True).wait_for()
            radar.get_by_role("button",name="回到评论判定").first.click()
            radar.wait_for(state="detached")
            root.get_by_label("跟进备注").wait_for()
            assert not writes
            page.remove_listener("request",record_write)
            button("线索库").click()
            root.get_by_text("阿禾", exact=True).wait_for()
            root.get_by_text("小林", exact=True).click()
            root.get_by_label("跟进备注").fill("已预约周六的体验课")
            root.get_by_label("更新跟进进度").select_option("已联系")
            root.get_by_text("已预约周六的体验课", exact=True).wait_for()
            shoot("leads")
            page.set_viewport_size({"width": 1000, "height": 680})
            shoot("narrow")
            root.get_by_label("回复草稿").fill("你好，{昵称}，方便聊聊具体需求吗？")
            button("加入私信队列").click()
            button("登记已完成").click()
            button("查看记录").click()
            root.get_by_text("你好，小林，方便聊聊具体需求吗？", exact=True).wait_for()
            button("人设与话术").click()
            button("私信话术").click()
            root.get_by_label("名称", exact=True).fill("预约")
            root.get_by_label("内容", exact=True).fill("你好，{昵称}")
            button("保存").click()
            root.get_by_text("预约", exact=True).wait_for()
            button("采集任务").click()
            button("关键词搜索").click()
            root.get_by_label("搜索关键词").fill("手冲咖啡课程")
            button("设为监控").click()
            button("开启监控").click()
            button("暂停").click()
            button("恢复").wait_for()
            shoot("monitors")

            # A single synthetic workbench account. No native host, credentials or platform actions.
            service = app.state.leads
            owner = "local-creator"
            profile = service.browser.sessions.profiles.for_reading(owner, "douyin")["id"]
            service.put(owner, "verified", {"id": profile, "hash": "c" * 64})
            for channel, name, recipient in [("私信", "小齐", "demo1"), ("关注", "阿禾", "demo2")]:
                service.put(
                    owner,
                    "queue",
                    dict(
                        id=recipient,
                        lead="",
                        binding=profile,
                        name=name,
                        text="你好，你想了解周末的体验课吗？" if channel == "私信" else "",
                        url="https://www.douyin.com/user/" + recipient,
                        channel=channel,
                        status="待处理",
                        created_at="2026-12-14T12:00:00Z",
                    ),
                )
            page.set_viewport_size({"width": 1280, "height": 820})
            button("采集任务").click()
            button("刷新").click()
            page.get_by_label("获客使用的抖音账号").select_option(profile, timeout=15000)
            button("跟进队列").click()
            if button("查看待办").count():
                button("查看待办").click()
            button("选择前 2 条").click(timeout=10000)
            execute = button("批量执行（2）")
            assert execute.is_disabled()
            root.get_by_text("已确认有权向本批对象发送所选私信", exact=True).click()
            assert execute.is_enabled()
            shoot("batch")
            execute.click()
            button("确认执行").wait_for()
            shoot("confirmation")
            page.keyboard.press("Escape")
            button("采集任务").click()
            button("养号互动").click()
            root.get_by_label("搜索关键词").fill("手冲咖啡")
            root.get_by_label("点赞计划（%）").fill("20")
            root.get_by_label("收藏计划（%）").fill("10")
            shoot("nurture")
            button("自动养号").click()
            button("确认执行").wait_for()
            page.keyboard.press("Escape")
            button("关键词搜索").click()
            root.get_by_label("搜索关键词").fill("手冲咖啡")
            root.locator(".ld-execution summary").click()
            root.get_by_label("自动关注", exact=True).check()
            button("监控并触达").click()
            button("确认执行").wait_for()
            page.keyboard.press("Escape")
            button("跟进队列").click()
            root.get_by_text("抖音作品 · 分步发布",exact=True).click()
            root.get_by_label("作品标题",exact=True).fill("手冲咖啡体验")
            root.get_by_label("作品简介",exact=True).fill("仅供测试，不发布")
            button("提交作品").click()
            button("确认发布到抖音").wait_for()
            page.keyboard.press("Escape")
            assert not service.rows(owner,"publish")
            assert all(not r.get("execution") for r in service.rows(owner, "run"))
            assert all(not r.get("execution") for r in service.rows(owner, "monitor"))
            assert not service.rows(owner, "receipt")
            assert not (errors or external or failed), (errors, external, failed)
            root.get_by_label("获客平台",exact=True).select_option("xhs")
            button("连接小红书").wait_for()
            button("采集任务").click()
            button("导入评论").click()
            root.get_by_label("评论内容").fill("小红|成都|求价")
            button("导入并判定").click()
            root.get_by_text("已完成",exact=False).first.wait_for()
            button("线索库").click()
            root.get_by_text("小红",exact=True).click()
            assert not root.get_by_text("小林",exact=True).count()
            root.get_by_label("查看全部平台").check()
            root.get_by_text("小林",exact=True).wait_for()
            page.on("request",record_write)
            button("运营全景").click()
            button("数据明细").click()
            radar.get_by_text("实时更新",exact=True).wait_for()
            radar.get_by_text("全部评论 · 5",exact=False).first.wait_for()
            assert counts()==["3","0","0","1","0","1"]
            page.set_viewport_size({"width":1600,"height":900})
            assert summary()==["2","0","0","0","2","0"],summary()
            radar.get_by_role("button",name="近 24 小时",exact=True).click()
            radar.get_by_text("按最后更新时间 · 2 项",exact=True).wait_for()
            radar.get_by_role("button",name="最近更新",exact=True).click()
            shoot("flow-wide")
            radar.get_by_label("评论平台").select_option("xhs")
            radar.get_by_text("全部评论 · 1",exact=False).first.wait_for()
            page.set_viewport_size({"width":1000,"height":680})
            shoot("flow-xhs")
            radar.get_by_role("button",name="查看高意向",exact=True).click()
            radar.get_by_text("求价",exact=True).wait_for()
            assert not radar.get_by_text("想了解具体价格",exact=True).count()
            page.keyboard.press("Escape")
            radar.get_by_label("评论平台").select_option("douyin")
            radar.get_by_text("全部评论 · 4",exact=False).first.wait_for()
            radar.get_by_label("评论账号").select_option(profile)
            radar.get_by_text("全部评论 · 0",exact=False).first.wait_for()
            radar.get_by_label("评论账号").select_option(":local")
            radar.get_by_text("全部评论 · 4",exact=False).first.wait_for()
            page.keyboard.press("Escape")
            radar.wait_for(state="detached")
            assert root.get_by_label("获客平台",exact=True).input_value()=="xhs"
            assert not writes
            page.remove_listener("request",record_write)
            button("获客复盘").click()
            button("行业对标").click()
            button("生成选题").first.click()
            root.get_by_label("选题草稿").fill("咨询前要准备哪些材料？")
            button("加入内容计划").click()
            root.get_by_text("已加入内容计划的获客选题。",exact=True).wait_for()
            shoot("xhs-review")
            page.set_viewport_size({"width":1000,"height":680})
            shoot("xhs-narrow")
            page.locator(".sidebar").get_by_text("内容计划",exact=True).click()
            page.locator(".plan-workspace").get_by_text("咨询前要准备哪些材料？",exact=True).wait_for()
            page.locator(".plan-workspace").get_by_text("创建口播稿",exact=True).click()
            page.locator("#creation-topic").wait_for()
            assert page.locator("#creation-topic").input_value()=="咨询前要准备哪些材料？"
            assert not (errors or external or failed),(errors,external,failed)
            # Feed the real local queue in an isolated, offline installation.
            # Data details must keep polling and show the worker result without manual refresh.
            from superip.community_runtime.leads import Action, Source
            from uuid import uuid4
            page.locator(".sidebar").get_by_text("智能获客", exact=True).click()
            button("运营全景").click()
            button("数据明细").click()
            radar.get_by_text("实时更新",exact=True).wait_for()
            radar.get_by_label("评论平台").select_option("")
            radar.get_by_label("评论账号").select_option("")
            radar.get_by_text("全部评论 · 5",exact=False).first.wait_for()
            page.on("request",record_write)
            from unittest.mock import patch
            gate = threading.Event()
            original = service.execute
            def controlled(user, run):
                if not gate.wait(50):
                    raise AssertionError("test worker was not released")
                return original(user, run)
            with patch.object(service, "execute", controlled):
                try:
                    service.act(owner, Action(op="start",request=uuid4().hex,
                        config=Source(platform="xhs", mode="manual", lines="本地验收|上海|私有化部署怎么报价")))
                    radar.get_by_role("button", name="智能获客 · 执行中 1",exact=True).wait_for(timeout=35000)
                    assert summary()==["3","1","0","0","2","0"],summary()
                    shoot("flow-running")
                    button("返回 AI 传媒总部").click()
                    radar.get_by_role("button",name="获客 · 执行中 1",exact=True).wait_for()
                    assert radar.locator(".hq-crew .busy").count()==1
                    assert radar.locator(".hq-step.busy").count()==1
                    button("导演模式").click()
                    shoot("studio-narrow")
                    button("数据明细").click()
                    assert_autoplay(radar)
                    radar.get_by_text("实时更新",exact=True).wait_for()
                    assert radar.get_by_text("全部评论 · 5",exact=False).count()
                finally:
                    gate.set()
            with page.expect_response(lambda resp: resp.url.endswith("/api/acquisition") and resp.request.method=="GET") as updated:
                pass
            assert updated.value.status==200
            assert_autoplay(radar)
            radar.get_by_text("全部评论 · 6",exact=False).first.wait_for()
            assert counts()==["4","0","0","1","0","1"]
            radar.get_by_role("button",name="智能获客 · 已记录 3",exact=True).wait_for()
            assert summary()==["3","0","0","0","3","0"],summary()
            shoot("flow-updated")
            button("关闭").click()
            button("获客雷达").click()
            web.get_by_role("button",name="查看全部平台").click()
            web.get_by_text("最近 6 条回放",exact=False).wait_for()
            web.get_by_role("button",name="小红书",exact=True).click()
            web.get_by_text("最近 2 条回放",exact=False).wait_for()
            web.get_by_role("button",name="查看全部评论").click()
            web.get_by_text("全部评论 · 2",exact=True).wait_for()
            assert not web.get_by_text("想了解具体价格",exact=True).count()
            web.get_by_role("button",name="回到评论判定").first.click()
            root.get_by_label("跟进备注").wait_for()
            assert not writes and not (errors or failed or external),(writes,errors,failed,external)
            print("Lead workspace check passed")
            browser.close()
    finally:
        server.should_exit = True
        thread.join(25)
        sock.close()


if __name__ == "__main__":
    verify()
