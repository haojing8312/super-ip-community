"""Reference-video analysis records and independent local Hypit execution adapter."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from .local_files import file_route

from fastapi.responses import FileResponse
from pydantic import Field, field_validator, model_validator

from .ip_profile import StrictInput, encoded
from .replica_contract import Scenario
from .media import load_config, now
from .media_runner import MediaFailure, child_options, probe_media
from .hypit_runtime import HypitEnvironment, plan_compatibility, validate_runtime, write_project, runtime_environment
from .runtime_paths import shared_node


class RemixConfig(StrictInput):
    node_executable: str = "node"
    hypit_entry: str = ""
    chrome_path: str = ""


class RemixInput(StrictInput):
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    reference_asset_id: str | None = Field(default=None, min_length=1)
    brief: str = Field(min_length=1, max_length=12000)
    transcript: str = ""
    presenter_job_id: str | None = None
    mode: Literal["adaptation", "replacement"] = "adaptation"
    scenario: Scenario | None = None
    recipe: str | None = Field(default=None, max_length=60)

    @model_validator(mode="after")
    def reference_required(self):
        if self.scenario:
            from .replica import initial
            from .replica_contract import RECIPES
            state = initial(self.scenario, self.recipe)
            if self.scenario == "viral" and self.recipe == "viral_max" and self.reference_asset_id:
                raise ValueError("多图成片仅接收图片，请移除参考视频")
            if self.scenario in {"walking", "omni_reference"} and self.reference_asset_id:
                raise ValueError("当前方式不使用对标原片；参考视频请在补充素材中选择")
            if RECIPES[state["draft"]["recipe"]]["reference"] and not self.reference_asset_id:
                raise ValueError("请添加参考视频")
        elif not self.reference_asset_id or self.recipe is not None:
            raise ValueError("请选择参考视频")
        return self

    @field_validator("reference_asset_id", "brief", "presenter_job_id", "request_id")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("cannot be blank")
        return value.strip() if value is not None else None


class Segment(StrictInput):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    role: str = Field(min_length=1)
    adaptation: str = Field(min_length=1)

    @field_validator("role", "adaptation")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("segment end must follow start")
        return self


class RemixPlan(StrictInput):
    expected_version: int = Field(ge=1)
    analysis: str = Field(min_length=1, max_length=24000)
    own_script: str = Field(min_length=1, max_length=12000)
    segments: list[Segment] = Field(min_length=1, max_length=60)
    svml: str = Field(min_length=1, max_length=150000)
    svs_files: dict[str, str] = Field(default_factory=dict)

    @field_validator("analysis", "own_script", "svml")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("cannot be blank")
        return value.strip()


class RemixVersion(StrictInput):
    expected_version: int = Field(ge=1)


class PresenterInput(RemixVersion):
    presenter_job_id: str = Field(min_length=1, pattern=r"\S")


def archive_execution(value):
    if not value.get("execution_id"):
        return
    history=list(value.get("execution_history",[]))
    record={key:value.get(key) for key in ("execution_id","build_id","status","started_at","finished_at","elapsed_seconds","input_version","runtime_version")}
    record.update(reference_asset_id=value.get("reference",{}).get("id"),presenter_job_id=value.get("presenter_job_id"))
    if not any(item.get("execution_id")==record["execution_id"] for item in history):history.append(record)
    value["execution_history"]=history[-100:]


def execution_pending(value):
    return bool(value.get("build_submission_pending") or (value.get("build_id")
        and value.get("hypit_outcome") not in {"failed","complete"}))


def presenter_references(svml):
    """Resolve Video tags through media imports, excluding comments and CDATA."""
    markup=re.sub(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>","",svml,flags=re.DOTALL)
    tags=[]
    for match in re.finditer(r'''<([A-Za-z_][\w:.-]*)\b((?:[^<>"']|"[^"]*"|'[^']*')*)>''',markup):
        attrs={m.group(1):m.group(3) for m in re.finditer(r'''([\w:.-]+)\s*=\s*(['"])(.*?)\2''',match.group(2),re.DOTALL)}
        tags.append((match.group(1),attrs))
    aliases={attrs.get("as") for tag,attrs in tags if tag=="import" and attrs.get("from")=="@hypit/media@1"}
    refs=[tag for tag,attrs in tags if attrs.get("src") in {"presenter.mp4","./presenter.mp4"}]
    return any(tag==f"{alias}:Video" for alias in aliases for tag in refs), bool(refs)


def json_command(args, cwd, env, timeout=180):
    try:
        result = subprocess.run([str(a) for a in args], cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            **child_options())
        output = result.stdout.decode("utf-8", errors="replace")
        parsed=json.loads(output)
        if result.returncode:
            details=getattr(result,"stderr",b"").decode("utf-8",errors="replace")
            with (Path(cwd)/"hypit-command.log").open("a",encoding="utf-8") as log:
                log.write(str(args[2] if len(args)>2 else "command")+"\n"+output+"\n"+details+"\n")
            if (len(args)>2 and str(args[2])=="status" and isinstance(parsed,dict)
                    and parsed.get("format")=="hypit.cli-status@1"
                    and isinstance(parsed.get("build"),dict)
                    and isinstance(parsed["build"].get("work"),dict)
                    and parsed["build"]["work"].get("state")=="done"
                    and parsed["build"]["work"].get("outcome")=="failed"):
                return parsed
            if len(args)>2 and str(args[2])=="check":
                raise MediaFailure("hypit_plan_invalid","画面方案格式有误，请让 WorkBuddy 检查并更新方案，原口播稿会保留。")
            if (len(args)>2 and str(args[2])=="build" and isinstance(parsed,dict)
                    and parsed.get("format")=="hypit.cli-error@1"
                    and parsed.get("error",{}).get("message","").startswith("Runtime Worker could not start; no Build was queued:")):
                raise MediaFailure("hypit_worker_unavailable","视频制作未能启动，请重新检查合成环境后重试。")
            raise MediaFailure("hypit_command_failed", "视频制作没有完成，请检查画面方案和合成环境后重试。")
        return parsed
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise MediaFailure("hypit_unavailable", "视频合成工具没有响应，请重新检查环境后重试。") from exc


class RemixManager:
    def __init__(self, store, data_dir):
        self.store = store
        self.root = (Path(data_dir) / "reference-video").resolve()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.import_lock = threading.Lock()
        self.job_locks_guard = threading.Lock()
        self.job_locks = {}
        self.active = set()
        with store.transaction() as db:
            db.executescript("CREATE TABLE IF NOT EXISTS remix_config(user_id TEXT PRIMARY KEY,value TEXT NOT NULL); CREATE TABLE IF NOT EXISTS remix_jobs(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,value TEXT NOT NULL);")
            db.execute("CREATE TABLE IF NOT EXISTS remix_requests(user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,job_id TEXT NOT NULL,PRIMARY KEY(user_id,request_id))")
            db.execute("CREATE TABLE IF NOT EXISTS remix_plan_versions(user_id TEXT NOT NULL,job_id TEXT NOT NULL,version INTEGER NOT NULL,value TEXT NOT NULL,PRIMARY KEY(user_id,job_id,version))")
            for row in db.execute("SELECT id,value FROM remix_jobs"):
                value = json.loads(row["value"])
                if value["status"] == "running":
                    value.update(status="interrupted",stage="工作台已重启，可继续查询原 Hypit 构建",version=value["version"]+1)
                    db.execute("UPDATE remix_jobs SET value=? WHERE id=?", (encoded(value), row["id"]))
        self.environment = HypitEnvironment(self)

    def job_lock(self,user,jid):
        with self.job_locks_guard:
            return self.job_locks.setdefault((user,jid),threading.RLock())

    def config(self, user):
        row = self.store.one("SELECT value FROM remix_config WHERE user_id=?", (user,))
        value={**RemixConfig().model_dump(), **(json.loads(row["value"]) if row else {})}
        if value["node_executable"] in {"", "node"}:value["node_executable"]=str(shared_node())
        return value

    def get(self, user, jid):
        row = self.store.one("SELECT value FROM remix_jobs WHERE id=? AND user_id=?", (jid, user))
        return json.loads(row["value"]) if row else None

    def update(self, user, jid, **changes):
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM remix_jobs WHERE id=? AND user_id=?", (jid,user)).fetchone()
            if not row: return
            value=json.loads(row["value"])
            if self.stop.is_set() and changes.get("status") != "interrupted":
                return value
            error_code=(changes.get("error") or {}).get("code")
            if (changes.get("status") in {"succeeded","failed"} and value.get("execution_id")
                    and not value.get("finished_at") and error_code!="hypit_timeout"
                    and not value.get("build_submission_pending")):
                ended=now()
                changes["finished_at"]=ended
                if value.get("started_at"):
                    changes["elapsed_seconds"]=max(0,round((datetime.fromisoformat(ended)-datetime.fromisoformat(value["started_at"])).total_seconds(),3))
            value.update(changes,version=value["version"]+1,updated_at=now())
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?", (encoded(value),jid,user))
            return value

    def submit(self,user,jid):
        from . import hypit_retirement as retirement
        job = self.get(user, jid)
        if retirement.read_only(job or {}) and not retirement.can_read_build(job or {}):
            raise MediaFailure(retirement.CODE, retirement.MESSAGE)
        with self.lock:
            if jid in self.active: return
            self.active.add(jid)
        threading.Thread(target=self.run,args=(user,jid),daemon=True,name="superip-hypit").start()

    def run(self,user,jid):
        job=self.get(user,jid); directory=self.root/jid
        config=job["runtime_config"]; media=job["media_config"]
        env=runtime_environment(job.get("runtime_state_home",str(self.root/"hypit-state")),config["node_executable"],media["ffmpeg"])
        base=[config["node_executable"],config["hypit_entry"]]
        runtime=directory/"hypit.runtime.json"
        try:
            if not Path(config["hypit_entry"]).is_file():
                raise MediaFailure("hypit_unavailable","上次制作使用的合成工具已不可用，请恢复原工具后再继续查看进度。")
            if not job.get("build_id"):
                receipt=directory/"hypit-build-receipt.json"
                if job.get("build_submission_pending"):
                    if not receipt.is_file():
                        raise MediaFailure("build_receipt_uncertain","上次构建提交结果不明确，已停止自动重提。请核对 Hypit 原构建后再继续，避免重复渲染")
                    built=json.loads(receipt.read_text(encoding="utf-8"))
                    bid=built["build"]["id"]
                    if not isinstance(bid,str) or not bid.strip():
                        raise MediaFailure("build_receipt_uncertain","上次制作是否已提交还无法确认，请先查询原任务")
                    self.update(user,jid,build_id=bid,build_submission_pending=False,stage="正在恢复上次视频制作",progress=25)
                else:
                    from . import hypit_retirement as retirement
                    if retirement.RETIRED:
                        raise MediaFailure(retirement.CODE, retirement.MESSAGE)
                    self.update(user,jid,stage="正在检查画面方案",progress=10)
                    json_command([*base,"check","final.svrun","--json"],directory,env)
                    json_command([*base,"plan","final.svrun","--runtime",runtime,"--json"],directory,env)
                    json_command([*base,"programs","prepare","--runtime",runtime,"--endpoint","hyperframes.local","--json"],directory,env,timeout=600)
                    if self.stop.is_set():
                        raise MediaFailure("interrupted","工作台已退出，停止提交新构建")
                    receipt.unlink(missing_ok=True)
                    self.update(user,jid,build_submission_pending=True)
                    built=json_command([*base,"build","final.svrun","--runtime",runtime,"--json"],directory,env)
                    bid=built["build"]["id"]
                    if not isinstance(bid,str) or not bid.strip():
                        raise MediaFailure("build_receipt_uncertain","Hypit 返回的构建编号无效，不能自动重提")
                    pending=receipt.with_suffix(".tmp")
                    pending.write_text(encoded(built),encoding="utf-8")
                    pending.replace(receipt)
                    self.update(user,jid,build_id=bid,build_submission_pending=False,stage="正在合成视频画面",progress=25)
            else:bid=job["build_id"]
            start=time.monotonic()
            while not self.stop.is_set():
                status=json_command([*base,"status",bid,"--runtime",runtime,"--json"],directory,env)
                (directory/"hypit-status.json").write_text(encoded(status),encoding="utf-8")
                work=status.get("build",{}).get("work",{})
                if work.get("state")=="done":
                    if work.get("outcome")!="complete":
                        if work.get("outcome")=="failed":
                            self.update(user,jid,hypit_outcome="failed",hypit_failure="视频合成失败，请检查画面方案或合成设置后重试。")
                        raise MediaFailure("hypit_render_failed","视频合成失败，请检查画面方案或合成设置后重试。")
                    self.update(user,jid,hypit_outcome="complete",hypit_failure=None)
                    break
                if time.monotonic()-start>1800:
                    raise MediaFailure("hypit_timeout","视频制作等待时间较长，上次进度已保留；重试会继续查询原任务。")
                self.stop.wait(2)
            if self.stop.is_set():
                self.update(user,jid,status="interrupted",stage="已中断等待，原构建编号保留")
                return
            final=directory/"final.mp4"
            candidate=directory/f"export-{uuid.uuid4().hex}.mp4"
            self.update(user,jid,stage="正在保存并检查视频",progress=90)
            json_command([*base,"get",bid,"--output","final.video","--to",candidate,"--json"],directory,env)
            info=probe_media(candidate,media["ffprobe"])
            if not info["has_audio"] or not info["has_video"] or info["duration"]<=0:
                raise MediaFailure("invalid_output","改编视频不完整或无法播放，请重新生成")
            checked=subprocess.run([media["ffmpeg"],"-v","error","-xerror","-i",str(candidate),"-f","null","-"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=600,**child_options())
            if checked.returncode:raise MediaFailure("invalid_output","成片完整解码检查未通过")
            if self.stop.is_set():raise MediaFailure("interrupted","工作台已退出，保留原成片")
            candidate.replace(final)
            self.update(user,jid,status="succeeded",progress=100,stage="改编成片已完成",error=None,output_path=str(final),output_info=info,hypit_outcome="complete",hypit_failure=None)
        except Exception as exc:
            if getattr(exc,"code",None)=="hypit_worker_unavailable":
                self.update(user,jid,build_submission_pending=False)
            self.update(user,jid,status="interrupted" if self.stop.is_set() else "failed",error={"code":getattr(exc,"code","render_failed"),"message":getattr(exc,"message","参考视频制作失败，请检查项目与运行环境")},stage="制作未完成")
        finally:
            with self.lock:self.active.discard(jid)

    def shutdown(self):
        self.stop.set()
        for row in self.store.all("SELECT user_id,id,value FROM remix_jobs"):
            if json.loads(row["value"])["status"]=="running":
                self.update(row["user_id"],row["id"],status="interrupted",stage="工作台已退出，原构建编号保留")


def public(job):
    hidden={"runtime_config","media_config","output_path","runtime_state_home"}
    result={k:v for k,v in job.items() if k not in hidden}
    result["file_url"]=f"/api/remix/jobs/{job['id']}/file" if job["status"]=="succeeded" else None
    result["plan_compatibility"]=plan_compatibility(job.get("svml", ""),job.get("svs_files",{}))
    result["presenter_stale"]=bool(job.get("presenter_narration_stale"))
    from . import hypit_retirement as retirement
    result["legacy_read_only"] = retirement.read_only(job)
    result["legacy_build_recoverable"] = retirement.read_only(job) and retirement.can_read_build(job)
    return result


def _viral_handoff(source, target, config):
    """Preserve the selected download. Editors require a copy with an audio track."""
    from .media_runner import media_input_path

    info = probe_media(source, config["ffprobe"])
    if info["has_audio"]:
        shutil.copy2(source, target)
        return
    try:
        # Limit just the generated silence. Never encode or truncate the source video.
        subprocess.run(
            [config["ffmpeg"], "-nostdin", "-y", "-v", "error", "-xerror",
             "-i", media_input_path(source), "-f", "lavfi", "-t", str(info["duration"]),
             "-i", "anullsrc=sample_rate=48000:channel_layout=stereo",
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
             "-movflags", "+faststart", str(target)],
            capture_output=True, timeout=180, check=True, **child_options(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaFailure("silent_track_failed", "交接副本添加静音轨失败，请检查 FFmpeg 后重试。原片已保留。") from exc
    checked = probe_media(target, config["ffprobe"])
    if not checked["has_audio"] or not checked["has_video"] or abs(checked["duration"] - info["duration"]) > .12:
        raise MediaFailure("silent_track_failed", "交接副本音画校验未通过，原片已保留。")


def create_remix_router(app,authenticated,error):
    from . import hypit_retirement as retirement
    router=APIRouter(prefix="/api/remix")
    def uid(auth):return str(auth["user"]["id"])
    def environment():
        app.state.remix.environment.app=app
        return app.state.remix.environment
    @router.get("/environment")
    def environment_status(auth=Depends(authenticated)):
        if retirement.RETIRED:
            return {"environment": retirement.status()}
        return {"environment":environment().status(uid(auth))}
    @router.post("/environment/check")
    def environment_check(auth=Depends(authenticated)):
        if retirement.RETIRED:
            return {"environment": retirement.status()}
        try:return {"environment":environment().start(uid(auth))}
        except MediaFailure as exc:raise error(409,exc.code,exc.message) from None
    @router.post("/environment/prepare")
    def environment_prepare(auth=Depends(authenticated)):
        if retirement.RETIRED:
            raise error(409, retirement.CODE, retirement.MESSAGE)
        try:return {"environment":environment().start(uid(auth),prepare=True)}
        except MediaFailure as exc:raise error(409,exc.code,exc.message) from None
    def get(user,jid):
        value=app.state.remix.get(user,jid)
        if value is None:raise error(404,"not_found","参考视频任务不存在")
        return value
    def presenter_for(user,presenter_id):
        workflow=getattr(app.state,"remix_workflow",None)
        if workflow:return workflow.presenter(user,presenter_id)
        row=app.state.store.one("SELECT value FROM media_jobs WHERE id=? AND user_id=?",(presenter_id,user))
        presenter=json.loads(row["value"]) if row else None
        if not presenter or presenter["status"]!="succeeded" or not presenter.get("output_path"):
            raise error(400,"invalid_presenter","请选择已完成且文件可用的数字人成片")
        target=(app.state.media.root/presenter_id/"final.mp4").resolve()
        if Path(presenter["output_path"]).resolve()!=target or not target.is_file():
            raise error(400,"invalid_presenter","数字人成片文件不存在或路径不正确")
        return presenter
    @router.get("/config")
    def config(auth=Depends(authenticated)):return {"config":app.state.remix.config(uid(auth))}
    @router.put("/config")
    def put_config(body:RemixConfig,auth=Depends(authenticated)):
        user=uid(auth);value={**app.state.remix.config(user),**body.model_dump(exclude_unset=True)}
        with app.state.store.transaction() as db:db.execute("INSERT INTO remix_config VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET value=excluded.value",(user,encoded(value)))
        return {"config":value}
    @router.get("/jobs")
    def listing(scenario: Scenario | None = None, auth=Depends(authenticated)):
        values = [json.loads(r["value"]) for r in app.state.store.all("SELECT value FROM remix_jobs WHERE user_id=? ORDER BY rowid DESC", (uid(auth),))]
        return {"items": [public(v) for v in values if (v.get("replica") or {}).get("scenario") == scenario][:100]}
    @router.post("/jobs")
    def create(body:RemixInput,auth=Depends(authenticated)):
        # Serializes imports, including replay checks, without holding the DB through ffmpeg.
        with app.state.remix.import_lock:
            return create_import(body,auth)

    def create_import(body,auth):
        user=uid(auth)
        fields=body.model_dump(exclude={"request_id"})
        if not body.scenario:
            fields.pop("scenario", None)
            fields.pop("recipe", None)
        if fields.get("mode")=="adaptation":fields.pop("mode",None)
        payload=encoded(fields)
        if body.request_id:
            prior=app.state.store.one("SELECT payload,job_id FROM remix_requests WHERE user_id=? AND request_id=?",(user,body.request_id))
            if prior:
                if prior["payload"]!=payload:
                    raise error(409,"idempotency_conflict","请求编号已用于另一份参考视频导入")
                return {"job":public(get(user,prior["job_id"]))}
        if retirement.RETIRED and body.mode == "adaptation" and not body.scenario:
            raise error(409, retirement.CODE, retirement.MESSAGE)
        row=app.state.store.one("SELECT value FROM media_assets WHERE id=? AND user_id=?",(body.reference_asset_id,user)) if body.reference_asset_id else None
        if body.reference_asset_id and not row:raise error(404,"not_found","参考视频素材不存在")
        from .video_scene_contract import SCENE_NAMES
        ref=json.loads(row["value"]) if row else {"id": None, "name": "多图成片" if body.scenario == "viral" else SCENE_NAMES.get(body.scenario, "商品讲解"), "duration": 0}
        if row and ref["kind"] not in ("avatar","reference_video"):raise error(400,"invalid_request","请选择视频素材")
        config=load_config(app.state.store,user)
        if row and not Path(ref["path"]).is_file():raise error(400,"asset_missing","参考文件已移动或不存在")
        presenter=None
        if body.presenter_job_id:
            presenter=presenter_for(user,body.presenter_job_id)
        jid=str(uuid.uuid4());directory=app.state.remix.root/jid
        frames=[]
        try:
            directory.mkdir(parents=True)
            if row:shutil.copyfile(ref["path"],directory/"reference.mp4")
            if presenter:shutil.copyfile(presenter["output_path"],directory/"presenter.mp4")
            font=Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts"/"simhei.ttf"
            if font.is_file():shutil.copyfile(font,directory/"font.ttf")
            duration=probe_media(directory/"reference.mp4",config["ffprobe"])["duration"] if row else 0
            for i in range(6 if row else 0):
                at=max(0,duration*(i+.2)/6);out=directory/f"frame-{i}.jpg"
                r=subprocess.run([config["ffmpeg"],"-y","-v","error","-ss",str(at),"-i",str(directory/"reference.mp4"),"-frames:v","1","-vf","scale=360:-2",str(out)],capture_output=True,timeout=60,**child_options())
                if r.returncode or not out.is_file():raise MediaFailure("frames_failed","无法提取参考视频画面")
                frames.append({"index":i,"time":at,"url":f"/api/remix/jobs/{jid}/frames/{i}","path":str(out)})
        except (OSError,subprocess.TimeoutExpired,MediaFailure) as exc:
            raise error(400,getattr(exc,"code","frames_failed"),getattr(exc,"message","参考视频提取失败")) from exc
        value={"id":jid,"version":1,"status":"awaiting_analysis","brief":body.brief,"transcript":body.transcript,"reference":{**ref,"path":str(directory/"reference.mp4"),"duration":duration},"presenter_path":str(directory/"presenter.mp4") if presenter else None,"presenter_job_id":body.presenter_job_id,"frames":frames,"analysis":"","own_script":"","segments":[],"svml":"","svs_files":{},"progress":0,"stage":"等待 WorkBuddy 分析参考视频","error":None,"build_id":None,"created_at":now(),"updated_at":now()}
        value["presenter_script"]=presenter["script"] if presenter else None
        if body.mode=="replacement":
            value.update(workflow_mode="replacement", status="ready", stage="选择自己的形象或商品")
        if body.scenario:
            from .replica import initial
            value.update(workflow_mode="scenario", replica=initial(body.scenario, body.recipe), replica_revision=1, status="ready", stage="选择素材与制作方式",
                         title={"viral": "爆款视频复刻", "store_visit": "探店视频复刻"}.get(body.scenario, "带货视频复刻"))
        with app.state.store.transaction() as db:
            from .business_number_store import assign_number
            assign_number(db,"remix_jobs",user,value)
            db.execute("INSERT INTO remix_jobs VALUES(?,?,?)",(jid,user,encoded(value)))
            if body.request_id:
                db.execute("INSERT INTO remix_requests VALUES(?,?,?,?)",(user,body.request_id,payload,jid))
        return {"job":public(value)}
    @router.get("/jobs/{jid}")
    def retrieve(jid:str,auth=Depends(authenticated)):return {"job":public(get(uid(auth),jid))}
    @file_route(router, app, "/jobs/{jid}/reference")
    def reference(jid:str,auth=Depends(authenticated)):
        get(uid(auth),jid)
        path=app.state.remix.root/jid/"reference.mp4"
        if not path.is_file():raise error(404,"not_found","已导入的参考视频文件不存在")
        return FileResponse(path,media_type="video/mp4")
    @file_route(router, app, "/jobs/{jid}/frames/{index}")
    def frame(jid:str,index:int,auth=Depends(authenticated)):
        value=get(uid(auth),jid)
        if index<0 or index>=len(value["frames"]):raise error(404,"not_found","画面不存在")
        return FileResponse(app.state.remix.root/jid/f"frame-{index}.jpg",media_type="image/jpeg")
    @router.put("/jobs/{jid}/plan")
    def plan(jid:str,body:RemixPlan,auth=Depends(authenticated)):
        user=uid(auth)
        if retirement.read_only(get(user, jid)):
            raise error(409, retirement.CODE, retirement.MESSAGE)
        with app.state.remix.job_lock(user,jid),app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE");value=get(user,jid)
            if value["version"]!=body.expected_version or value["status"]=="running":raise error(409,"version_conflict","任务已变化，请重新读取")
            if execution_pending(value):raise error(409,"build_receipt_uncertain","上次制作的结果还未确定，请先继续查看原任务进度，再修改方案。")
            if hasattr(app.state,"remix_workflow"):app.state.remix_workflow.guard(user,jid,body.expected_version)
            if value.get("presenter_job_id") and value.get("presenter_script")!=body.own_script:
                raise error(409,"presenter_script_mismatch","改编稿与已绑定数字人的配音不一致，请先使用匹配的口播稿")
            if any(x.end>value["reference"]["duration"]+.1 for x in body.segments):raise error(400,"invalid_request","分段时间超出参考视频")
            if any(not re.fullmatch(r"[A-Za-z0-9_-]+\.svs",k) or len(v)>150000 for k,v in body.svs_files.items()) or len(body.svs_files)>12:raise error(400,"invalid_request","样式文件名或大小不合法")
            if '<svml' not in body.svml or 'id="final"' not in body.svml:raise error(400,"invalid_request","需提供输出 final.video 的完整本地 Hypit SVML")
            if value.get("svml"):
                previous={key:value.get(key) for key in ("version","analysis","own_script","segments","svml","svs_files","updated_at")}
                db.execute("INSERT OR IGNORE INTO remix_plan_versions VALUES(?,?,?,?)",(user,jid,value["version"],encoded(previous)))
            archive_execution(value)
            value.update(execution_id=None,started_at=None,finished_at=None,elapsed_seconds=None)
            value.update(body.model_dump(exclude={"expected_version"}),composition=None,composition_run=None,version=value["version"]+1,status="ready",stage="分析与改编方案已保存，等待确认制作",build_id=None,build_submission_pending=False,hypit_outcome=None,hypit_failure=None,error=None,output_path=None,updated_at=now())
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?",(encoded(value),jid,user))
        return {"job":public(value)}
    @router.get("/jobs/{jid}/plans")
    def plan_versions(jid:str,auth=Depends(authenticated)):
        user=uid(auth);get(user,jid)
        return {"versions":[json.loads(row["value"]) for row in app.state.store.all(
            "SELECT value FROM remix_plan_versions WHERE user_id=? AND job_id=? ORDER BY version DESC LIMIT 100",(user,jid))]}
    @router.post("/jobs/{jid}/presenter")
    def bind_presenter(jid:str,body:PresenterInput,auth=Depends(authenticated)):
        user=uid(auth)
        with app.state.remix.job_lock(user,jid),app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE");value=get(user,jid)
            if value["version"]!=body.expected_version or value["status"]=="running":
                raise error(409,"version_conflict","任务已变化，请重新读取")
            if execution_pending(value):
                raise error(409,"build_receipt_uncertain","上次制作的结果还未确定，请先继续查看原任务进度，再调整视频关联。")
            if hasattr(app.state,"remix_workflow"):app.state.remix_workflow.guard(user,jid,body.expected_version)
            presenter=presenter_for(user,body.presenter_job_id)
            if value.get("own_script") and value["own_script"]!=presenter["script"]:
                raise error(409,"presenter_script_mismatch","数字人配音与已保存的改编口播稿不一致")
            target=app.state.remix.root/jid/"presenter.mp4"
            temporary=target.with_suffix(".tmp")
            try:
                shutil.copyfile(presenter["output_path"],temporary)
                temporary.replace(target)
            except OSError as exc:
                raise error(400,"presenter_copy_failed","无法复制数字人成片，请检查文件后重试") from exc
            archive_execution(value)
            value.update(execution_id=None,started_at=None,finished_at=None,elapsed_seconds=None)
            value.update(presenter_path=str(target),presenter_job_id=body.presenter_job_id,presenter_script=presenter["script"],composition=None,composition_run=None,presenter_narration_request_id=None,presenter_narration_stale=False,
                version=value["version"]+1,build_id=None,build_submission_pending=False,hypit_outcome=None,hypit_failure=None,output_path=None,error=None,progress=0,
                status="ready" if value.get("svml") else "awaiting_analysis",stage="数字人已绑定，等待确认制作",updated_at=now())
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?",(encoded(value),jid,user))
        return {"job":public(value)}
    @router.post("/jobs/{jid}/presenter/clear")
    def clear_presenter(jid:str,body:RemixVersion,auth=Depends(authenticated)):
        user=uid(auth)
        with app.state.remix.job_lock(user,jid),app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE");value=get(user,jid)
            if value["version"]!=body.expected_version or value["status"]=="running":
                raise error(409,"version_conflict","任务已变化，请重新读取")
            if execution_pending(value):
                raise error(409,"build_receipt_uncertain","上次制作的结果还未确定，请先继续查看原任务进度，再调整视频关联。")
            if hasattr(app.state,"remix_workflow"):app.state.remix_workflow.guard(user,jid,body.expected_version)
            target=app.state.remix.root/jid/"presenter.mp4"
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                raise error(400,"presenter_clear_failed","数字人副本正在使用，未解除绑定，请稍后重试") from exc
            archive_execution(value)
            value.update(execution_id=None,started_at=None,finished_at=None,elapsed_seconds=None)
            value.update(presenter_path=None,presenter_job_id=None,presenter_script=None,composition=None,composition_run=None,presenter_narration_request_id=None,presenter_narration_stale=False,
                version=value["version"]+1,build_id=None,build_submission_pending=False,hypit_outcome=None,hypit_failure=None,output_path=None,error=None,progress=0,
                status="ready" if value.get("svml") else "awaiting_analysis",stage="已解除数字人绑定，可修改改编稿",updated_at=now())
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?",(encoded(value),jid,user))
        return {"job":public(value)}
    @router.post("/jobs/{jid}/render")
    def render(jid:str,body:RemixVersion,auth=Depends(authenticated)):
        with app.state.updater.lock,app.state.remix.job_lock(uid(auth),jid):
            candidate = get(uid(auth), jid)
            if retirement.read_only(candidate) and not retirement.can_read_build(candidate):
                raise error(409, retirement.CODE, retirement.MESSAGE)
            try:environment().checkpoint(uid(auth))
            except MediaFailure as exc:raise error(409,exc.code,exc.message) from None
            return render_confirmed(jid,body,auth)

    def render_confirmed(jid,body,auth):
        user=uid(auth)
        candidate=get(user,jid)
        if candidate["version"]!=body.expected_version or candidate["status"] not in ("ready","failed","interrupted"):
            raise error(409,"version_conflict","任务状态已变化，请重新读取")
        fresh=not (candidate.get("build_id") or candidate.get("build_submission_pending")) or candidate.get("hypit_outcome")=="failed"
        if not fresh and (not isinstance(candidate.get("runtime_config"), dict)
                          or not isinstance(candidate.get("media_config"), dict)
                          or any(not isinstance(candidate["runtime_config"].get(key), str)
                                 or not candidate["runtime_config"][key]
                                 for key in ("hypit_entry", "node_executable"))):
            raise error(409, "legacy_runtime_missing", "原构建配置已缺失，构建编号和历史记录保留；请联系支持核对原任务，不会自动重新制作。")
        validated_config=app.state.remix.config(user) if fresh else None
        if fresh:
            if hasattr(app.state,"remix_workflow"):app.state.remix_workflow.guard(user,jid,body.expected_version)
            if candidate.get("presenter_narration_stale"):raise error(409,"narration_changed","声音已更换，请先生成匹配的数字人视频，或重新选择已有成片。")
            compatible=plan_compatibility(candidate.get("svml", ""),candidate.get("svs_files",{}))
            if compatible["status"]=="needs_update":raise error(400,"hypit_plan_incompatible",compatible["message"])
            # Validate outside the SQLite write transaction; confirmation still checks the version below.
            try:validate_runtime(validated_config)
            except MediaFailure as exc:raise error(400,exc.code,exc.message) from None
        with app.state.store.transaction() as db:
            db.execute("BEGIN IMMEDIATE");value=get(user,jid)
            if value["version"]!=body.expected_version or value["status"] not in ("ready","failed","interrupted"):raise error(409,"version_conflict","任务状态已变化，请重新读取")
            video_ref,any_ref=presenter_references(value["svml"])
            composition=value.get("composition")
            composed=False
            if composition and composition.get("script")==value.get("own_script") and composition.get("presenter_job_id")==value.get("presenter_job_id"):
                from .remix_composition import digest
                source=app.state.remix.root/jid/"composition-source.mp4"
                composed=(source.is_file() and digest(source)==composition.get("sha256") and 'src="./composition-source.mp4"' in value["svml"])
            if value.get("presenter_job_id"):
                if not video_ref and not composed:
                    raise error(400,"presenter_not_referenced","画面方案没有使用已关联的数字人视频，请让 WorkBuddy 使用这份素材更新方案后再制作。")
                if not (app.state.remix.root/jid/"presenter.mp4").is_file():
                    raise error(400,"presenter_missing","已绑定数字人副本不存在，请重新关联数字人成片")
            elif any_ref:
                raise error(400,"presenter_required","方案需要数字人成片，请先按改编口播稿制作并关联数字人，再开始渲染")
            if value.get("build_id") and value.get("hypit_outcome")=="failed":
                archive_execution(value)
                previous=list(value.get("previous_builds",[]))
                previous.append({"id":value["build_id"],"outcome":"failed","retired_at":now()})
                value.update(previous_builds=previous,build_id=None,build_submission_pending=False,
                    hypit_outcome=None,hypit_failure=None,output_path=None)
                receipt=app.state.remix.root/jid/"hypit-build-receipt.json"
                try:receipt.unlink(missing_ok=True)
                except OSError as exc:raise error(400,"receipt_cleanup_failed","暂时无法重新开始制作，请稍后重试") from exc
            resuming=bool(value.get("build_id") or value.get("build_submission_pending"))
            cfg=value["runtime_config"] if resuming else app.state.remix.config(user)
            if not resuming and cfg!=validated_config:raise error(409,"hypit_config_changed","视频合成设置已变化，请重新检查后再制作。")
            if not Path(cfg["hypit_entry"]).is_file():
                if retirement.read_only(value):
                    raise error(409, "legacy_runtime_missing", "原构建使用的工具已不可用，构建编号和已有成片保留；请联系支持核对原任务。")
                raise error(400,"hypit_unavailable","请先配置独立安装的 Hypit CLI")
            directory=app.state.remix.root/jid
            media=value["media_config"] if resuming else load_config(app.state.store,user)
            if not resuming:
                write_project(directory,value["svml"],value["svs_files"],cfg,media,app.state.remix.environment.owner_root(user)/"browser-cache")
                value["runtime_state_home"]=str(app.state.remix.environment.owner_root(user)/"state")
                if not value.get("execution_id") or value.get("finished_at"):
                    archive_execution(value)
                    value.update(execution_id=str(uuid.uuid4()),started_at=now(),finished_at=None,elapsed_seconds=None,
                        runtime_version="0.3.1",input_version=body.expected_version)
            value.update(status="running",version=value["version"]+1,stage="正在准备视频制作",progress=5,error=None,runtime_config=cfg,media_config=media,updated_at=now())
            db.execute("UPDATE remix_jobs SET value=? WHERE id=? AND user_id=?",(encoded(value),jid,user))
        app.state.remix.submit(user,jid)
        return {"job":public(value)}
    def render_owned(user,jid,version):
        return render(jid,RemixVersion(expected_version=version),{"user":{"id":user}})
    app.state.remix_render=render_owned
    @router.post("/jobs/{jid}/materials")
    def archive_materials(jid: str, body: RemixVersion, auth=Depends(authenticated)):
        user = uid(auth); value = get(user, jid)
        path = (app.state.remix.root / jid / "final.mp4").resolve()
        if value["version"] != body.expected_version:
            raise error(409, "version_conflict", "改编方案已有新版本，请核对当前成片后再继续")
        if value["status"] != "succeeded" or not path.is_file():
            raise error(409, "result_not_ready", "请先完成参考视频改编")
        importer = getattr(app.state, "media_result_import", None)
        if not importer:
            raise error(409, "archive_unavailable", "成片保存服务暂不可用，请稍后重试")
        with app.state.remix.import_lock:
            before = path.stat()
            frozen = path.with_name(f"materials-source-v{value['version']}.mp4")
            temporary = path.with_name("materials-copy-" + uuid.uuid4().hex + ".mp4")
            try:
                if (value.get("replica") or {}).get("scenario") == "viral":
                    try:
                        _viral_handoff(path, temporary, load_config(app.state.store, user))
                    except MediaFailure as exc:
                        raise error(400, exc.code, exc.message) from None
                else:
                    shutil.copy2(path, temporary)
                current = get(user, jid)
                after = path.stat()
                if current["version"] != value["version"] or current["status"] != "succeeded" or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise error(409, "source_changed", "改编成片已更新，请核对最新视频后再继续")
                temporary.replace(frozen)
                result = importer(user, {"request_id": f"reference-materials:{jid}:{value['version']}", "output_path": str(frozen),
                    "title": value.get("title") or "参考改编成片", "script": value.get("own_script") or "", "source_skill": "reference-adaptation"}, "reference_adaptation")
                if (value.get("replica") or {}).get("scenario") == "viral":
                    from .community_runtime.attribution_sources import remember_handoff
                    remember_handoff(app.state.store, user, value, result["job"]["id"])
                return result
            finally:
                temporary.unlink(missing_ok=True)
                frozen.unlink(missing_ok=True)
    @file_route(router, app, "/jobs/{jid}/file")
    def output(jid:str,auth=Depends(authenticated)):
        value=get(uid(auth),jid);path=app.state.remix.root/jid/"final.mp4"
        if value["status"]!="succeeded" or not path.is_file():raise error(404,"not_found","成片尚未完成")
        return FileResponse(path,media_type="video/mp4",filename="reference-adaptation.mp4")
    return router
