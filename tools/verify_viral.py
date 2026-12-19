"""Offline full-app smoke test of viral plans. No account, AI invocation or paid job."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
import uvicorn

from superip.app import create_app


def fixture_video(dest: Path):
    """Two distinct shots. VP9 in MP4 also works in Chromium without licensed AVC."""
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=360x480:r=20:d=3",
            "-f",
            "lavfi",
            "-i",
            "smptebars=s=360x480:r=20:d=4",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[out]",
            "-map",
            "[out]",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libvpx-vp9",
            "-threads",
            "2",
            "-speed",
            "6",
            "-deadline",
            "realtime",
            "-movflags",
            "+faststart",
            str(dest),
        ],
        check=True,
        timeout=90,
    )


def exercise_industry(page, root, folder, routes):
    """Keep pre-existing client facts intact. Industry kits are inert until applied."""
    samples = Path(__file__).resolve().parents[1] / "examples" / "industry"
    kits = [json.loads((samples / (name + ".json")).read_text("utf-8-sig"))
            for name in ("cafe", "retail", "factory")]
    section = root.locator(".industry")
    dialog = page.get_by_role("dialog", name="行业包预览与自检")
    load = section.locator('input[type="file"]')
    goal = root.get_by_label("这条视频想打动谁", exact=True)
    original = goal.input_value()
    grant = root.locator(".replica-summary").get_by_role("checkbox")
    grant.check()

    def action(name):
        return dialog.get_by_role("button", name=name, exact=True)

    def preview(kit):
        section.get_by_text(kit["name"], exact=True).click()
        expect(dialog.get_by_role("heading", name=kit["name"], exact=True)).to_be_visible()
        expect(dialog.locator(".industry-check")).to_contain_text("本机自检通过")
        expect(dialog.get_by_text(kit["materials"][0], exact=True)).to_be_visible()

    def picture(name):
        page.screenshot(path=folder / (name + ".png"))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 2")

    page.set_viewport_size({"width": 1640, "height": 1180})
    expect(section.locator(".industry-list button")).to_have_count(3)
    for i, kit in enumerate(kits):
        preview(kit)
        if i:
            expect(action("先切换至" + ["深度复刻", "短剧带货", "多图成片"][i])).to_be_disabled()
        if i == 0:
            picture("05-industry-wide")
        action("关闭行业包预览与自检").click()
        expect(goal).to_have_value(original)
        expect(grant).to_be_checked()

    changed = json.loads(json.dumps(kits[0]))
    changed["name"] = "门店 · 周末咨询"
    changed["intent"] = ["周末试课", "双人档期"]
    changed["negative"] = ["互关", "招聘"]
    changed["brief"]["goal"] = "初次到店的两人家庭"
    preview(kits[0])
    action("编辑 JSON").click()
    area = dialog.locator("textarea")
    area.fill(json.dumps({**changed, "authorized": True}, ensure_ascii=False))
    action("校验修改").click()
    expect(dialog.get_by_role("alert")).to_contain_text("字段")
    bad_brief = {**changed["brief"], "cta": changed["avoid"][0]}
    area.fill(json.dumps({**changed, "brief": bad_brief}, ensure_ascii=False))
    action("校验修改").click()
    expect(dialog.locator(".industry-check")).to_contain_text(changed["avoid"][0])
    expect(action("仅应用分镜")).to_be_disabled()
    action("编辑 JSON").click()
    area.fill(json.dumps({**changed, "negative": ["周末"]}, ensure_ascii=False))
    action("校验修改").click()
    expect(dialog.locator(".industry-check")).to_contain_text("高意向词会被排除")
    for label in ("导出行业包", "仅应用分镜", "带筛选词去获客"):
        expect(action(label)).to_be_disabled()
    action("编辑 JSON").click()
    area.fill(json.dumps(changed, ensure_ascii=False))
    action("校验修改").click()
    expect(dialog.locator(".industry-check")).to_contain_text("本机自检通过")
    with page.expect_download() as download:
        action("导出行业包").click()
    package = folder / "industry.json"
    download.value.save_as(package)
    assert json.loads(package.read_text("utf-8-sig")) == changed
    action("关闭行业包预览与自检").click()

    invalid = folder / "invalid-industry.json"
    invalid.write_text(json.dumps({**changed, "api_key": "not-a-credential"}), encoding="utf8")
    load.set_input_files(invalid)
    expect(section.get_by_role("alert")).to_contain_text("字段")
    expect(dialog).to_have_count(0)
    expect(goal).to_have_value(original)
    expect(grant).to_be_checked()

    # An incompatible recipe needs an explicit switch. Selecting one does not apply it.
    routes.get_by_role("button", name=re.compile("短剧带货")).click()
    preview(kits[1])
    expect(action("仅应用分镜")).to_be_enabled()
    action("关闭行业包预览与自检").click()
    routes.get_by_role("button", name=re.compile("深度复刻")).click()
    grant.check()
    page.set_viewport_size({"width": 1000, "height": 680})
    load.set_input_files(package)
    expect(dialog.get_by_role("heading", name=changed["name"], exact=True)).to_be_visible()
    picture("06-industry-narrow")
    action("带筛选词去获客").scroll_into_view_if_needed()
    picture("06-industry-narrow-apply")
    expect(goal).to_have_value(original)
    expect(grant).to_be_checked()
    action("仅应用分镜").click()
    expect(goal).to_have_value(changed["brief"]["goal"])
    expect(root.get_by_label("镜头 1 台词", exact=True)).to_have_value(changed["brief"]["beats"][0]["line"])
    expect(grant).not_to_be_checked()
    expect(root.locator(".replica-selected-asset")).to_have_count(2)

    section.get_by_role("button", name="继续编辑", exact=True).click()
    action("带筛选词去获客").click()
    desk = page.locator(".lead-desk")
    offer = desk.locator(".ld-kit-import")
    expect(offer).to_contain_text(changed["name"])
    expect(offer).to_contain_text(" ".join(changed["intent"]))
    expect(offer).to_contain_text(" ".join(changed["negative"]))
    desk.get_by_text("高级筛选与意向词", exact=True).click()
    intent = desk.get_by_label("高意向词", exact=True)
    exclude = desk.get_by_label("评论排除", exact=True)
    expect(intent).to_have_value("")
    expect(exclude).to_have_value("")
    intent.fill("原意向")
    exclude.fill("原排除")
    desk.get_by_label("评论地区", exact=True).fill("上海")
    offer.get_by_role("button", name="替换本次筛选词", exact=True).click()
    expect(offer).to_have_count(0)
    expect(intent).to_have_value(" ".join(changed["intent"]))
    expect(exclude).to_have_value(" ".join(changed["negative"]))
    expect(desk.get_by_label("评论地区", exact=True)).to_have_value("上海")
    intent.scroll_into_view_if_needed()
    page.screenshot(path=folder / "07-industry-filters.png")
    # Rejecting an incoming package must not implicitly replace the current workspace filters.
    page.locator(".sidebar").get_by_text("爆款视频复刻", exact=True).click()
    preview(kits[1])
    action("带筛选词去获客").click()
    expect(offer).to_contain_text(kits[1]["name"])
    desk.get_by_text("高级筛选与意向词", exact=True).click()
    intent.fill("原有咨询")
    exclude.fill("广告")
    offer.get_by_role("button", name="忽略行业包", exact=True).click()
    expect(offer).to_have_count(0)
    expect(intent).to_have_value("原有咨询")
    expect(exclude).to_have_value("广告")
    print("Industry previews, validation, export, import, explicit handoff and dismissal passed", flush=True)


def exercise(browser, url, folder, blocked):
    errors, failed, calls = [], [], []
    check_industry = False
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
        accept_downloads=True,
        service_workers="block",
    )

    def only_local(route):
        req = route.request
        if not req.url.startswith(url + "/"):
            blocked.append("external")
            return route.abort()
        path = req.url[len(url) :].split("?", 1)[0]
        if req.method != "GET":
            if check_industry:
                blocked.append(path)
                return route.abort()
            calls.append(path)
            if (
                re.search(r"/(quotes|submit|transcriptions|publish)$", path)
                or "/generation/submit" in path
                or (path == "/api/viral/analyze" and req.post_data_json.get("mode") != "local")
            ):
                blocked.append(path)
                return route.abort()
        route.continue_()

    context.route("**/*", only_local)
    page = context.new_page()
    page.set_default_timeout(60000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "response", lambda r: failed.append((r.url.split("?", 1)[0], r.status)) if r.status >= 400 else None
    )
    root = page.locator('.replica-workspace[data-scenario="viral"]')

    def button(text):
        return root.get_by_role("button", name=text, exact=True)

    def textbox(label):
        return root.get_by_label(label, exact=True)

    routes = root.get_by_role("group", name="选择复刻方式")

    def open_workspace(*, from_studio=False):
        page.goto(url, wait_until="domcontentloaded")
        studio = page.get_by_role("dialog", name="运营全景")
        if from_studio:
            studio.get_by_role("button", name="爆款视频复刻", exact=True).click()
        else:
            studio.get_by_role("button", name="返回工作台", exact=True).click()
            page.locator(".sidebar").get_by_text("爆款视频复刻", exact=True).click()
        root.wait_for()
        expect(routes.locator("button")).to_have_count(3)

    def shot(name: str):
        page.screenshot(path=folder / (name + ".png"))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert root.evaluate("el => el.scrollWidth <= el.clientWidth + 2"), name

    try:
        open_workspace(from_studio=True)
        for name in ("短剧带货", "多图成片", "深度复刻"):
            option = routes.get_by_role("button", name=re.compile(name))
            option.click()
            expect(option).to_have_attribute("aria-pressed", "true")
            expect(root.locator(".replica-source")).to_have_count(0 if name == "多图成片" else 1)
        shot("01-routes")
        # Preload a portable recipe before the first video is attached.
        sample_file = Path(__file__).resolve().parents[1] / "examples" / "viral" / "cafe.json"
        sample = json.loads(sample_file.read_text(encoding="utf-8-sig"))
        button("预览示例 · 手冲咖啡").click()
        expect(root.locator(".vd-beat")).to_have_count(0)
        button("应用配方").click()
        expect(textbox("这条视频想打动谁")).to_have_value(sample["goal"])
        expect(textbox("制作时长（秒）")).to_have_value(str(sample["seconds"]))
        expect(root.locator(".vd-beat")).to_have_count(len(sample["beats"]))
        source = folder / "shots.mp4"
        root.locator(".replica-source input[type=file]").set_input_files(source)
        timeline = textbox("参考视频定位")
        expect(timeline).to_be_enabled(timeout=90000)
        expect(textbox("这条视频想打动谁")).to_have_value(sample["goal"])
        expect(root.locator(".vd-beat")).to_have_count(len(sample["beats"]))
        for i, beat in enumerate(sample["beats"], 1):
            expect(textbox(f"镜头 {i} 画面")).to_have_value(beat["visual"])
            expect(textbox(f"镜头 {i} 台词")).to_have_value(beat["line"])
        textbox("制作时长（秒）").fill("5")
        timeline.fill("1.25")
        button("设为起点").click()
        expect(textbox("片段起点（秒）")).to_have_value("1.25")
        button("保留").click()
        target = button("在画面上标记保留")
        page.wait_for_function("""() => {
          const video = document.querySelector(".vd-frame video")
          return video && video.readyState >= 2 && !video.seeking && Math.abs(video.currentTime-1.25)<.02
        }""")
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        assert box and abs(box["width"] / box["height"] - 0.75) < 0.01
        target.click(position={"x": box["width"] * 0.34, "y": box["height"] * 0.62})
        textbox("标记 1 描述").fill("保留画面中的彩色条纹")
        textbox("这条视频想打动谁").fill("寻找操作教程的初学者")
        textbox("希望观众看完后做什么").fill("留言说说最想学的步骤")
        root.locator(".vd-editor").evaluate("el => el.scrollIntoView({block: 'center'})")
        shot("02-marker")
        # Reuse one image in two roles. Any change of inputs invalidates earlier permission.
        auth = root.locator(".replica-summary").get_by_role("checkbox")
        auth.check()
        expect(auth).to_be_checked()
        with page.expect_file_chooser() as picker:
            button("上传服装图").click()
        picker.value.set_files(folder / "wardrobe.png")
        clothes = root.locator(".replica-role-images .replica-selected-asset img")
        expect(clothes).to_be_visible(timeout=30000)
        expect(auth).not_to_be_checked()
        auth.check()
        product_select = textbox("选择商品图")
        opt = product_select.locator("option").filter(has_text="wardrobe.png")
        expect(opt).to_have_count(1)
        asset = opt.get_attribute("value")
        assert asset
        product_select.select_option(value=asset)
        product = root.locator(".replica-role-products .replica-selected-asset img")
        expect(product).to_have_attribute("src", clothes.get_attribute("src"))
        expect(auth).not_to_be_checked()
        routes.get_by_role("button", name=re.compile("多图成片")).click()
        expect(root.locator(".replica-selected-asset")).to_have_count(0)
        expect(root.locator(".vd-editor")).to_have_count(0)
        routes.get_by_role("button", name=re.compile("深度复刻")).click()
        expect(root.locator(".replica-selected-asset")).to_have_count(2)
        expect(textbox("标记 1 描述")).to_have_value("保留画面中的彩色条纹")
        with page.expect_response(lambda r: r.url.endswith("/api/viral/analyze"), timeout=90000) as captured:
            button("本机拆镜头").click()
        response = captured.value
        assert response.ok, response.text()[:240]
        assert response.request.post_data_json["mode"] == "local"
        assert response.json()["beats"]
        expect(textbox("镜头 1 画面")).to_have_value(sample["beats"][0]["visual"])
        button("采用并替换当前分镜").click()
        expect(root.locator(".vd-beat")).to_have_count(len(response.json()["beats"]))
        expect(textbox("镜头 1 画面")).not_to_have_value("")
        textbox("镜头 1 台词").fill("这段画面在什么时候换了颜色？")
        shot("03-plan")
        with page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/scenario")
        ) as saved:
            button("保存草稿").click()
        assert saved.value.ok, saved.value.text()[:240]
        draft = saved.value.json()["job"]["replica"]["draft"]
        assert draft["roles"]["images"] == draft["roles"]["products"] == [asset]
        direction = draft["direction"]
        mark = direction["marks"][0]
        assert mark["role"] == "keep" and abs(mark["time"] - 1.25) < 0.05
        assert abs(mark["x"] - 0.34) < 0.02 and abs(mark["y"] - 0.62) < 0.02
        assert direction["authorized"] is False
        expect(root.locator(".replica-history button").first).to_be_visible(timeout=20000)
        page.wait_for_timeout(800)
        open_workspace()
        expect(textbox("标记 1 描述")).to_have_value("保留画面中的彩色条纹", timeout=30000)
        expect(textbox("镜头 1 台词")).to_have_value("这段画面在什么时候换了颜色？")
        with page.expect_download(timeout=15000) as download:
            button("导出配方").click()
        assert download.value.suggested_filename == "superip-viral_edit.json"
        path = folder / "brief.json"
        download.value.save_as(path)
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        assert set(doc) == {"format", "recipe", "seconds", "goal", "cta", "preserve", "instructions", "beats"}
        assert doc["recipe"] == "viral_edit" and doc["beats"] == direction["beats"]
        assert doc["goal"] == "寻找操作教程的初学者"
        page.set_viewport_size({"width": 1024, "height": 720})
        root.locator(".vd-editor").evaluate("el => el.scrollIntoView({block: 'center'})")
        shot("04-narrow")
        # Reimport must preview first; draft text and permission only change on explicit apply.
        auth.check()
        expect(auth).to_be_checked()
        textbox("镜头 1 台词").fill("导入预览暂不覆盖")
        kit_file = root.locator(".vr-kit input[type=file]")
        forged = folder / "unauthorized.json"
        forged.write_text(json.dumps({**doc, "authorized": True}), encoding="utf8")
        kit_file.set_input_files(forged)
        expect(root.locator(".vr-kit [role=alert]")).to_be_visible()
        expect(button("应用配方")).to_have_count(0)
        expect(auth).to_be_checked()
        kit_file.set_input_files(path)
        button("应用配方").wait_for()
        expect(textbox("镜头 1 台词")).to_have_value("导入预览暂不覆盖")
        expect(auth).to_be_checked()
        expect(textbox("标记 1 描述")).to_have_value("保留画面中的彩色条纹")
        button("应用配方").click()
        expect(textbox("镜头 1 台词")).to_have_value("这段画面在什么时候换了颜色？")
        expect(textbox("标记 1 描述")).to_have_count(0)
        expect(auth).not_to_be_checked()
        expect(textbox("参考视频定位")).to_be_enabled()
        expect(root.locator(".replica-selected-asset")).to_have_count(2)
        # A chosen, edited topic is shown for confirmation before it changes the existing draft.
        page.locator(".sidebar").get_by_text("智能获客", exact=True).click()
        desk = page.locator(".lead-desk")
        desk.get_by_role("button", name="导入评论", exact=True).click()
        desk.locator("textarea").fill("线索甲|上海|周末手冲咖啡怎么预约？")
        desk.get_by_role("button", name="导入并判定", exact=True).click()
        desk.get_by_text("已完成", exact=False).first.wait_for()
        desk.get_by_role("button", name="获客复盘", exact=True).click()
        desk.get_by_role("button", name="行业对标", exact=True).click()
        desk.get_by_role("button", name="生成选题", exact=True).first.click()
        topic = "手冲课开始前，需要提前准备什么？"
        desk.get_by_label("选题草稿").fill(topic)
        desk.get_by_role("button", name="用这个选题复刻视频", exact=True).click()
        expect(root.locator(".vr-topic p")).to_have_text(topic)
        expect(textbox("业务资料")).not_to_have_value(topic)
        button("加入业务资料").click()
        expect(textbox("业务资料")).to_have_value(topic)
        expect(root.locator(".vr-topic")).to_have_count(0)
        check_industry = True
        exercise_industry(page, root, folder, routes)
        assert not (errors or failed or blocked), (errors, failed, blocked)
        print("Offline local shot plan and draft round trip passed", flush=True)
        print("Write requests", sorted(set(calls)), flush=True)
    except Exception:
        print("UI diagnostics", errors, failed, blocked, flush=True)
        page.screenshot(path=folder / "failure.png")
        (folder / "failure.txt").write_text(page.locator("body").inner_text()[-4000:], encoding="utf-8")
        raise
    finally:
        context.close()


def verify(exercise_page=exercise, *, include_media=True):
    base = Path(os.environ["TEMP"]).resolve()
    if base.drive.upper() != "E:":
        raise RuntimeError("Set an isolated E: temporary directory before running")
    folder = base / "viral-ui" / str(time.time_ns())
    folder.mkdir(parents=True)
    print(folder, flush=True)
    os.environ["SIP_COMMUNITY_HOME"] = str(folder / "data")
    if include_media:
        fixture_video(folder / "shots.mp4")
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-i",
                str(folder / "shots.mp4"),
                "-frames:v",
                "1",
                str(folder / "wardrobe.png"),
            ],
            check=True,
            timeout=45,
        )
    blocked = []
    connect = socket.socket.connect

    def local_connect(sock, address):
        if (
            isinstance(address, tuple)
            and address[0] != "localhost"
            and not ipaddress.ip_address(address[0]).is_loopback
        ):
            blocked.append("non-local service")
            raise OSError("External connection blocked in offline smoke test")
        return connect(sock, address)

    with patch.object(socket.socket, "connect", local_connect), socket.socket() as server_sock:
        server_sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(server_sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [server_sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(180):
                if server.started or not thread.is_alive():
                    break
                time.sleep(0.5)
            assert server.started, "Local service not ready within 90s"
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
                try:
                    exercise_page(browser, url, folder, blocked)
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(25)


if __name__ == "__main__":
    verify()
