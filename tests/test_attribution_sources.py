"""Exercise cross-platform attribution using only a disposable subset of the SQLite schema."""

from contextlib import contextmanager
import json
import sqlite3

import pytest
from superip.community_runtime.attribution_sources import (
    published_sources,
    remember_handoff,
)

USER = "local-creator"
DAY = "2025-01-04T12:00:00+00:00"
URL = "https://www.douyin.com/video/123456789"


class Store:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row

    @contextmanager
    def transaction(self):
        with self.db:
            yield self.db


@pytest.fixture
def store():
    s = Store()
    assert published_sources(s, USER) == []
    s.db.executescript("""
      CREATE TABLE media_jobs (id TEXT,request_id TEXT,user_id TEXT,status TEXT,value TEXT);
      CREATE TABLE ai_edit_projects(id TEXT, user_id TEXT, value TEXT);
      CREATE TABLE remix_jobs(id TEXT, user_id TEXT, value TEXT);
      CREATE TABLE content_center_publications(source_target_id TEXT, user_id TEXT, value TEXT);
      CREATE TABLE manual_publish_plans(id TEXT,owner_id TEXT,value TEXT);
      CREATE TABLE creator_work_observations(owner TEXT,platform TEXT,uid TEXT,work TEXT, observed TEXT,value TEXT);
      CREATE TABLE creator_account_details(owner TEXT,platform TEXT,uid TEXT,display_name TEXT);
    """)
    yield s
    s.db.close()


def receipt(store, owner=USER, **attrs):
    row = {
        "status": "published",
        "work_url": URL,
        "platform": "douyin",
        "media_job_id": "copy",
        "title": "本店",
        "account_id": "a",
        **attrs,
    }
    store.db.execute(
        "INSERT INTO content_center_publications VALUES(NULL,?,?)",
        (owner, json.dumps(row)),
    )


def observation(store, uid="uid1", observed=DAY, views=52, owner=USER):
    store.db.execute(
        "INSERT INTO creator_work_observations VALUES(?,?,?,?,?,?)",
        (
            owner,
            "douyin",
            uid,
            "123456789",
            observed,
            json.dumps(
                {
                    "work_id": "123456789",
                    "metrics": {"play_count": views},
                    "published_at": DAY,
                    "publication_time_verified": False,
                    "source": "do-not-expose",
                }
            ),
        ),
    )


def add_media(store, id, request="normal", user=USER, **attrs):
    store.db.execute(
        "INSERT INTO media_jobs VALUES(?,?,?,'succeeded',?)",
        (id, request, user, json.dumps(attrs)),
    )


def test_observation_only_uses_latest_owner_and_exact_identity(store):
    store.db.execute(
        "INSERT INTO creator_account_details VALUES (?,?,?,?)",
        (USER, "douyin", "uid1", "测试店"),
    )
    observation(store, observed="2024-01-01T10:00:00+00:00", views=120)
    observation(store)
    observation(store, owner="other", views=888)
    observation(store, observed="2099-01-01T12:00:00+00:00", views=999)
    (record,) = published_sources(store, USER)
    assert record["work"] == URL and record["views"] == 52
    assert record["account"] == "测试店" and not record["published_at"]
    assert "do-not-expose" not in str(record) and "uid1" not in str(record)
    observation(store, uid="uid2")
    (record,) = published_sources(store, USER)
    assert record["conflict"] and not record["account"] and record["views"] is None


def test_affirmative_receipts_only_and_normalize(store):
    receipt(store, status="failed")
    receipt(store, status="draft")
    receipt(store, owner="other")
    receipt(store, work_url="https://invalid.example/video/123456789")
    assert published_sources(store, USER) == []
    note = "https://www.xiaohongshu.com/discovery/item/65d0ab5a120000001100a29f?secret=drop"
    for i, state in enumerate(["draft", "confirmed_by_user"]):
        store.db.execute(
            "INSERT INTO manual_publish_plans VALUES (?,?,?)",
            (
                str(i),
                USER,
                json.dumps(
                    {
                        "targets": [
                            {
                                "platform": "xhs",
                                "work_link": note,
                                "state": state,
                                "confirmed_at": DAY,
                                "title": state,
                            }
                        ]
                    }
                ),
            ),
        )
    (record,) = published_sources(store, USER)
    assert (
        record["work"] == "https://www.xiaohongshu.com/explore/65d0ab5a120000001100a29f"
    )
    assert record["title"] == "confirmed_by_user"


@pytest.mark.parametrize("fields", [{"account_id": "b"}, {"work_id": "223456789"}])
def test_no_title_guess_on_conflict(store, fields):
    receipt(store)
    receipt(store, **fields)
    assert all(
        r["conflict"] or not r["project"] for r in published_sources(store, USER)
    )
    assert any(r["conflict"] for r in published_sources(store, USER))


def test_selected_version_is_frozen_before_project_changes(store):
    job = {
        "id": "v1",
        "version": 5,
        "business_number": "REF-001",
        "status": "succeeded",
        "replica_revision": 3,
        "replica": {
            "scenario": "viral",
            "selected_batch_id": "batch3",
            "draft": {"recipe": "viral_story"},
        },
    }
    add_media(
        store, "original", "reference-materials:v1:5", origin="reference_adaptation"
    )
    remember_handoff(store, USER, job, "original")
    job["replica_revision"] = 4
    job["replica"]["selected_batch_id"] = "batch4"
    remember_handoff(store, USER, job, "original")
    store.db.execute(
        "INSERT INTO ai_edit_projects VALUES (?,?,?)",
        ("edit1", USER, json.dumps({"source_media_job_id": "original"})),
    )
    add_media(store, "edit", output_metadata={"ai_edit_project_id": "edit1"})
    add_media(store, "copy", parent_job_id="edit")
    receipt(store)
    (record,) = published_sources(store, USER)
    assert (
        record["project"],
        record["recipe"],
        record["revision"],
        record["batch"],
    ) == ("REF-001", "viral_story", 3, "batch3")


def test_cycles_and_ambiguous_parents_are_not_followed(store):
    add_media(store, "copy", parent_job_id="edit")
    add_media(store, "edit", parent_job_id="copy")
    receipt(store)
    (record,) = published_sources(store, USER)
    assert record["conflict"] and not record["project"]
