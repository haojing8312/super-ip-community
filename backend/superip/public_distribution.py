"""Byte-identical public replicas; versions and hashes remain manifest-owned."""
from urllib.parse import quote, urlsplit
import re
from .component_sources import DownloadSource

ORIGIN = "https://assets.community.invalid"
LEGACY = "https://community.invalid"

def sources(kind, sha256, filename, original):
    if kind not in {"components", "previews"} or not re.fullmatch(r"[a-f0-9]{64}", sha256):
        raise ValueError("Invalid public content identity")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,240}", filename):
        raise ValueError("Invalid public filename")
    parsed = urlsplit(original)
    if (parsed.scheme != "https" or parsed.netloc != "community.invalid"
            or parsed.query or parsed.fragment or parsed.path != f"/downloads/{kind}/{filename}"):
        raise ValueError("Invalid canonical public source")
    replica = f"{ORIGIN}/{kind}/{sha256}/{quote(filename, safe='-_.')}"
    return (DownloadSource("public-cos", "文件下载", replica, frozenset({urlsplit(ORIGIN).hostname})),
            DownloadSource("own", "备用下载", original, frozenset({"community.invalid"})))
