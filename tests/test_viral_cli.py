"""Offline contract tests for the read-only FDE adapter."""
import asyncio
import json

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError as MCPToolError

from superip import cli, mcp_server

REQUEST = {"reference_asset_id": "本机素材", "start_seconds": 1.5, "duration_seconds": 5, "expected_version": 2}
RESULT = {"mode": "local", "summary": "采样完成", "notes": [],
          "beats": [{"start": 0, "end": 5, "visual": "中等亮度", "line": ""}]}


@pytest.fixture
def observed(monkeypatch):
    calls = []
    monkeypatch.delenv("SUPERIP_AGENT_SCENE", raising=False)
    monkeypatch.setenv("SUPERIP_AGENT_TOKEN", "offline-identity")

    def respond(request):
        assert request.url.host == "127.0.0.1"
        assert request.headers["x-superip-agent"] == "offline-identity"
        assert "x-superip-media-intent" not in request.headers
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/health":
            return httpx.Response(200, json={"service": "super-ip-community", "status": "ok"})
        if request.method == "GET" and request.url.path == "/api/remix/scenarios/capabilities":
            return httpx.Response(200, json={"recipes": []})
        assert (request.method, request.url.path) == ("POST", "/api/viral/analyze")
        data = json.loads(request.content)
        assert data["mode"] == "local" and data["expected_version"] == 2
        if data["reference_asset_id"] == "other":
            return httpx.Response(403, json={"error": {"code": "agent_scope_denied", "message": "拒绝"}})
        assert all(data[k] == v for k, v in REQUEST.items())
        return httpx.Response(200, json=RESULT)

    client = cli.WorkbenchClient(port=34720, transport=httpx.MockTransport(respond))
    monkeypatch.setattr(cli, "WorkbenchClient", lambda: client)
    monkeypatch.setattr(mcp_server, "WorkbenchClient", lambda: client)
    return calls


def invoke(tmp_path, capsys, payload):
    path = tmp_path / "拆镜 请求.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")
    code = cli.main(["reference", "scenario-analyze", "--file", str(path)])
    return code, json.loads(capsys.readouterr().out)


def test_cli_local_and_existing_capabilities(tmp_path, capsys, observed):
    assert invoke(tmp_path, capsys, REQUEST) == (0, RESULT)
    assert observed == [("GET", "/api/health"), ("POST", "/api/viral/analyze")]
    assert cli.main(["reference", "scenarios"]) == 0
    assert json.loads(capsys.readouterr().out) == {"recipes": []}


@pytest.mark.parametrize("payload", [
    {**REQUEST, "mode": "ai"}, {**REQUEST, "mode": None}, {**REQUEST, "duration_seconds": 61},
    {**REQUEST, "expected_version": False}, {**REQUEST, "path": "outside.mp4"}, [], None,
])
def test_cli_refuses_invalid_and_network_analysis(tmp_path, capsys, observed, payload):
    code, result = invoke(tmp_path, capsys, payload)
    assert code == 2 and result["error"]["code"] == "invalid_request"
    assert observed == []


def test_cli_forwards_scope_errors_and_cannot_escape_scene(tmp_path, capsys, observed, monkeypatch):
    code, result = invoke(tmp_path, capsys, {**REQUEST, "reference_asset_id": "other"})
    assert code == 4 and result["error"]["code"] == "agent_scope_denied"
    observed.clear()
    monkeypatch.setenv("SUPERIP_AGENT_SCENE", "production_metadata")
    code, result = invoke(tmp_path, capsys, REQUEST)
    assert code == 4 and result["error"]["code"] == "agent_scope_denied"
    assert observed == []


def test_replica_profile_exposes_only_local_analysis(observed, monkeypatch):
    async def check():
        server = mcp_server.create_server("replica")
        catalog = {t.name: t for t in await server.list_tools()}
        tool = catalog["replica_analyze_local"]
        assert tool.annotations.readOnlyHint and not tool.annotations.openWorldHint
        assert "viral" in catalog["replica_job_create"].inputSchema["properties"]["scenario"]["enum"]
        assert tool.inputSchema["properties"]["mode"]["const"] == "local"
        result = await server.call_tool("replica_analyze_local", REQUEST)
        assert not result.isError and result.structuredContent == RESULT
        assert observed == [("GET", "/api/health"), ("POST", "/api/viral/analyze")]
        observed.clear()
        with pytest.raises(MCPToolError):
            await server.call_tool("replica_analyze_local", {**REQUEST, "mode": "ai"})
        assert observed == []
        assert "replica_analyze_local" not in {t.name for t in await mcp_server.create_server("standard").list_tools()}
        monkeypatch.setenv("SUPERIP_AGENT_SCENE", "video_copy")
        assert "replica_analyze_local" not in {t.name for t in await mcp_server.create_server("replica").list_tools()}

    asyncio.run(check())
