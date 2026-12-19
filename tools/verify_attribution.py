"""Exercise real local lead and attribution endpoints with isolated manual samples."""

from playwright.sync_api import expect
import verify_viral as runner


def exercise(browser, url, folder, blocked):
    context = browser.new_context(
        viewport={"width": 1440, "height": 940}, service_workers="block"
    )
    writes = []

    def route_handler(route):
        r = route.request
        path = r.url.removeprefix(url)
        if not r.url.startswith(url + "/") or (
            r.method != "GET"
            and path not in ("/api/acquisition", "/api/acquisition/attribution/cost")
        ):
            blocked.append(path.split("?")[0])
            return route.abort()
        if r.method != "GET":
            info = r.post_data_json
            if info.get("op") not in ("start", "review", "outcome", None) or (
                info.get("op") == "start"
                and info.get("config", {}).get("mode") != "manual"
            ):
                blocked.append(r.method)
                return route.abort()
            writes.append(info.get("op", "cost"))
        route.continue_()

    context.route("**/*", route_handler)
    page = context.new_page()
    page.set_default_timeout(35000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)

    def button(t):
        return page.get_by_role("button", name=t, exact=True).filter(visible=True).first

    def shot(k):
        page.screenshot(path=folder / (k + ".png"))
        assert page.evaluate(
            "document.querySelector('.la-view').scrollWidth<=document.querySelector('.la-view').clientWidth+2"
        )

    def enter():
        page.goto(url, wait_until="domcontentloaded")
        button("返回工作台").click()
        page.locator(".sidebar").get_by_text("智能获客", exact=True).click()

    desk = page.locator(".lead-desk")
    work = "https://www.douyin.com/video/7390000000000000000"
    try:
        enter()
        button("导入评论").click()
        desk.get_by_label("作品归属").select_option("本人作品")
        desk.get_by_label("关联作品（可选）").fill(work)
        desk.locator("textarea").fill(
            "访客甲|上海|周末可以到店试课吗，怎么预约？\n访客乙|北京|手冲体验课多少钱\n访客丙|苏州|好看"
        )
        button("导入并判定").click()
        desk.get_by_text("已完成", exact=False).first.wait_for()
        button("获客复盘").click()
        page.locator(".la-work").wait_for()
        page.locator(".la-work summary").click()
        page.locator(".la-evidence button").filter(has_text="访客甲").click()
        ack = desk.get_by_label("获客确认", exact=True)
        ack.select_option("已预约")
        expect(ack).to_have_value("已预约")
        stage = desk.get_by_label("更新跟进进度")
        stage.select_option("成交")
        expect(stage).to_have_value("成交")
        button("获客复盘").click()
        expect(page.locator(".la-summary strong")).to_have_text(
            ["2", "1", "1", "1", "1"]
        )
        button("登记成本").click()
        page.locator(".la-cost input").fill("39.90")
        button("保存成本").click()
        expect(page.locator(".la-spend b")).to_have_text(["¥39.90"] * 3)
        page.locator(".la-work summary").click()
        page.locator(".la-top").evaluate("el=>el.scrollIntoView({block:'start'})")
        shot("report")
        enter()
        button("获客复盘").click()
        expect(page.locator(".la-spend b")).to_have_text(["¥39.90"] * 3)
        desk.get_by_label("复盘范围").select_option("7")
        expect(page.locator(".la-spend b")).to_have_count(1)
        page.set_viewport_size({"width": 1000, "height": 720})
        page.locator(".la-top").evaluate("el=>el.scrollIntoView({block:'start'})")
        shot("narrow")
        button("准备采集").click()
        expect(desk.get_by_label("抖音作品链接")).to_have_value(work)
        assert writes == ["start", "outcome", "review", "cost"], writes
        assert not errors and not blocked, (errors, blocked)
        print("UI pass", writes)
    except Exception:
        page.screenshot(path=folder / "failed.png")
        print("errors", errors, blocked, writes)
        raise
    finally:
        context.close()


if __name__ == "__main__":
    runner.verify(exercise, include_media=False)
