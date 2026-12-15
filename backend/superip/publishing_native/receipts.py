"""Read visible work details through the platform's normal browser page."""
import json
import re
import time
from urllib.parse import urlsplit


def visible_douyin_work(payload, work_id, account_uid):
    if not isinstance(payload, dict) or type(payload.get("status_code")) is not int or payload["status_code"] != 0:
        return None
    data = payload.get("aweme_detail")
    if not isinstance(data, dict) or str(data.get("aweme_id")) != str(work_id):
        return None
    author, status = data.get("author"), data.get("status")
    if not isinstance(author, dict) or str(author.get("uid")) != str(account_uid) or not isinstance(status, dict):
        return None
    if status.get("is_delete") is not False or status.get("is_prohibited") is not False or status.get("is_private") is True:
        return None
    return data


def read_douyin_work(page, work_id, account_uid, guard, *, timeout=15):
    if not re.fullmatch(r"[1-9][0-9]{0,39}", str(work_id)):
        return None
    responses = []
    def observe(response):
        address = urlsplit(response.url)
        if address.scheme == "https" and address.hostname == "www.douyin.com" and address.path.rstrip('/') == '/aweme/v1/web/aweme/detail':
            responses.append(response)
    page.on("response", observe)
    try:
        guard()
        page.goto("https://www.douyin.com/video/" + str(work_id), wait_until="domcontentloaded", timeout=45000)
        deadline = time.monotonic() + timeout
        while True:
            guard()
            while responses:
                response = responses.pop(0)
                try:
                    if response.status != 200:
                        continue
                    text = response.text()
                    if len(text) > 2 * 1024 * 1024:
                        continue
                    data = visible_douyin_work(json.loads(text), work_id, account_uid)
                    if data is not None:
                        return data
                except (ValueError, TypeError):
                    continue
            if time.monotonic() >= deadline:
                return None
            page.wait_for_timeout(250)
    finally:
        page.remove_listener("response", observe)
