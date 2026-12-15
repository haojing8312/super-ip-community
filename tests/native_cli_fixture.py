"""Simulate just the model turn, using genuine workbench HTTP tool capabilities."""

import json, sys, os, urllib.request
from pathlib import Path

channel = sys.argv[1]
editing = sys.argv[2] == "edit"
cmd = sys.argv[3:]
if channel == "codex":
    assert cmd[0] == "exec" and "--ignore-user-config" in cmd and "-p" not in cmd
    assert "hy3" not in cmd
    prompt = sys.stdin.read()
    assert prompt
    tools = os.environ
    print(
        json.dumps({"type": "thread.started", "thread_id": "074ae3f2-dfd9-4095-ad74-21f46969647c"}),
        flush=True,
    )
else:
    assert "-p" in cmd and "exec" not in cmd
    if editing:
        servers = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text(encoding="utf8"))[
            "mcpServers"
        ]
        tools = next(iter(servers.values()))["env"]
        prompt = sys.stdin.read()
    else:
        prompt = sys.stdin.readline()
    assert prompt
    print(json.dumps({"type": "system", "subtype": "init", "mcp_servers": []}), flush=True)
if editing:

    def call(**payload):
        request = urllib.request.Request(
            "http://127.0.0.1:" + tools["SUPERIP_HARNESS_PORT"] + "/tools",
            data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + tools["SUPERIP_HARNESS_TOKEN"]},
        )
        return json.loads(
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=120).read()
        )

    Path("instance/parameters.json").write_text(
        json.dumps({"title": "自媒体创作", "captions": [{"start": 0, "end": 0.65, "text": "第一段"}]})
    )
    rendered = call(action="motion", command="motion run community render")
    if not rendered["ok"]:
        Path("issue.json").write_text(json.dumps(rendered, ensure_ascii=False), encoding="utf8")
    assert rendered["ok"]
    assert call(action="finish", status="completed", output="output/final.mp4", narration_included=False)[
        "ok"
    ]
if channel == "codex":
    print(
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "完整正文"}}),
        flush=True,
    )
    print(json.dumps({"type": "turn.completed"}), flush=True)
else:
    print(json.dumps({"type": "result", "subtype": "success", "result": "完整正文"}), flush=True)
