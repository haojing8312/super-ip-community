"""Keep optional editing reports readable when the output folder cannot be written."""
from fastapi.responses import PlainTextResponse


def save_reports(directory, reports):
    fallback = {}
    for name, text in reports.items():
        try:
            folder = directory / "out"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8")
        except OSError:
            fallback[name] = text
    if not fallback:
        return {}
    return {"report_text": fallback, "review_notes": [
        {"code": "report_saved_with_result", "message": "视频已完成。制作说明已随结果保存，可直接查看。"}]}


def saved_report(output, name):
    reports = output.get("report_text")
    if name in {"QA.md", "SHOTBOOK.md"} and isinstance(reports, dict):
        text = reports.get(name)
        if isinstance(text, str):
            return PlainTextResponse(text, headers={"Cache-Control": "private, no-store"})
