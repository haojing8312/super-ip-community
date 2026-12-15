"""Install only bundled WorkBuddy capabilities, preserving user-owned configuration."""
import hashlib
import io
import zipfile
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import sys
import threading
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel

from .oem import connector_name
CONNECTOR = "super-ip-workbench"  # Compatibility for existing imports.


def workbuddy_protocol_registered():
    """Use the OS registration, never a path supplied by an HTTP request."""
    if os.name != "nt":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "workbuddy") as key:
            winreg.QueryValueEx(key, "URL Protocol")
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"workbuddy\shell\open\command") as key:
            command, _ = winreg.QueryValueEx(key, "")
        return bool(str(command).strip())
    except OSError:
        return False


def tree_hash(path):
    path = Path(path)
    def linked(item):
        if item.is_symlink() or (getattr(item, "is_junction", None) and item.is_junction()):
            return True
        try:
            attributes = getattr(os.stat(item, follow_symlinks=False), "st_file_attributes", 0)
        except FileNotFoundError:
            return False
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

    if linked(path):
        return "conflict"
    if not path.exists():
        return None
    if not path.is_dir():
        return "conflict"
    digest = hashlib.sha256()
    files = []
    directories = [path]
    while directories:
        for item in directories.pop().iterdir():
            if linked(item):
                return "conflict"
            if item.is_dir():
                directories.append(item)
            elif item.is_file():
                files.append(item)
            else:
                return "conflict"
    for item in sorted(files, key=lambda p: p.relative_to(path).as_posix()):
        digest.update(item.relative_to(path).as_posix().encode())
        digest.update(b"\0")
        digest.update(item.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def path_occupied(path):
    """Include broken symlinks when checking that a rename target is free."""
    return path.exists() or path.is_symlink()


class WorkBuddySetup:
    @property
    def bundle(self):
        from .managed_skills import managed_bundle
        return managed_bundle(self._bundle_source, self.data)

    @bundle.setter
    def bundle(self, value):
        self._bundle_source = Path(value)

    def __init__(self, data_dir, *, profile=None, bundle=None, command=None, args=None):
        self.profile = Path(profile) if profile is not None else Path(os.environ.get("WORKBUDDY_CONFIG_DIR") or os.environ.get("CODEBUDDY_CONFIG_DIR") or Path.home() / ".workbuddy")
        self.data = Path(data_dir) / "workbuddy-setup"
        frozen = getattr(sys, "frozen", False)
        if bundle is not None:
            self.bundle = Path(bundle)
        elif frozen:
            installed = Path(sys.executable).parent
            self.bundle = installed if (installed / "skill-manifest.json").is_file() else Path(sys._MEIPASS) / "workbuddy"
        else:
            self.bundle = Path(__file__).resolve().parents[2] / "integrations" / "workbuddy"
        self.command = command or (str(Path(sys.executable).parent / "superip-cli.exe") if frozen else sys.executable)
        self.args = args if args is not None else (["mcp"] if frozen else ["-m", "superip", "mcp"])
        self.lock = threading.RLock()
        self.challenges = {}

    def open_app(self, user):
        # Launch only after an authenticated, explicit user action. The protocol
        # selects the installed WorkBuddy and lets Windows focus an existing app.
        if not workbuddy_protocol_registered():
            raise ValueError("未检测到 WorkBuddy 的系统启动入口，请手动打开 WorkBuddy")
        os.startfile("workbuddy:")
        return {"requested": True}

    def read(self, path, default):
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def receipt(self):
        return self.read(self.data / "receipt.json", {"skills": {}})

    def manifest(self):
        value = self.read(self.bundle / "skill-manifest.json", {})
        skills = value.get("skills", [])
        if not skills or any((not x["name"].startswith("superip-") and x["name"] != "superip-ai-editing") or Path(x["name"]).name != x["name"] or "/" in x["name"] or "\\" in x["name"] for x in skills):
            raise ValueError("配套技能清单不完整，请修复客户端安装")
        return skills

    def config(self):
        value = self.read(self.profile / "mcp.json", {"mcpServers": {}})
        if not isinstance(value, dict) or not isinstance(value.get("mcpServers", {}), dict):
            raise ValueError("WorkBuddy mcp.json 格式不支持，请在 WorkBuddy 中手动导入连接器")
        value.setdefault("mcpServers", {})
        return value

    def expected_connector(self):
        return {"type": "stdio", "command": self.command, "args": self.args, "timeout": 30000}

    def owned_connector(self, value):
        if isinstance(value, dict) and value.get("command") == self.command:
            return True
        if not isinstance(value, dict):
            return False
        cmd = str(value.get("command", "")).replace("\\", "/").split("/")[-1].lower()
        return cmd == "superip-cli.exe"

    def status(self, user):
        with self.lock:
            warnings = []
            receipt = self.receipt()
            skills = []
            for item in self.manifest():
                name = item["name"]
                bundled = tree_hash(self.bundle / "skills" / name)
                current = tree_hash(self.profile / "skills" / name)
                if not bundled or bundled == "conflict":
                    raise ValueError("配套技能文件不完整，请修复客户端安装")
                state = "missing" if current is None else "current" if current == bundled else "outdated" if current == receipt["skills"].get(name) else "conflict"
                skills.append({"name": name, "status": state})
            try:
                entry = self.config()["mcpServers"].get(connector_name())
                if entry is None:
                    connector_status = "missing"
                elif not self.owned_connector(entry) or entry.get("disabled", False):
                    connector_status = "conflict"
                elif entry.get("command") == self.command and entry.get("args") == self.args:
                    connector_status = "configured"
                else:
                    connector_status = "missing"
                    warnings.append("连接器的启动路径或参数已变化，请安装或修复配套能力。")
                if isinstance(entry, dict) and entry.get("disabled"):
                    warnings.append("连接器已被停用，请在 WorkBuddy 中自行启用；工作台不会修改你的停用选择。")
            except (ValueError, OSError):
                connector_status = "conflict"
                warnings.append("连接器配置无法读取，请在 WorkBuddy 中检查或手动导入；原配置不会被覆盖。")
            detected = self.profile.is_dir()
            if not detected:
                warnings.append("请先安装并启动一次 WorkBuddy，然后重新检查。")
            else:
                warnings.append("首次安装后请在 WorkBuddy 确认连接器授权并重新打开会话；若未识别，请重启 WorkBuddy 或使用自定义连接器导入。")
            latest = self.read(self.data / "latest.json", None)
            can_rollback = bool(latest and any(not op.get("restored") for op in self.read(Path(latest["journal"]), {}).get("operations", [])))
            token = self.challenges.setdefault(str(user), secrets.token_urlsafe(18))
            verifications = self.read(self.data / "verification.json", {})
            verification = dict(verifications.get(str(user), {"status": "pending"}))
            if not detected or connector_status != "configured":
                verification["status"] = "pending"
                if verification.get("verified_at"):
                    warnings.append("连接器配置已变化，请修复后重新验证连接调用。")
            if any(item["status"] == "conflict" for item in skills):
                warnings.append("有配套技能包含本地修改或来源未知；安装时将保留这些文件，只更新其余技能。")
            return {"detected": detected, "profile_path": str(self.profile), "skills": skills,
                    "connector": {"status": connector_status, "command": self.command, "args": self.args},
                    "verification": verification,
                    "prompt": f"请通过 {connector_name()} 连接器调用 workbuddy_connection_verify，验证码 {token}",
                    "can_rollback": can_rollback, "warnings": warnings, "can_install": detected and connector_status != "conflict"}

    def install(self, user):
        with self.lock:
            state = self.status(user)
            if not state["can_install"]:
                raise ValueError("请先处理 WorkBuddy 检测或配置冲突，现有文件未修改")
            self.data.mkdir(parents=True, exist_ok=True)
            run = self.data / "backups" / secrets.token_hex(12)
            run.mkdir(parents=True)
            latest_path = self.data / "latest.json"
            previous_latest = self.read(latest_path, None)
            # Keep directory renames on the Skill's volume even when data_dir
            # and the WorkBuddy profile are on different Windows drives.
            skill_run = self.profile / "skills" / f".superip-setup-{run.name}"
            old_receipt = self.receipt()
            receipt = {"skills": dict(old_receipt["skills"])}
            operations = []
            journal = {"operations": operations, "old_receipt": old_receipt,
                       "profile_path": str(self.profile.resolve()), "previous_latest": previous_latest}
            warnings = []
            def record_operation(op):
                # Persist recovery before touching WorkBuddy files. A crash
                # after the rename still leaves rollback reachable on restart.
                operations.append(op)
                write_json(run / "journal.json", journal)
                write_json(latest_path, {"journal": str(run / "journal.json")})

            def restore_previous_latest():
                if previous_latest is None:
                    latest_path.unlink(missing_ok=True)
                else:
                    write_json(latest_path, previous_latest)

            def replace_skill(name, source, expected_before):
                dest = self.profile / "skills" / name
                before = tree_hash(dest)
                if before != expected_before or before == "conflict":
                    return False
                backup = skill_run / f"backup-{name}"
                stage = skill_run / f"stage-{name}"
                after = tree_hash(source) if source else None
                if source:
                    if after in (None, "conflict"):
                        raise ValueError(f"配套技能 {name} 文件不完整，请修复客户端安装")
                    skill_run.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(source, stage)
                    if tree_hash(stage) != after:
                        return False
                # The last pre-rename check is advisory. Only the fingerprint
                # of the moved original decides whether it is safe to switch.
                if tree_hash(dest) != before:
                    return False
                if before is None and path_occupied(dest):
                    return False
                op = {"kind": "skill", "name": name, "before": before, "after": after, "backup": str(backup)}
                record_operation(op)
                if before is not None:
                    skill_run.mkdir(parents=True, exist_ok=True)
                    os.rename(dest, backup)
                    if tree_hash(backup) != before:
                        if not path_occupied(dest):
                            try:
                                os.rename(backup, dest)
                                op["restored"] = True
                                write_json(run / "journal.json", journal)
                            except OSError:
                                op["conflict_backup"] = str(backup)
                                warnings.append(f"技能 {name} 的并发修改保存在 {backup}，请手动核对。")
                        else:
                            op["conflict_backup"] = str(backup)
                            warnings.append(f"技能 {name} 的并发修改保存在 {backup}，请手动核对。")
                        return False
                if source:
                    if path_occupied(dest):
                        retained = backup if before is not None else stage
                        op["conflict_backup"] = str(retained)
                        warnings.append(f"技能 {name} 的文件保存在 {retained}，目标目录出现并发文件，请手动核对。")
                        return False
                    try:
                        os.rename(stage, dest)
                    except OSError:
                        if path_occupied(dest):
                            retained = backup if before is not None else stage
                            op["conflict_backup"] = str(retained)
                            warnings.append(f"技能 {name} 的文件保存在 {retained}，目标目录出现并发文件，请手动核对。")
                            return False
                        raise
                if tree_hash(dest) != after:
                    retained = backup if before is not None else dest
                    op["conflict_backup"] = str(retained)
                    warnings.append(f"技能 {name} 的文件保存在 {retained}，新目录出现并发修改，请手动核对。")
                    return False
                return True
            try:
                for item in state["skills"]:
                    name = item["name"]
                    if item["status"] == "conflict":
                        warnings.append(f"保留技能 {name} 的本地修改；未更新该项，其余配套技能继续安装。")
                        continue
                    bundled = tree_hash(self.bundle / "skills" / name)
                    if bundled in (None, "conflict"):
                        raise ValueError(f"配套技能 {name} 文件不完整，请修复客户端安装")
                    if item["status"] != "current":
                        expected = None if item["status"] == "missing" else old_receipt["skills"].get(name)
                        if not replace_skill(name, self.bundle / "skills" / name, expected):
                            warnings.append(f"保留技能 {name}：安装期间文件发生变化，请核对后重试。")
                            continue
                    if tree_hash(self.profile / "skills" / name) != bundled:
                        warnings.append(f"保留技能 {name}：安装期间文件发生变化，请核对后重试。")
                        continue
                    # A later local edit must never become the managed hash.
                    receipt["skills"][name] = bundled
                whitelist = self.read(self.bundle / "legacy-fingerprints.json", {})
                for item in self.manifest():
                    # The commercial version owns any pre-existing legacy skills.
                    for old in (() if connector_name()=="super-ip-community" else item.get("legacy_names", [])):
                        if Path(old).name != old or "/" in old or "\\" in old:
                            continue
                        old_hash = tree_hash(self.profile / "skills" / old)
                        if old_hash is None:
                            continue
                        if old_hash != "conflict" and old_hash in whitelist.get(old, []):
                            if not replace_skill(old, None, old_hash):
                                warnings.append(f"保留旧技能 {old}：安装期间文件发生变化，请核对后重试。")
                        else:
                            warnings.append(f"保留旧技能 {old}：无法确认来源或包含本地修改，请自行检查是否停用。")
                config = self.config()
                old_entry = config["mcpServers"].get(connector_name())
                new_entry = {**(old_entry or {}), **self.expected_connector()}
                if old_entry != new_entry:
                    record_operation({"kind": "connector", "before": old_entry, "after": new_entry})
                    config["mcpServers"][connector_name()] = new_entry
                    write_json(self.profile / "mcp.json", config)
                write_json(self.data / "receipt.json", receipt)
                if any(not op.get("restored") for op in operations):
                    write_json(run / "journal.json", journal)
                    write_json(self.data / "verification.json", {})
                    write_json(latest_path, {"journal": str(run / "journal.json")})
                elif operations:
                    restore_previous_latest()
            except Exception as exc:
                unresolved = []
                for op in reversed(operations):
                    try:
                        if self.restore(op, force=True):
                            op["restored"] = True
                        else:
                            unresolved.append(op.get("conflict_backup") or op.get("backup") or op.get("name", "连接器"))
                    except (ValueError, OSError):
                        unresolved.append(op.get("conflict_backup") or op.get("backup") or op.get("name", "连接器"))
                write_json(self.data / "receipt.json", old_receipt)
                write_json(run / "journal.json", journal)
                if unresolved:
                    write_json(latest_path, {"journal": str(run / "journal.json")})
                    raise ValueError(f"安装中断，以下内容已保留，需核对后重试：{', '.join(unresolved)}") from exc
                restore_previous_latest()
                raise
            result = self.status(user)
            result["warnings"].extend(warnings)
            return result

    def restore(self, op, force=False):
        if op["kind"] == "connector":
            config = self.config()
            current_entry = config["mcpServers"].get(connector_name())
            if current_entry == op["before"]:
                return True  # journaled, but the connector write never happened
            if current_entry != op["after"]:
                return False
            if op["before"] is None:
                config["mcpServers"].pop(connector_name(), None)
            else:
                config["mcpServers"][connector_name()] = op["before"]
            write_json(self.profile / "mcp.json", config)
        else:
            dest = self.profile / "skills" / op["name"]
            current = tree_hash(dest)
            backup = Path(op["backup"])
            # The original may never have moved, or it may already have been
            # restored before a crash prevented the journal update.
            if op["before"] is not None and current == op["before"]:
                return True
            # An absent destination is safe to restore; a changed directory
            # still belongs to the user, including during failed-install undo.
            if current != op["after"] and current is not None:
                return False
            # If fingerprinting the moved original failed during install,
            # moving it back is safer than copying or deleting anything.
            if force and current is None and op["before"] is not None and path_occupied(backup):
                os.rename(backup, dest)
                return True
            if op["before"] is not None and tree_hash(backup) != op["before"]:
                return False
            # Old journals may point to another drive. Copy the old snapshot
            # onto the profile volume before moving the current Skill.
            work = dest.parent / f".superip-setup-restore-{secrets.token_hex(12)}"
            work.mkdir(parents=True)
            stage = work / "prior"
            quarantine = work / "current"
            if op["before"] is not None:
                shutil.copytree(backup, stage)
                if tree_hash(stage) != op["before"]:
                    return False
            if current is not None:
                os.rename(dest, quarantine)
                if tree_hash(quarantine) != current:
                    if not path_occupied(dest):
                        try:
                            os.rename(quarantine, dest)
                        except OSError:
                            op["conflict_backup"] = str(quarantine)
                    else:
                        op["conflict_backup"] = str(quarantine)
                    return False
            if path_occupied(dest):
                if path_occupied(quarantine):
                    op["conflict_backup"] = str(quarantine)
                return False
            if op["before"] is not None:
                try:
                    os.rename(stage, dest)
                except OSError:
                    if path_occupied(quarantine) and not path_occupied(dest):
                        os.rename(quarantine, dest)
                    elif path_occupied(quarantine):
                        op["conflict_backup"] = str(quarantine)
                    elif op["before"] is not None:
                        op["conflict_backup"] = str(backup)
                    raise
                if tree_hash(dest) != op["before"]:
                    if path_occupied(quarantine):
                        op["conflict_backup"] = str(quarantine)
                    return False
        return True

    def rollback(self, user):
        with self.lock:
            latest = self.read(self.data / "latest.json", None)
            if not latest:
                raise ValueError("没有可恢复的接入记录")
            journal = self.read(Path(latest["journal"]), {})
            if journal.get("profile_path") != str(self.profile.resolve()):
                raise ValueError("WorkBuddy 配置位置已变化，不能恢复旧位置的文件")
            conflicts = []
            conflict_ops = []
            for op in reversed(journal["operations"]):
                if op.get("restored"):
                    continue
                try:
                    restored = self.restore(op)
                except (ValueError, OSError):
                    restored = False
                if restored:
                    op["restored"] = True
                else:
                    conflicts.append(op.get("name", "连接器"))
                    conflict_ops.append(op)
            write_json(Path(latest["journal"]), journal)
            write_json(self.data / "verification.json", {})
            receipt = self.receipt()
            for op in journal["operations"]:
                if op.get("restored") and op["kind"] == "skill":
                    prior = journal["old_receipt"]["skills"].get(op["name"])
                    if prior is None:
                        receipt["skills"].pop(op["name"], None)
                    else:
                        receipt["skills"][op["name"]] = prior
            write_json(self.data / "receipt.json", receipt)
            if not conflicts and all(op.get("restored") for op in journal["operations"]):
                if journal.get("previous_latest") is not None:
                    write_json(self.data / "latest.json", journal["previous_latest"])
                elif "previous_latest" in journal:
                    (self.data / "latest.json").unlink(missing_ok=True)
            result = self.status(user)
            result["warnings"].extend(
                f"未恢复 {op.get('name', '连接器')}：安装后已有修改，已保留"
                + (f"在 {op['conflict_backup']}。" if op.get("conflict_backup") else "。")
                for op in conflict_ops
            )
            result["rollback_conflicts"] = conflicts
            return result

    def verify(self, user, challenge, client_name):
        with self.lock:
            user = str(user)
            expected = self.challenges.get(user)
            if not expected or not secrets.compare_digest(expected, challenge):
                raise ValueError("验证码已失效，请回工作台重新获取验证指令")
            name = client_name.strip()
            verification = {"status": "verified", "client_name": name, "verified_at": datetime.now(timezone.utc).isoformat()}
            values = self.read(self.data / "verification.json", {})
            values[user] = verification
            write_json(self.data / "verification.json", values)
            self.challenges[user] = secrets.token_urlsafe(18)
            return self.status(user)


class VerificationInput(BaseModel):
    challenge: str
    client_name: str


def create_workbuddy_setup_router(app, authenticated, error):
    router = APIRouter(prefix="/api/workbuddy-setup")
    manager = WorkBuddySetup(app.state.settings.data_dir)
    app.state.workbuddy_setup = manager
    def invoke(method, auth, *args):
        try:
            return method(str(auth["user"]["id"]), *args)
        except (ValueError, OSError) as exc:
            raise error(409, "workbuddy_setup_conflict", str(exc)) from None
    @router.get("")
    def status(auth=Depends(authenticated)):
        return invoke(manager.status, auth)
    @router.post("/install")
    def install(auth=Depends(authenticated)):
        return invoke(manager.install, auth)
    @router.post("/rollback")
    def rollback(auth=Depends(authenticated)):
        return invoke(manager.rollback, auth)
    @router.post("/open")
    def open_app(auth=Depends(authenticated)):
        return invoke(manager.open_app, auth)
    @router.get("/skills/{name}.zip")
    def download(name: str, auth=Depends(authenticated)):
        if name not in {item["name"] for item in manager.manifest()}:
            raise error(404, "not_found", "技能不存在")
        source = manager.bundle / "skills" / name
        if tree_hash(source) in (None, "conflict"):
            raise error(409, "workbuddy_setup_conflict", "技能文件不可用")
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(source.rglob("*")):
                if path.is_file():
                    archive.write(path, f"{name}/{path.relative_to(source).as_posix()}")
        return Response(stream.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})
    @router.post("/verify")
    def verify(body: VerificationInput, auth=Depends(authenticated)):
        return invoke(manager.verify, auth, body.challenge, body.client_name)
    return router
