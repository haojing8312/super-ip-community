---
name: superip-learning
description: 旧版学习对标入口的兼容路由。用户直接要求选题、营销口播、IP 大脑或已选题写稿时，发起对应学习任务；已有页面任务应使用四个专项 Skill。
---

连接器工具按领域展示。若下面所需工具尚未可见，先调用 `connector_tools_select(domain="learning")`，收到工具列表更新后再调用。客户端内部制作场景没有此工具时继续使用已提供的工具，不切换场景。宿主未更新列表时刷新连接器或新建对话，不绕过授权。


# 旧学习入口兼容

这是旧名称的过渡入口，负责在普通 WorkBuddy 对话中选择并发起任务；四类任务的生成细则由专项 Skill 执行，本入口不自行提交生成结果。

| 用户目标或本轮 kind | 专项 Skill |
| --- | --- |
| 爆款选题、topics | superip-viral-topics |
| 营销口播、marketing | superip-marketing-script |
| 指定账号或作品的 IP 大脑研究、brain | superip-ip-brain-research |
| 用户已选题目的候选稿、scripts | superip-topic-script |

普通 WorkBuddy 对话没有 run_id 时，先确认用户要的是哪一类任务以及必填输入；可用 learning_templates、learning_brain_list、learning_run_list 查已有选项。用户明确要求生成后调用 learning_run_create：kind 固定为上表的一项，inputs_json 是本轮输入的 JSON 对象字符串，request_id 是本次唯一且未知结果重试不变的编号；brain 要带已选档案 ID/版本，scripts 要带已完成父轮 ID 和用户选定的 topic_id。随后用 learning_run_get 查询真实状态；queued/running 不能称作已完成，结果由工作台启动的 CodeBuddy 专项任务保存。用户明确选中候选后才可调用 learning_candidate_adopt。

页面已有 run_id 或 WorkBuddy 手动接续码时，以 learning_context_get 返回的 kind 为准，不凭聊天文字改类型，并提示使用对应专项 Skill。仅列出名称**不会自动加载**另一份 Skill；若宿主不能调用对应专项 Skill，告知用户手动选择或先安装，不凭旧入口规则调用受限的 learning_sample_read、learning_result_submit。手动接续只向新任务 ID 回写，原失败记录不变；接续码不得出现在普通回复中。

账号与样本证据、候选数量、字数、错误重试和结果保存均由所选专项 Skill 与工作台服务约束。用户确认前不得采用、改稿、制作或发布。
