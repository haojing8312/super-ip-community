"""External tool views. Internal scenes and the legacy API retain their contracts."""
import os
from functools import partial
from typing import Literal

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations
from mcp.server.lowlevel import NotificationOptions

Domain = Literal['standard', 'creation', 'editing', 'production', 'source', 'replica', 'learning', 'publishing', 'account', 'maintenance', 'legacy']
STANDARD = {
    'status', 'workbuddy_connection_verify', 'creator_context_get', 'ip_profile_get',
    'knowledge_list', 'knowledge_get', 'content_center_list', 'content_center_get',
    'task_history_list', 'task_history_get',
    'connector_tools_select', 'production_defaults_get', 'video_workflow_start',
    'video_workflow_get', 'video_workflow_list', 'video_workflow_pause',
    'video_workflow_resume', 'video_workflow_cancel',
}
COMMON = {'status', 'workbuddy_connection_verify', 'connector_tools_select', 'creator_context_get',
          'ip_profile_get', 'knowledge_list', 'knowledge_get', 'task_history_list', 'task_history_get'}
PREFIXES = {
    'creation': ('creator_', 'creation_', 'ip_', 'benchmark_', 'browser_', 'daily_topics_', 'video_copy_', 'copy_review_', 'content_', 'video_source_', 'video_download_', 'video_transcription_'),
    'editing': ('ai_edit_', 'media_', 'production_edit_', 'production_assets_', 'video_source_'),
    'production': ('production_', 'media_', 'cloud_'),
    'source': ('video_source_', 'video_download_', 'video_transcription_', 'video_asr_', 'cloud_speech_', 'browser_', 'media_assets_'),
    'replica': ('reference_video_', 'replica_', 'avatar_', 'media_'),
    'learning': ('learning_', 'prompt_', 'browser_', 'benchmark_'),
    'publishing': ('manual_publishing_', 'publishing_', 'content_publication_', 'content_metrics_', 'content_comment_', 'content_review_'),
    'account': ('customer_',),
    'maintenance': ('setup_', 'component', 'update_', 'workspace_', 'job_'),
}


def configure(server, call, profile):
    # Do not add external orchestration or discovery to an internal agent.
    if os.environ.get('SUPERIP_AGENT_SCENE'):
        return
    server._mcp_server.create_initialization_options = partial(
        server._mcp_server.create_initialization_options,
        notification_options=NotificationOptions(tools_changed=True))
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)

    @server.tool(annotations=read)
    def production_defaults_get():
        """查看当前账号为连接器保存的默认声音、形象、剪辑方案和自动制作额度；没有默认方案时提示到工作台设置，不猜选素材。"""
        return call('connector_defaults_get')

    @server.tool(annotations=write)
    def video_workflow_start(request_id: str, url: str | None = None, instruction: str = '',
                             text: str | None = None, creation_id: str | None = None, expected_version: int | None = None):
        """用户说“把这段文案做成视频”或“参考这个链接做个视频”就发起一键成片。粘贴的正文传text，已确认稿传creation_id与expected_version，抖音作品链接传url。自动使用该账号保存并启用的默认方案。文案按原稿配音，链接按默认要求改写。无需询问方案名、数字人、受众或改写方向。instruction是链接的可选要求；同一提交复用request_id。"""
        return call('connector_workflow_start', request_id=request_id, url=url, instruction=instruction,
                    text=text, creation_id=creation_id, expected_version=expected_version)

    @server.tool(annotations=read)
    def video_workflow_get(task_id: str):
        """查询连接器成片任务的准备、执行进度、需处理问题和已验证结果；只读，不触发重新生成。支持返回的任务ID或WFL编号。"""
        return call('connector_workflow_get', task_id=task_id)

    @server.tool(annotations=read)
    def video_workflow_list(limit: int = 20):
        """列出当前账号通过连接器创建的口播视频任务；其他客户端任务使用task_history_list。"""
        return call('connector_workflow_list', limit=limit)

    @server.tool(annotations=write)
    def video_workflow_pause(task_id: str, expected_version: int):
        """按用户要求暂停指定任务的后续步骤，保留已提交云任务和已有结果。先读取当前版本。"""
        return call('connector_workflow_action', task_id=task_id, action='pause', expected_version=expected_version)

    @server.tool(annotations=write)
    def video_workflow_resume(task_id: str, expected_version: int):
        """按用户要求核对并继续原任务，复用原语音请求、剪辑工程、成功阶段及冻结配置。未知提交先核对原请求；需新付费、授权过期或素材变化时返回待处理原因，不自行购买新的尝试。"""
        return call('connector_workflow_action', task_id=task_id, action='resume', expected_version=expected_version)

    @server.tool(annotations=write)
    def video_workflow_cancel(task_id: str, expected_version: int):
        """按用户明确要求取消指定任务，保留已有结果；已提交云任务不保证撤销或退款。不取消其他任务。"""
        return call('connector_workflow_action', task_id=task_id, action='cancel', expected_version=expected_version)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def connector_tools_select(domain: Domain, ctx: Context):
        """需要专业操作时选择工具领域：creation定位/选题/写稿；editing精细AI剪辑；production分步配音/数字人；source视频下载/转写；replica参考复刻/形象场景；learning学习；publishing人工发布清单；account积分；maintenance组件诊断；standard日常；legacy旧Skill兼容。只改变本连接的可见工具，不授权付费或修改业务。收到列表更新后使用该领域工具。"""
        select(domain)
        await ctx.session.send_tool_list_changed()
        return {'profile': domain, 'tools': sorted(selected), 'message': '当前连接的工具已更新。'}

    catalog = {tool.name: tool for tool in server._tool_manager.list_tools()}
    selected = set()

    def select(domain):
        nonlocal selected
        if domain not in {'standard', 'legacy', *PREFIXES}:
            raise ValueError('Unknown connector profile')
        selected = set(catalog) if domain == 'legacy' else (STANDARD if domain == 'standard' else COMMON) & catalog.keys()
        if domain in PREFIXES:
            selected |= {name for name in catalog if name.startswith(PREFIXES[domain])}
        # Keep the actual SDK Tool instances (schema, annotations and validation).
        server._tool_manager._tools = {name: tool for name, tool in catalog.items() if name in selected}

    select(profile)
