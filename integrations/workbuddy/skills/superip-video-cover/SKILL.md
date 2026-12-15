---
name: superip-video-cover
description: 为超级 IP 工作台视频生成或修改封面，把当前标题、描述、确认稿和真实视频首帧关联起来，保留人物身份并按横竖比例设计清晰的大字封面。
---

连接器工具按领域展示。若下面所需工具尚未可见，先调用 `connector_tools_select(domain="production")`，收到工具列表更新后再调用。客户端内部制作场景没有此工具时继续使用已提供的工具，不切换场景。宿主未更新列表时刷新连接器或新建对话，不绕过授权。


# 视频标题封面

新生成的中文标题、简介、话题和封面文字默认使用简体，即使参考资料是繁体或简繁混排；英文、数字、链接与技术标识保持原样。封面文字在生图前使用简体，历史稿件、图片和视频不自动转换或重做。

读取 [封面设计规则](references/cover-design.md)，再处理用户指定视频。已有制作项目用 `production_workspace_get(project_id)` 读取稿件、当前成片、封面、发布文案及能力；不猜素材路径或人物身份。

发布标题、描述和封面文字有修改时，先用 `production_metadata_update` 携带最新 `workspace.version` 保存。保留已有文案，除非用户明确要求重写；另一窗口更新时重新核对，不能直接覆盖。

调用 `production_job_create(payload_json)`，传唯一 `request_id`、`project_id`、`kind="cover"`、当前已选 edit 的 `source_job_id`，options 使用 `engine="codebuddy"`、width、height、instruction。已有标题时 `generate_metadata=false`；缺少标题且用户要求一起生成时才设为 true。后台会提取真实视频首帧并把设计规则传给 ImageGen，不需要自行画图。

横版常用 1920×1080，竖版常用 1080×1440 或 1080×1920，优先沿用用户选择。修改已有封面时传 `reference_cover_job_id`，该封面必须来自同项目、同稿件、同一成片。修改一次只调用一次生图，不自动循环收费重试。

用 `production_job_get` 核实真实完成状态、输出图片和提示词，成功后展示实际图片。历史结果保留；失败如实说明，不能给一段提示词或伪造路径冒充图片。生图使用用户 WorkBuddy 账号额度；该流程只准备封面，不发布视频。

检查大字是否准确可读、是否符合原视频主题、人物是否保留、横竖构图是否合适。称为“爆款封面”表示设计目标，不代表已有点击率或传播效果验证。
