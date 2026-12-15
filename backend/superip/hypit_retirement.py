"""Retire new Hypit work while preserving receipts and read-only history."""
RETIRED = True
CODE = "hypit_workflow_retired"
MESSAGE = "旧参考结构改编已退役，历史方案和成片保留；新制作请使用现有云端复刻或 AI 剪辑。"


def legacy(job):
    return job.get("workflow_mode") not in {"replacement", "scenario"} and not job.get("replica")


def read_only(job):
    return RETIRED and legacy(job)


def can_read_build(job):
    return bool((job.get("build_id") or job.get("build_submission_pending"))
                and job.get("hypit_outcome") != "failed")


def status():
    return {"status": "retired", "available": False, "can_prepare": False,
            "message": MESSAGE, "stage": "历史记录保留", "version": None,
            "required_version": "0.3.1", "error": None}
