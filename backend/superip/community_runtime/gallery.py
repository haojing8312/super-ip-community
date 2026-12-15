"""Local counterpart to AvatarStylePreparation and the two personal image libraries."""

import io
import json
import hashlib
import uuid
from pathlib import Path
from functools import lru_cache

from PIL import Image, ImageOps
import httpx
from ..cloud_media import CloudMediaError
from .generation_catalog import MODELS


@lru_cache(maxsize=1)
def policy():
    rules = json.loads(Path(__file__).with_name("portrait.json").read_text(encoding="utf8"))
    return {int(k.rsplit(".", 1)[1]): v for k, v in rules.items()}


def invalid():
    return CloudMediaError("style_changed", "服装或场景版本已变化，请刷新并重新选择。", 409)


class Gallery:
    def __init__(self, service):
        self.service = service
        self.root = service.output_dir / "gallery"
        self.root.mkdir(exist_ok=True)
        with service._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS gallery(owner TEXT,kind TEXT,id TEXT,request TEXT,value TEXT,
                    PRIMARY KEY(owner,kind,id), UNIQUE(owner,kind,request));
                CREATE TABLE IF NOT EXISTS gallery_revisions(owner TEXT,kind TEXT,revision INTEGER,
                    PRIMARY KEY(owner,kind));
            """)

    def _save(self, raw, mime):
        sha = hashlib.sha256(raw).hexdigest()
        path = self.root / sha
        if not path.exists():
            temp = self.root / uuid.uuid4().hex
            temp.write_bytes(raw)
            temp.replace(path)
        return {"sha256": sha, "fileId": sha, "size": len(raw), "mime": mime}

    def request(self, user, method, path, **kwargs):
        self.service._headers(user)
        prefix = "/api/v1/avatar-style/"
        assert path.startswith(prefix)
        area, *parts = path[len(prefix) :].split("/")
        category = {"backgrounds": "scenes", "outfits": "outfits", "catalog": "catalog"}.get(area)
        if not category:
            raise invalid()
        with self.service._db(write=method != "GET") as db:
            rows = [
                json.loads(row[0])
                for row in db.execute("SELECT value FROM gallery WHERE owner=? AND kind=?", (user, category))
            ]
            if method == "GET":
                if parts:
                    if len(parts) != 2 or parts[0] != "files":
                        raise invalid()
                    for row in rows:
                        for k in ("thumbnail", "reference"):
                            desc = row[k]
                            if parts[1] == desc["fileId"]:
                                return httpx.Response(
                                    200,
                                    content=(self.root / desc["sha256"]).read_bytes(),
                                    headers={"Content-Type": desc["mime"]},
                                )
                    raise invalid()
                rev = db.execute(
                    "SELECT revision FROM gallery_revisions WHERE owner=? AND kind=?", (user, category)
                ).fetchone()
                data = dict(
                    schemaVersion=1,
                    revision=rev[0] if rev else 1,
                    tenantId="0",
                    industries=[],
                    scenes=[],
                    outfits=[],
                    recommendations=[],
                    allowPersonalBackgrounds=True,
                    portraitPolicyVersion=2,
                )
                if category != "catalog":
                    data[category] = rows
                return httpx.Response(200, json=data)
            if category == "catalog":
                raise invalid()
            if method == "POST":
                form = kwargs["data"]
                _, stream, mime = kwargs["files"]["file"]
                raw = stream.read()
                ref = self._save(raw, mime)
                prior = db.execute(
                    "SELECT value FROM gallery WHERE owner=? AND kind=? AND request=?",
                    (user, category, form["requestId"]),
                ).fetchone()
                if prior:
                    obj = json.loads(prior[0])
                    if (
                        obj["reference"] != ref
                        or obj["name"] != form["name"]
                        or obj["aspectRatios"] != [form["aspectRatio"]]
                    ):
                        raise invalid()
                    return httpx.Response(200, json=obj)
                with Image.open(io.BytesIO(raw)) as im:
                    pic = ImageOps.exif_transpose(im).convert("RGB")
                    pic.thumbnail((512, 512))
                    out = io.BytesIO()
                    pic.save(out, "JPEG", quality=88)
                row = {
                    "id": uuid.uuid4().hex,
                    "revision": 1,
                    "name": form["name"],
                    "enabled": True,
                    "reference": ref,
                    "thumbnail": self._save(out.getvalue(), "image/jpeg"),
                    "aspectRatios": [form["aspectRatio"]],
                }
                db.execute(
                    "INSERT INTO gallery VALUES(?,?,?,?,?)",
                    (user, category, row["id"], form["requestId"], json.dumps(row)),
                )
            else:
                row = next((r for r in rows if r["id"] == parts[0]), None)
                if not row or str(row["revision"]) != kwargs["headers"]["If-Match"]:
                    raise invalid()
                if method == "PATCH":
                    row.update(name=kwargs["json"]["name"], revision=row["revision"] + 1)
                    db.execute(
                        "UPDATE gallery SET value=? WHERE owner=? AND kind=? AND id=?",
                        (json.dumps(row), user, category, row["id"]),
                    )
                elif method == "DELETE":
                    db.execute(
                        "DELETE FROM gallery WHERE owner=? AND kind=? AND id=?", (user, category, row["id"])
                    )
                else:
                    raise invalid()
            db.execute(
                "INSERT INTO gallery_revisions VALUES(?,?,2) ON CONFLICT(owner,kind) DO UPDATE SET revision=revision+1",
                (user, category),
            )
            return httpx.Response(200, json=row)

    def scene(self, user, source, instruction, aspect, request, style):
        style = style or {}
        p = policy()
        lines = [p[1]]
        refs = [{"slot": "imageUrls", "assetId": source}]
        if style.get("gender"):
            lines.append(p[2] + str(style["gender"]) + p[3])
        for kind, key, used, absent in [
            ("outfits", "personalOutfit", 4, 6),
            ("scenes", "personalScene", 5, 7),
        ]:
            if not style.get(key + "Id"):
                lines.append(p[absent])
                continue
            with self.service._db() as db:
                rec = db.execute(
                    "SELECT value FROM gallery WHERE owner=? AND kind=? AND id=?",
                    (user, kind, style[key + "Id"]),
                ).fetchone()
            if not rec:
                raise invalid()
            row = json.loads(rec[0])
            if row["revision"] != style.get(key + "Revision") or aspect not in row["aspectRatios"]:
                raise invalid()
            ref = row["reference"]
            asset = self.service.register_asset(
                user, row["id"], self.root / ref["sha256"], "image", row["name"]
            )
            if asset["sha256"] != ref["sha256"]:
                raise invalid()
            refs.append({"slot": "imageUrls", "assetId": asset["id"]})
            lines.append(f"参考图{len(refs)}" + p[used])
        lines.append(aspect + p[11])
        if style.get("targetPose"):
            sit = style["targetPose"] == "seated"
            lines.extend(
                [
                    p[12],
                    (
                        "保持原照片的" + p[13 if sit else 14]
                        if style.get("poseMode") == "preserve"
                        else p[15] + p[16 if sit else 17]
                    ),
                    p[18 if sit else 19],
                ]
            )
        else:
            lines.append(p[20])
        if instruction:
            lines.append(p[21] + instruction)
        model = self.service.portrait_model()
        if model not in MODELS:
            raise invalid()
        return self.service.generation_quote(
            user, model, {"prompt": "".join(lines), "aspectRatio": aspect}, refs, request
        )
