"""SQLite persistence; all scan results commit atomically."""
import json
import sqlite3
import threading
from contextlib import contextmanager

from .session_secrets import SessionCodec
from .read_timing import timed_lock


class Store:
    def __init__(self, path, *, session_protector=None, diagnostics=None):
        self.lock = threading.RLock()
        self.session_codec = SessionCodec(session_protector)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.diagnostics = diagnostics
        self._diagnostic_observer = None
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS media_config (user_id TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS media_assets (id TEXT PRIMARY KEY,user_id TEXT NOT NULL,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS material_categories (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,name TEXT NOT NULL,
                name_key TEXT NOT NULL,description TEXT NOT NULL,created_at TEXT NOT NULL,
                UNIQUE(user_id,name_key));
            CREATE TABLE IF NOT EXISTS material_items (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,category_id TEXT NOT NULL
                    REFERENCES material_categories(id),
                name TEXT NOT NULL,description TEXT NOT NULL,filename TEXT NOT NULL,
                path TEXT NOT NULL,size INTEGER NOT NULL,duration REAL NOT NULL,
                version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS material_items_owner_category
                ON material_items(user_id,category_id,created_at DESC);
            CREATE TABLE IF NOT EXISTS material_import_ops (
                item_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,
                target_path TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS material_upload_keys (
                user_id TEXT NOT NULL,request_id TEXT NOT NULL,item_id TEXT NOT NULL,
                status TEXT NOT NULL,payload TEXT NOT NULL,updated_at TEXT NOT NULL,
                PRIMARY KEY(user_id,request_id));
            CREATE TABLE IF NOT EXISTS material_use_ops (
                user_id TEXT NOT NULL,item_id TEXT NOT NULL,version INTEGER NOT NULL,
                status TEXT NOT NULL,token TEXT NOT NULL,target_path TEXT NOT NULL,
                asset_id TEXT,updated_at TEXT NOT NULL,
                PRIMARY KEY(user_id,item_id,version));
            CREATE TABLE IF NOT EXISTS material_file_cleanup (
                id TEXT PRIMARY KEY,kind TEXT NOT NULL,user_id TEXT NOT NULL,
                item_id TEXT NOT NULL,path TEXT NOT NULL,created_at TEXT NOT NULL,
                UNIQUE(path));
            CREATE TABLE IF NOT EXISTS media_jobs (id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS media_handoffs (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,
                version INTEGER NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS integration_config (
                user_id TEXT NOT NULL, provider TEXT NOT NULL, value TEXT NOT NULL,
                PRIMARY KEY(user_id,provider));
            CREATE TABLE IF NOT EXISTS session (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS workspaces (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                root_path TEXT NOT NULL, path_key TEXT NOT NULL,
                last_scan_job_id TEXT, UNIQUE(user_id,path_key));
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                status TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0, total INTEGER,
                summary TEXT, error TEXT, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_scan ON jobs(workspace_id)
                WHERE status IN ('queued','running');
            CREATE TABLE IF NOT EXISTS variants (
                workspace_id TEXT NOT NULL REFERENCES workspaces(id), content_id TEXT NOT NULL,
                variant_id TEXT NOT NULL, value TEXT NOT NULL,
                PRIMARY KEY(workspace_id,content_id,variant_id));
            CREATE TABLE IF NOT EXISTS ip_profiles (
                user_id TEXT PRIMARY KEY, version INTEGER NOT NULL,
                fields TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ip_working (
                user_id TEXT PRIMARY KEY, version INTEGER NOT NULL, base_version INTEGER NOT NULL,
                fields TEXT NOT NULL, facts TEXT NOT NULL, suggestions TEXT NOT NULL,
                unknowns TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ip_drafts (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, base_version INTEGER NOT NULL,
                fields TEXT NOT NULL, interview_summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                confirmed_version INTEGER, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS benchmark_sources (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, version INTEGER NOT NULL, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS benchmark_reports (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, value TEXT NOT NULL, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS benchmark_discoveries (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, value TEXT NOT NULL,
                request_id TEXT, result_payload TEXT);
            CREATE TABLE IF NOT EXISTS creator_interviews (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                value TEXT NOT NULL, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS creator_plans (
                user_id TEXT PRIMARY KEY, version INTEGER NOT NULL, profile_version INTEGER NOT NULL,
                fields TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS creator_plan_drafts (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, base_version INTEGER NOT NULL, profile_version INTEGER NOT NULL,
                fields TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                confirmed_version INTEGER, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS creations (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, value TEXT NOT NULL, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS creation_revisions (
                creation_id TEXT NOT NULL REFERENCES creations(id), number INTEGER NOT NULL,
                value TEXT NOT NULL, PRIMARY KEY(creation_id,number));
            CREATE TABLE IF NOT EXISTS creation_operations (
                creation_id TEXT NOT NULL REFERENCES creations(id), request_id TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(creation_id,request_id));
            CREATE TABLE IF NOT EXISTS video_download_jobs (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, status TEXT NOT NULL, value TEXT NOT NULL,
                UNIQUE(user_id,request_id));
            CREATE INDEX IF NOT EXISTS video_download_jobs_user ON video_download_jobs(user_id);
            CREATE TABLE IF NOT EXISTS video_sources (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS video_source_texts (
                id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES video_sources(id),
                user_id TEXT NOT NULL, kind TEXT NOT NULL, version INTEGER NOT NULL,
                value TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS video_source_texts_source ON video_source_texts(source_id,version);
            CREATE TABLE IF NOT EXISTS video_source_text_operations (
                source_id TEXT NOT NULL REFERENCES video_sources(id), user_id TEXT NOT NULL,
                request_id TEXT NOT NULL, payload TEXT NOT NULL, text_id TEXT NOT NULL,
                PRIMARY KEY(user_id,request_id));
            CREATE TABLE IF NOT EXISTS video_transcription_jobs (
                id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES video_sources(id),
                user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, status TEXT NOT NULL, value TEXT NOT NULL,
                UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS video_copy_projects (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload TEXT NOT NULL, value TEXT NOT NULL, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS video_copy_runs (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT NOT NULL,
                request_id TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                value TEXT NOT NULL, UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS prompt_templates (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS prompt_template_versions (
                id TEXT NOT NULL,user_id TEXT NOT NULL,version INTEGER NOT NULL,value TEXT NOT NULL,
                PRIMARY KEY(user_id,id,version));
            CREATE TABLE IF NOT EXISTS prompt_template_operations (
                user_id TEXT NOT NULL,request_id TEXT NOT NULL,payload TEXT NOT NULL,value TEXT NOT NULL,
                PRIMARY KEY(user_id,request_id));
            CREATE TABLE IF NOT EXISTS copy_review_runs (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS learning_brains (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS learning_runs (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,
                UNIQUE(user_id,request_id));
            CREATE INDEX IF NOT EXISTS learning_runs_user ON learning_runs(user_id,status);
            CREATE TABLE IF NOT EXISTS learning_adoptions (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,
                payload TEXT NOT NULL,value TEXT NOT NULL,UNIQUE(user_id,request_id));
            CREATE TABLE IF NOT EXISTS production_jobs (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,project_id TEXT NOT NULL,
                request_id TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,value TEXT NOT NULL,
                UNIQUE(user_id,request_id));
            CREATE INDEX IF NOT EXISTS production_jobs_user ON production_jobs(user_id,project_id,status);
            CREATE TABLE IF NOT EXISTS production_workspaces (
                user_id TEXT NOT NULL,project_id TEXT NOT NULL,value TEXT NOT NULL,
                PRIMARY KEY(user_id,project_id));
            CREATE TABLE IF NOT EXISTS production_assets (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS publishing_batches (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                payload_hash TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL,
                value TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(user_id,request_id));
            CREATE INDEX IF NOT EXISTS publishing_batches_user
                ON publishing_batches(user_id,created_at DESC);
            CREATE TABLE IF NOT EXISTS publishing_targets (
                id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES publishing_batches(id),
                user_id TEXT NOT NULL, status TEXT NOT NULL, value TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS publishing_targets_batch ON publishing_targets(batch_id);
            CREATE TABLE IF NOT EXISTS publishing_attempts (
                id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES publishing_batches(id),
                kind TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                finished_at TEXT, detail TEXT);
            CREATE INDEX IF NOT EXISTS publishing_attempts_batch ON publishing_attempts(batch_id);
            CREATE TABLE IF NOT EXISTS publishing_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL REFERENCES publishing_batches(id),
                target_id TEXT, kind TEXT NOT NULL, value TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS publishing_events_batch ON publishing_events(batch_id,id);
        """)

    @contextmanager
    def transaction(self):
        with timed_lock(self.lock):
            observer = None
            if self.diagnostics is not None:
                try:
                    from .diagnostics.tasks import TaskObserver, ObservedConnection
                    if self._diagnostic_observer is None:
                        self._diagnostic_observer = TaskObserver(self.db, self.diagnostics)
                    observer = self._diagnostic_observer
                except Exception:
                    pass
            try:
                yield ObservedConnection(self.db, observer) if observer is not None else self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                if observer is not None:
                    try:
                        observer.rollback()
                    except Exception:
                        pass
                raise
            if observer is not None:
                try:
                    observer.committed()
                except Exception:
                    pass

    def one(self, sql, args=()):
        with timed_lock(self.lock):
            row = self.db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql, args=()):
        with timed_lock(self.lock):
            return [dict(row) for row in self.db.execute(sql, args).fetchall()]

    def get_session(self):
        with timed_lock(self.lock):
            row = self.one("SELECT value FROM session WHERE id=1")
            if not row:
                return None
            value, legacy = self.session_codec.decode(row["value"])
            if legacy:
                # Protect legacy credentials before they can be used or backed up.
                # A protection failure keeps the old record and fails closed.
                self.set_session(value)
                try:
                    self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    # Another reader can delay WAL truncation; never discard data.
                    pass
            return value

    def set_session(self, value):
        protected = self.session_codec.encode(value) if value is not None else None
        with self.transaction() as db:
            db.execute("DELETE FROM session")
            if protected is not None:
                db.execute("INSERT INTO session VALUES(1,?)", (protected,))
