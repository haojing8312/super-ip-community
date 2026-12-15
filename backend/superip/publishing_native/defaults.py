"""Built-in protocol defaults; a signed connector can supply its own version."""

BUILTIN = {"revision": 1, "platforms": {
    "douyin": {"request_module": 68159, "request_export": "A", "submit_path": "/web/api/media/aweme/create_v2/", "chunk_bytes": 4194304},
    "xhs": {"request_module": 21069, "request_export": "LV", "permit_module": 78731,
            "submit_path": "/web_api/sns/v2/note", "chunk_bytes": 4194304},
    "wxSph": {"request_module": 71948, "request_export": "pF", "submit_path": "/micro/content/cgi-bin/mmfinderassistant-bin/post/post_create", "chunk_bytes": 4194304}}}


RECEIPT_SPECS = {
    "douyin": {"receipt_host": "creator.douyin.com", "submit_paths": ["/web/api/media/aweme/create_v2/", "/web/api/media/aweme/create/"]},
    "xhs": {"receipt_host": "edith.xiaohongshu.com", "submit_paths": ["/web_api/sns/v2/note", "/web_api/sns/v1/note", "/api/galaxy/creator/note/publish"]},
    "wxSph": {"receipt_host": "channels.weixin.qq.com", "submit_paths": ["/cgi-bin/mmfinderassistant-bin/post/post_create", "/micro/content/cgi-bin/mmfinderassistant-bin/post/post_create"]},
    "bilibili": {"receipt_host": "member.bilibili.com", "submit_paths": ["/x/vu/web/add/v3", "/x/vu/web/add", "/x/vu/client/add"]},
    "kuaishou": {"receipt_host": "cp.kuaishou.com", "submit_paths": ["/rest/cp/works/v2/video/pc/submit"]},
}
