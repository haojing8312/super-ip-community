"""Signed, bounded webpage/data releases. No downloaded Python or native code."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import stat
import unicodedata
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .runtime_components import _safe_name
from .update_trust import PUBLIC_KEYS, canonical, version_tuple

ORIGIN = "https://community.invalid"
def channel_url(host_version):
    version_tuple(host_version)
    return ORIGIN + f"/downloads/feature-channels/standard-windows-x64-stable-{host_version}.json"


CHANNEL_URL = channel_url("1.2.0")
HOST_API = 1
MAX_METADATA = 2 * 1024 * 1024
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
MAX_FILE = 32 * 1024 * 1024
KINDS = {"web", "rewrite-policy"}
POLICY_SEMANTICS = "single-pass-rewrite-v1"


class FeatureError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def immutable_release_url(host_version, sequence, envelope_sha256):
    version_tuple(host_version)
    if type(sequence) is not int or not 1 <= sequence <= 2**53-1 or not re.fullmatch(r"[a-f0-9]{64}", envelope_sha256):
        raise ValueError("Invalid immutable feature release identity")
    return f"{ORIGIN}/downloads/feature-releases/{host_version}/{sequence}-{envelope_sha256}.json"


def candidate_identity(host_version, url):
    prefix = ORIGIN + f"/downloads/feature-releases/{host_version}/"
    match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]{0,15})-([a-f0-9]{64})\.json", url)
    if not match or int(match[1]) > 2**53-1:
        raise FeatureError("candidate_url_rejected", "候选功能包必须来自固定的已签名发布目录")
    return int(match[1]), match[2]


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_bytes(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate JSON member")
            value[key] = item
        return value
    if len(raw) > MAX_METADATA:
        raise FeatureError("metadata_too_large", "更新信息超过允许大小")
    return json.loads(raw, object_pairs_hook=unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Non-finite JSON")))


def safe_name(name):
    return (isinstance(name, str) and _safe_name(name) and len(name) <= 240
            and unicodedata.normalize("NFC", name) == name)


def checked_path(root, name):
    root = Path(root).absolute()
    if not safe_name(name):
        raise FeatureError("invalid_path", "更新文件路径无效")
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()):
        raise FeatureError("invalid_path", "更新文件超出允许目录")
    for parent in (path, *path.parents):
        if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
            raise FeatureError("linked_path", "更新目录包含链接")
    return path


def bundle_url(kind, sha):
    return f"{ORIGIN}/downloads/feature-bundles/{kind}-{sha}.zip"


def validate_bundle(kind, item):
    if not isinstance(item, dict) or set(item) != {"url", "sha256", "size", "files"}:
        raise ValueError("Invalid feature bundle fields")
    sha = item["sha256"]
    if (not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha)
            or item["url"] != bundle_url(kind, sha)
            or type(item["size"]) is not int or not 0 < item["size"] <= MAX_ARCHIVE
            or not isinstance(item["files"], dict) or not 1 <= len(item["files"]) <= 5000):
        raise ValueError("Invalid feature bundle identity")
    folded, total = set(), 0
    for name, spec in item["files"].items():
        if (not safe_name(name) or name.casefold() in folded or not isinstance(spec, dict)
                or set(spec) != {"size", "sha256"} or type(spec["size"]) is not int
                or not 0 <= spec["size"] <= MAX_FILE
                or not isinstance(spec["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", spec["sha256"])):
            raise ValueError("Invalid feature member")
        if kind == "web" and Path(name).suffix.lower() not in {
            ".html", ".js", ".mjs", ".css", ".json", ".svg", ".png", ".jpg", ".jpeg", ".webp",
            ".ico", ".woff", ".woff2", ".ttf", ".txt"}:
            raise ValueError("Unsupported webpage asset")
        total += spec["size"]
        folded.add(name.casefold())
    if total > MAX_EXPANDED:
        raise ValueError("Feature bundle expands beyond its limit")
    if kind == "web" and "index.html" not in item["files"]:
        raise ValueError("Webpage entry is missing")
    if kind == "rewrite-policy" and set(item["files"]) != {"rewrite.json"}:
        raise ValueError("Only a pure-data rewrite policy is supported")


def validate_envelope(envelope, host_version, *, tenant_id=0, keys=None, now=None, installed=False):
    """Expired installed content remains usable offline; new releases require freshness."""
    try:
        if not isinstance(envelope, dict) or set(envelope) != {"manifest", "key_id", "signature"}:
            raise ValueError("Invalid signed envelope")
        public = (PUBLIC_KEYS if keys is None else keys)[envelope["key_id"]]
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
            base64.b64decode(envelope["signature"], validate=True), canonical(envelope["manifest"]))
        manifest = envelope["manifest"]
        if (set(manifest) != {"schema", "purpose", "sequence", "channel", "target", "published_at",
                             "expires_at", "source_commit", "bundles"}
                or type(manifest["schema"]) is not int or manifest["schema"] != 1 or manifest["purpose"] != "superip-web-policy-release"
                or manifest["channel"] != "stable" or type(manifest["sequence"]) is not int
                or not 1 <= manifest["sequence"] <= 2**53 - 1
                or not isinstance(manifest["source_commit"], str)
                or not re.fullmatch(r"[a-f0-9]{40}", manifest["source_commit"])):
            raise ValueError("Invalid feature release identity")
        target = manifest["target"]
        if (set(target) != {"platform", "arch", "tenant_id", "host_api", "minimum_version", "maximum_version"}
                or target["platform"] != "windows" or target["arch"] != "x64"
                or type(target["tenant_id"]) is not int or target["tenant_id"] != tenant_id or tenant_id != 0
                or type(target["host_api"]) is not int or target["host_api"] != HOST_API
                or not version_tuple(target["minimum_version"]) <= version_tuple(host_version) < version_tuple(target["maximum_version"])):
            raise ValueError("Feature release requires a different host or tenant")
        published = datetime.fromisoformat(manifest["published_at"])
        expires = datetime.fromisoformat(manifest["expires_at"])
        instant = now or datetime.now(timezone.utc)
        if (published.tzinfo is None or expires.tzinfo is None or not timedelta(0) < expires - published <= timedelta(days=366)
                or (not installed and (published > instant + timedelta(minutes=5) or expires <= instant))):
            raise ValueError("Feature release validity period is invalid")
        if not isinstance(manifest["bundles"], dict) or set(manifest["bundles"]) != KINDS:
            raise ValueError("A complete webpage/policy pair is required")
        for kind, item in manifest["bundles"].items():
            validate_bundle(kind, item)
        return json.loads(canonical(manifest))
    except FeatureError:
        raise
    except Exception as error:
        raise FeatureError("feature_manifest_rejected", "功能更新未通过签名、适用版本或内容检查") from error


def validate_policy(raw):
    value = json_bytes(raw)
    if (not isinstance(value, dict) or set(value) != {"schema", "semantics", "revision", "prompt", "outline_prompt", "review_prompt"}
            or type(value["schema"]) is not int or value["schema"] != 1 or value["semantics"] not in (POLICY_SEMANTICS, "meaning-rewrite-v12")
            or not isinstance(value["revision"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value["revision"])
            or any(not isinstance(value[key], str) or len(value[key]) > 16000
                   for key in ("prompt", "outline_prompt", "review_prompt"))):
        raise FeatureError("policy_rejected", "改写策略格式或适用规则不兼容")
    if (not value["prompt"].strip()
            or (value["semantics"] == POLICY_SEMANTICS and (value["outline_prompt"] or value["review_prompt"]))
            or (value["semantics"] == "meaning-rewrite-v12" and any(not value[key].strip() for key in ("outline_prompt", "review_prompt")))):
        raise FeatureError("policy_rejected", "改写策略格式或适用规则不兼容")
    return value


def verify_tree(root, item):
    root = Path(root)
    if not root.is_dir() or root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        raise FeatureError("bundle_missing", "更新文件尚未准备完整")
    actual = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        checked_path(root, relative)
        if path.is_file():
            actual.add(relative)
    if actual != set(item["files"]):
        raise FeatureError("bundle_members_differ", "更新文件清单不一致")
    for name, spec in item["files"].items():
        path = checked_path(root, name)
        if path.stat().st_size != spec["size"] or digest(path) != spec["sha256"]:
            raise FeatureError("bundle_content_differ", "更新文件内容校验不一致")


def extract_bundle(archive, destination, kind, item):
    archive, destination = Path(archive), Path(destination)
    if archive.stat().st_size != item["size"] or digest(archive) != item["sha256"]:
        raise FeatureError("archive_content_differ", "功能包下载不完整或校验不一致")
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(archive) as package:
        entries = package.infolist()
        if len(entries) != len(item["files"]) or {entry.filename for entry in entries} != set(item["files"]):
            raise FeatureError("archive_members_differ", "功能包包含非预期文件")
        for entry in entries:
            expected = item["files"][entry.filename]
            if (entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1
                    or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                    or entry.file_size != expected["size"]):
                raise FeatureError("archive_member_invalid", "功能包成员格式不受支持")
            target = checked_path(destination, entry.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            hashed, count = hashlib.sha256(), 0
            with package.open(entry) as source, target.open("xb") as output:
                while block := source.read(1024 * 1024):
                    count += len(block)
                    if count > expected["size"]:
                        raise FeatureError("archive_size_exceeded", "功能包解压超出允许大小")
                    hashed.update(block)
                    output.write(block)
            if count != expected["size"] or hashed.hexdigest() != expected["sha256"]:
                raise FeatureError("member_content_differ", "功能包成员内容不一致")
    verify_tree(destination, item)
    if kind == "rewrite-policy":
        validate_policy((destination / "rewrite.json").read_bytes())
