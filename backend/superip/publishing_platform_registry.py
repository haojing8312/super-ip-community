"""Host-owned capabilities; authorization never implies a publishing executor."""

AUTHORIZATION_PLATFORMS = ("douyin", "xhs", "wxSph", "bilibili", "kuaishou")
NATIVE_PLATFORMS = ("douyin", "xhs", "wxSph", "bilibili", "kuaishou")


def capabilities(platform):
    return {"authorization_supported": platform in AUTHORIZATION_PLATFORMS,
            "video_publish_supported": platform in NATIVE_PLATFORMS,
            "platform_draft_supported": False,
            "result_query_supported": platform in NATIVE_PLATFORMS,
            **({"execution_contract": "creator-five-v1"} if platform in {"bilibili", "kuaishou"} else {})}
