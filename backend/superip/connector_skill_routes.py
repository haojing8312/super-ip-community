"""Host-owned tool discovery instructions survive editable Skill text overlays."""
from pathlib import PurePosixPath

DOMAINS = {
    'superip-ai-editing':'editing', 'superip-digitalhuman':'production',
    'superip-video-cover':'production', 'superip-reference-video':'replica',
    'superip-learning':'learning', 'superip-ip-brain-research':'learning',
    'superip-workbench':'legacy', 'superip-one-click-video':'standard',
    **{name:'creation' for name in ('superip-benchmark-analysis','superip-benchmark-discovery',
       'superip-coach','superip-content-creation','superip-ip-positioning-interview',
       'superip-marketing-script','superip-topic-script','superip-video-copywriting','superip-viral-topics')},
}


def routed(relative, content):
    name = PurePosixPath(relative).parent.name
    domain = DOMAINS.get(name)
    if not domain:
        return content
    note = ''
    if '连接器工具按领域展示。' not in content:
        note = f'\n\n连接器工具按领域展示。若所需工具尚未可见，先调用 connector_tools_select(domain="{domain}")，收到列表更新后继续。内部任务没有该工具时沿用已提供工具。工具切换不扩大业务或付款授权。\n'
    start_rule = '用户说把文案、确认稿或参考链接做成视频时，直接调用 video_workflow_start，使用已保存的默认方案。'
    if name in {'superip-workbench','superip-digitalhuman','superip-one-click-video'} and start_rule not in content:
        note += '\n' + start_rule + '\n'
    if not note:
        return content
    end = content.find('\n---',4) + 4 if content.startswith('---') else 0
    return content[:end] + note + content[end:]
