"""Business source adapters for the shared title and channel-cover workspace."""
from pathlib import Path
import threading


class ProductionTitleCoverBackend:
    def __init__(self, app, error):
        self.app, self.error = app, error

    @property
    def root(self):
        return self.app.state.production.root

    def current(self, db, user, project, require=True):
        from .production import _current
        return _current(db, user, project, self.error, require=require)

    def workspace(self, db, user, project):
        from .production import _workspace
        return _workspace(db, user, project)

    def save_workspace(self, db, user, value):
        from .production import _save_workspace
        return _save_workspace(db, user, value)

    def read_job(self, db, user, identifier):
        from .production import _read
        return _read(db, "production_jobs", identifier, user, self.error)

    def stale(self, db, user, job):
        from .production import _stale
        return _stale(db, user, job, self.error)

    def source(self, db, user, project, creation):
        identifier = self.workspace(db, user, project)["selected"].get("edit")
        if not identifier:
            return None
        job = self.read_job(db, user, identifier)
        return job if job["status"] == "succeeded" and not self.stale(db, user, job) else None

    def select(self, db, user, workspace, job):
        from .production import _select
        return _select(db, user, workspace, job)

    def create(self, user, payload, port, *, workflow_control=None):
        return self.app.state.production_actions.create(user, payload, port=port,
            **({"workflow_control": workflow_control} if workflow_control is not None else {}))

    def get(self, user, identifier):
        return self.app.state.production_actions.get(user, identifier)

    def file_url(self, identifier):
        return f"/api/production/jobs/{identifier}/file"

    def checked_cover(self, db, user, identifier):
        from .production import _sha256
        job = self.read_job(db, user, identifier)
        path = Path(job["_output_path"]).resolve()
        if not path.is_relative_to((self.root / identifier).resolve()) or not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
            raise self.error(409, "invalid_cover", "封面文件不可用，请重新生成")
        if _sha256(path, threading.Event()) != job["output"]["sha256"]:
            raise self.error(409, "asset_changed", "封面文件已变化，请重新选择")
        return path.read_bytes()
