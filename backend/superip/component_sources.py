"""Resolve faster, byte-identical sources for the signed component manifest.

Mirror metadata is only a routing hint: the release's filename, size and SHA256
remain authoritative, and the downloader still verifies every complete file.
No mirror is allowed to choose a package version or add an install dependency.
"""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from functools import lru_cache
from html.parser import HTMLParser
import os
import re
import ssl
import threading
import time
from typing import Callable, Iterator
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx


OWN_HOST = "community.invalid"
MODEL_HOSTS = frozenset({"modelscope.cn", "www.modelscope.cn", "cdn-lfs-cn-1.modelscope.cn"})
# Dedicated public component objects only. Storage credentials stay on server.
REPLICA_HOSTS = frozenset({"mirror.community.invalid"})
PYTHON_ARCHIVE_NAME = "cpython-3.12.11+20251007-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
PYTHON_ARCHIVE_SHA256 = "d2877f74b01871c82d140a9eefe57b18185c7a84128727cbedcae45dc5c9e54f"
PYTHON_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"})
MIRRORS = (
    ("tencent", "腾讯镜像", "https://mirrors.cloud.tencent.com/pypi/"),
    ("tuna", "清华镜像", "https://pypi.tuna.tsinghua.edu.cn/"),
)
MODEL_REPOS = {
    "asr_model": "Systran/faster-whisper-small",
    "align_model": "iic/speech_timestamp_prediction-v1-16k-offline",
}
# These wheels were built for this release, so even an upstream wheel with the
# same version/name cannot substitute for its release SHA256.
LOCAL_BUILD_PACKAGES = frozenset({"antlr4-python3-runtime", "crcmod", "jieba", "oss2"})
PROBE_BYTES = 256 * 1024
SOURCE_SELECTION_SECONDS = 4.0
METADATA_SECONDS = 2.2
PROBE_SECONDS = 1.5
MAX_METADATA_BYTES = 8 * 1024 * 1024


@lru_cache(maxsize=8)
def _ssl_context(cafile: str | None, capath: str | None) -> ssl.SSLContext:
    # Clients cannot share connection pools across asyncio.run event loops,
    # but a read-only trust context can be reused for every file in a job.
    return ssl.create_default_context(cafile=cafile, capath=capath)


def _client_ssl_context(trust_env: bool) -> ssl.SSLContext:
    return _ssl_context(os.environ.get("SSL_CERT_FILE") if trust_env else None,
                        os.environ.get("SSL_CERT_DIR") if trust_env else None)


class SourcePolicyError(ValueError):
    """An address or redirect violated the narrowly scoped source policy."""


class SourceCancelled(Exception):
    """The user cancelled metadata resolution or a speed probe."""


class SourceDownloadTimeout(Exception):
    """The overall transfer deadline elapsed, even while data kept arriving."""


class SourceSlow(Exception):
    """A complete rolling window was too slow; retain partial bytes to switch."""

    def __init__(self, speed_bytes: float):
        self.speed_bytes = speed_bytes
        super().__init__("source_slow")


class _AsyncMockBridge(httpx.AsyncBaseTransport):
    """Adapt sync-only response streams from existing HTTPX fixture handlers."""

    def __init__(self, transport: httpx.MockTransport):
        self.transport = transport

    async def handle_async_request(self, request):
        response = await self.transport.handle_async_request(request)
        if isinstance(response.stream, httpx.SyncByteStream):
            original = response.stream

            class AsyncFixtureStream(httpx.AsyncByteStream):
                async def __aiter__(self):
                    for chunk in original:
                        yield chunk
                        await asyncio.sleep(0)

                async def aclose(self):
                    original.close()

            response.stream = AsyncFixtureStream()
        return response

    async def aclose(self):
        await self.transport.aclose()


class StreamDownloadSession:
    """Reuse direct/proxy HTTP connection pools for one setup-worker job.

    A dedicated Runner keeps every request on the same asyncio event loop.
    Individual transfers still cancel/close their responses independently;
    session exit closes every cached client and the event loop. Sessions must
    be entered and used on a single thread, just like the setup worker itself.
    """

    def __init__(self):
        self._runner: asyncio.Runner | None = None
        self._owner: int | None = None
        self._clients: dict[tuple, httpx.AsyncClient] = {}
        self._mock_bridges: dict[int, _AsyncMockBridge] = {}
        self._closed = False

    def __enter__(self):
        if self._runner is not None or self._closed:
            raise RuntimeError("download_session_already_entered")
        self._owner = threading.get_ident()
        self._runner = asyncio.Runner()
        self._runner.__enter__()
        return self

    def _check_owner(self):
        if self._runner is None or self._closed:
            raise RuntimeError("download_session_not_active")
        if self._owner != threading.get_ident():
            raise RuntimeError("download_session_thread_mismatch")

    def _mock_bridge(self, transport: httpx.MockTransport) -> _AsyncMockBridge:
        self._check_owner()
        key = id(transport)
        if key not in self._mock_bridges:
            self._mock_bridges[key] = _AsyncMockBridge(transport)
        return self._mock_bridges[key]

    def _client_for(self, client: httpx.Client, transport) -> httpx.AsyncClient:
        self._check_owner()
        timeout = client.timeout
        key = (client.trust_env, timeout.connect, timeout.read, timeout.write, timeout.pool, id(transport))
        if key not in self._clients:
            self._clients[key] = _new_async_client(client, transport)
        return self._clients[key]

    def run(self, coroutine):
        try:
            self._check_owner()
        except Exception:
            coroutine.close()
            raise
        return self._runner.run(coroutine)

    def __exit__(self, *_exc):
        self._check_owner()

        async def close_clients():
            await asyncio.gather(*(client.aclose() for client in self._clients.values()),
                                 return_exceptions=True)

        try:
            self._runner.run(close_clients())
        finally:
            self._runner.close()
            self._clients.clear()
            self._mock_bridges.clear()
            self._closed = True


def _new_async_client(client: httpx.Client, transport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=transport, timeout=client.timeout,
        verify=_client_ssl_context(client.trust_env) if transport is None else True,
        trust_env=client.trust_env, follow_redirects=False)


@asynccontextmanager
async def _download_client(client, transport, session):
    if session is not None:
        yield session._client_for(client, transport)
    else:
        async with _new_async_client(client, transport) as async_client:
            yield async_client


@dataclass(frozen=True)
class DownloadSource:
    source_id: str
    label: str
    url: str = field(repr=False)
    allowed_hosts: frozenset[str] = field(repr=False)
    speed_bytes: float | None = None
    fallback_reason: str | None = None

    def safe_info(self) -> dict:
        """Only non-secret fields may be saved in public/persistent job state."""
        return {"download_source_label": self.label,
                "download_source_host": urlsplit(self.url).hostname,
                "source_speed_bytes": self.speed_bytes,
                "download_fallback_reason": self.fallback_reason}


def _check_url(url: str, hosts: frozenset[str]) -> None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except (ValueError, TypeError) as exc:
        raise SourcePolicyError("source_address_invalid") from exc
    if (parsed.scheme != "https" or parsed.hostname not in hosts or
            parsed.username is not None or parsed.password is not None or
            port not in {None, 443} or parsed.fragment):
        raise SourcePolicyError("source_address_not_allowed")


@contextmanager
def open_stream(client: httpx.Client, source: DownloadSource, *,
                headers: dict | None = None) -> Iterator[httpx.Response]:
    """Open a stream with HTTPS/host validation before *every* redirect hop.

    A caller may reuse the same .part bytes between these sources because the
    resolver only admits files matching the manifest's fixed SHA256.
    """
    url = source.url
    clean_headers = {key: value for key, value in (headers or {}).items()
                     if key.lower() not in {"authorization", "cookie", "proxy-authorization", "host"}}
    for _ in range(5):
        _check_url(url, source.allowed_hosts)
        with client.stream("GET", url, headers=clean_headers, follow_redirects=False) as response:
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    raise SourcePolicyError("redirect_location_missing")
                url = urljoin(url, location)
                _check_url(url, source.allowed_hosts)
                continue
            yield response
            return
    raise SourcePolicyError("redirect_limit_exceeded")


def stream_download(client: httpx.Client, source: DownloadSource, *,
                    on_response: Callable[[httpx.Response], None],
                    on_chunk: Callable[[bytes], None], headers: dict | None = None,
                    deadline: float | None = None,
                    cancel_event: threading.Event | None = None,
                    slow_window_seconds: float | None = 30.0,
                    min_speed_bytes: float = 128 * 1024,
                    async_transport: httpx.AsyncBaseTransport | None = None,
                    session: StreamDownloadSession | None = None,
                    accept_encoding: str = 'identity') -> None:
    """Transfer with cancellable I/O and a deadline over headers *and* body.

    The two callbacks run synchronously on the setup worker thread. They retain
    ownership of response/Range validation, .part writes and progress state.
    ``deadline`` is an absolute time.monotonic() value. ``None`` for the slow
    window disables source switching (e.g. when using the final fallback).

    HTTPX socket timeouts reset whenever data arrives; asyncio cancellation of
    the active request applies an independent wall-clock limit and interrupts
    stalled or trickling reads. The sync client supplies the existing timeout
    and environment-proxy policy. Test transports may be injected without
    weakening production HTTPS checks or certificate verification.
    An optional per-job session keeps connections open between small files.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise SourceCancelled()
    if deadline is not None and time.monotonic() >= deadline:
        raise SourceDownloadTimeout()
    if slow_window_seconds is not None and slow_window_seconds <= 0:
        raise ValueError("slow_window_seconds must be positive")
    if accept_encoding not in {'identity', 'gzip'}:
        raise ValueError('Unsupported download encoding')
    # MockTransport implements both sync and async interfaces. Real network
    # transfers use AsyncHTTPTransport so cancellation reaches the live read.
    transport = async_transport
    if transport is None and isinstance(getattr(client, "_transport", None), httpx.MockTransport):
        transport = session._mock_bridge(client._transport) if session is not None else _AsyncMockBridge(client._transport)
    clean_headers = {key: value for key, value in (headers or {}).items()
                     if key.lower() not in {"authorization", "cookie", "proxy-authorization", "host"}}
    # Artifact/Range callers retain identity bytes. Metadata callers may opt
    # into gzip and must bound their decoded body in on_chunk.
    clean_headers["Accept-Encoding"] = accept_encoding

    async def transfer():
        transferred = 0
        samples: deque[tuple[float, int]] = deque()
        body_started: float | None = None

        async def work():
            nonlocal transferred, body_started
            async with _download_client(client, transport, session) as async_client:
                url = source.url
                for _ in range(5):
                    _check_url(url, source.allowed_hosts)
                    # All distribution endpoints are public. A retained pool
                    # must never carry server cookies into another request.
                    async_client.cookies.clear()
                    async with async_client.stream("GET", url, headers=clean_headers,
                                                   follow_redirects=False) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location:
                                raise SourcePolicyError("redirect_location_missing")
                            url = urljoin(url, location)
                            _check_url(url, source.allowed_hosts)
                            continue
                        on_response(response)
                        body_started = time.monotonic()
                        samples.append((body_started, 0))
                        # No large chunk_size: deliver available wire chunks
                        # promptly while the separate watcher can interrupt
                        # any currently blocked network read.
                        async for chunk in response.aiter_bytes():
                            if cancel_event is not None and cancel_event.is_set():
                                raise SourceCancelled()
                            if deadline is not None and time.monotonic() >= deadline:
                                raise SourceDownloadTimeout()
                            transferred += len(chunk)
                            on_chunk(chunk)
                        return
                raise SourcePolicyError("redirect_limit_exceeded")

        async def watch():
            while True:
                now = time.monotonic()
                if cancel_event is not None and cancel_event.is_set():
                    raise SourceCancelled()
                if deadline is not None and now >= deadline:
                    raise SourceDownloadTimeout()
                if body_started is not None and slow_window_seconds is not None:
                    cutoff = now - slow_window_seconds
                    # Keep the sample immediately before the window, so the
                    # measured period is at least a full stable window.
                    while len(samples) > 1 and samples[1][0] <= cutoff:
                        samples.popleft()
                    if now - body_started >= slow_window_seconds:
                        start, before = samples[0]
                        speed = (transferred - before) / max(.001, now - start)
                        if speed < min_speed_bytes:
                            raise SourceSlow(speed)
                    samples.append((now, transferred))
                await asyncio.sleep(.025)

        task = asyncio.create_task(work())
        watcher = asyncio.create_task(watch())
        try:
            done, _ = await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
            # Accepted cancellation/deadline takes precedence if both finish
            # on the same loop tick, before the caller verifies final bytes.
            if watcher in done:
                watcher.result()
            task.result()
        finally:
            task.cancel()
            watcher.cancel()
            await asyncio.gather(task, watcher, return_exceptions=True)

    if session is not None:
        session.run(transfer())
    else:
        asyncio.run(transfer())


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href" and value)


def _wheel_parts(item: dict) -> tuple[str, str, str] | None:
    name = item.get("path", "").removeprefix("wheels/")
    parts = name.split("-")
    if (item.get("kind") != "wheel" or not item.get("path", "").startswith("wheels/") or
            "/" in name or len(parts) < 5 or not name.endswith(".whl") or
            not re.fullmatch(r"[A-Za-z0-9_.+\-]+", name)):
        return None
    return re.sub(r"[-_.]+", "-", parts[0]).lower(), parts[1], name


class ComponentSourceResolver:
    """Per-job metadata cache and source preference, with bounded auto probing.

    The synchronous API runs async network operations only in the setup worker
    thread. asyncio.wait_for applies a wall-clock deadline to DNS, headers,
    trickling response bodies and probes; per-socket HTTP timeouts alone do not.
    A failed source is excluded for the remainder of this job. The caller may
    try the next candidate immediately without throwing away its partial file.
    """

    def __init__(self, component_base_url: str, *, transport=None, replicas=()):
        _check_url(component_base_url, frozenset({OWN_HOST}))
        if (not urlsplit(component_base_url).path.startswith("/components/speech/") or
                not component_base_url.endswith("/") or urlsplit(component_base_url).query):
            raise SourcePolicyError("component_base_invalid")
        self.base_url = component_base_url
        self.replicas = []
        if not isinstance(replicas, (list, tuple)) or len(replicas) > 4:
            raise SourcePolicyError("replica_list_invalid")
        for replica in replicas:
            if not isinstance(replica, dict):
                raise SourcePolicyError("replica_invalid")
            base = replica.get("base_url", "")
            _check_url(base, REPLICA_HOSTS)
            if (urlsplit(base).path != urlsplit(component_base_url).path or urlsplit(base).query
                    or not isinstance(replica.get("id"), str)
                    or not re.fullmatch(r"[a-z0-9-]{1,40}", replica.get("id", ""))
                    or replica["id"] in {"own", "modelscope", "pypi", "tuna", "tencent"}
                    or any(row["id"] == replica["id"] for row in self.replicas)):
                raise SourcePolicyError("replica_invalid")
            self.replicas.append({"id": replica["id"], "base_url": base})
        self.transport = transport
        # Async clients are scoped to each event loop; reuse their immutable
        # trust context so dozens of wheel lookups do not reload CA stores.
        self._tls = _client_ssl_context(False) if transport is None else True
        self._metadata: dict[tuple, object] = {}
        self._preferred: dict[str, str] = {}
        self._speeds: dict[str, float] = {}
        self._failed: set[str] = set()

    def mark_failed(self, source: DownloadSource) -> None:
        if source.source_id != "own":
            self._failed.add(source.source_id)

    def own_source(self, item: dict, *, reason: str | None = None) -> DownloadSource:
        name = item.get("path", "")
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_./+\-]+", name) or
                any(part in {"", ".", ".."} for part in name.split("/"))):
            raise SourcePolicyError("component_path_invalid")
        return DownloadSource("own", "组件服务器", self.base_url + name,
                              frozenset({OWN_HOST}), fallback_reason=reason)

    def fallback_sources(self, item: dict, *, reason=None) -> list[DownloadSource]:
        own = self.own_source(item, reason=reason)
        return [own, *(DownloadSource(replica["id"], "备用下载", replica["base_url"] + quote(item["path"], safe="/-_."),
                     frozenset({urlsplit(replica["base_url"]).hostname}), fallback_reason=reason)
                     for replica in self.replicas if replica["id"] not in self._failed)]

    def source_candidates(self, item: dict, *, deadline: float | None = None,
                          cancel_event: threading.Event | None = None) -> list[DownloadSource]:
        """Return public sources first, then owned server/storage replicas.

        ``deadline`` is an absolute time.monotonic() value, not an HTTP timeout.
        Metadata/probe work is additionally capped at four seconds per file.
        """
        if cancel_event is not None and cancel_event.is_set():
            raise SourceCancelled()
        own = self.own_source(item)
        if (not isinstance(item.get("sha256"), str) or
                not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]) or
                type(item.get("size")) is not int or item["size"] <= 0):
            return self.fallback_sources(item, reason="mirror_metadata_unavailable")
        parts = _wheel_parts(item)
        if (item.get("kind") == "python" and item.get("path") == "python/" + PYTHON_ARCHIVE_NAME
                and item["sha256"] == PYTHON_ARCHIVE_SHA256 and "python-official" not in self._failed):
            official = DownloadSource("python-official", "Python 下载",
                "https://github.com/astral-sh/python-build-standalone/releases/download/20251007/" +
                quote(PYTHON_ARCHIVE_NAME, safe="-_."), PYTHON_HOSTS)
            return [official, *self.fallback_sources(item)]
        if parts and parts[0] in LOCAL_BUILD_PACKAGES:
            return self.fallback_sources(item)
        if not parts and item.get("kind") not in MODEL_REPOS:
            return self.fallback_sources(item)
        end = min(deadline or float("inf"), time.monotonic() + SOURCE_SELECTION_SECONDS)
        if end <= time.monotonic():
            return self.fallback_sources(item, reason="source_selection_timeout")
        try:
            sources = asyncio.run(self._guarded_resolve(item, parts, end, cancel_event))
        except (TimeoutError, httpx.HTTPError, SourcePolicyError, ValueError):
            sources = []
        reason = "source_failed" if self._failed else "mirror_metadata_unavailable"
        sources = [source for source in sources if source.source_id not in self._failed]
        return sources + self.fallback_sources(item, reason=reason if not sources else None)

    async def _guarded_resolve(self, item, parts, end, cancel_event):
        async def watch_cancel():
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise SourceCancelled()
                await asyncio.sleep(.025)

        work = asyncio.create_task(self._resolve(item, parts, end))
        watcher = asyncio.create_task(watch_cancel())
        try:
            done, _ = await asyncio.wait({work, watcher}, timeout=max(0, end - time.monotonic()),
                                         return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                return watcher.result()
            if work in done:
                return work.result()
            raise TimeoutError()
        finally:
            work.cancel()
            watcher.cancel()
            await asyncio.gather(work, watcher, return_exceptions=True)

    async def _read(self, client, url: str, hosts: frozenset[str], *, limit: int) -> bytes:
        for _ in range(5):
            _check_url(url, hosts)
            async with client.stream("GET", url, follow_redirects=False,
                                     headers={"Accept-Encoding": "identity"}) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    url = urljoin(url, response.headers.get("location", ""))
                    _check_url(url, hosts)
                    continue
                response.raise_for_status()
                chunks, received = [], 0
                async for chunk in response.aiter_bytes():
                    received += len(chunk)
                    if received > limit:
                        raise SourcePolicyError("metadata_too_large")
                    chunks.append(chunk)
                return b"".join(chunks)
        raise SourcePolicyError("redirect_limit_exceeded")

    async def _cached(self, client, key, url, hosts):
        if key not in self._metadata:
            try:
                self._metadata[key] = await asyncio.wait_for(
                    self._read(client, url, hosts, limit=MAX_METADATA_BYTES), METADATA_SECONDS)
            except (TimeoutError, httpx.HTTPError, SourcePolicyError):
                self._metadata[key] = None
        return self._metadata[key]

    async def _mirror_wheel(self, client, item, parts, mirror):
        source_id, label, base = mirror
        if source_id in self._failed:
            return None
        package, _, filename = parts
        host = urlsplit(base).hostname
        index_url = base + "simple/" + package + "/"
        raw = await self._cached(client, (source_id, package), index_url, frozenset({host}))
        if not isinstance(raw, bytes):
            return None
        parser = _Links()
        parser.feed(raw.decode("utf-8", errors="replace"))
        for link in parser.links:
            url = urljoin(index_url, link)
            parsed = urlsplit(url)
            if unquote(parsed.path.rsplit("/", 1)[-1]) != filename:
                continue
            if parse_qs(parsed.fragment).get("sha256") != [item["sha256"]]:
                continue
            prefix = urlsplit(base).path + "packages/"
            relative = unquote(parsed.path).removeprefix(prefix)
            # A simple index is not permission to fetch arbitrary URLs.
            if (parsed.query or not parsed.path.startswith(prefix) or
                    not re.fullmatch(r"[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/" + re.escape(filename), relative)):
                continue
            clean = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            try:
                _check_url(clean, frozenset({host}))
            except SourcePolicyError:
                continue
            return DownloadSource(source_id, label, clean, frozenset({host}))
        return None

    async def _official_wheel(self, client, item, parts):
        if "pypi" in self._failed:
            return None
        import json
        package, version, filename = parts
        url = f"https://pypi.org/pypi/{quote(package)}/{quote(version)}/json"
        raw = await self._cached(client, ("pypi", package, version), url, frozenset({"pypi.org"}))
        if not isinstance(raw, bytes):
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
        files = data.get("urls") if isinstance(data, dict) else None
        if not isinstance(files, list):
            return None
        for file in files:
            if (not isinstance(file, dict) or file.get("filename") != filename or
                    file.get("size") != item["size"] or
                    not isinstance(file.get("digests"), dict) or
                    file["digests"].get("sha256") != item["sha256"]):
                continue
            candidate = file.get("url", "")
            try:
                _check_url(candidate, frozenset({"files.pythonhosted.org"}))
            except SourcePolicyError:
                continue
            path = urlsplit(candidate).path
            if not re.fullmatch(r"/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/" + re.escape(filename), unquote(path)):
                continue
            return DownloadSource("pypi", "PyPI 官方", candidate, frozenset({"files.pythonhosted.org"}))
        return None

    async def _model_source(self, client, item):
        import json
        if "modelscope" in self._failed:
            return None
        repo = MODEL_REPOS[item["kind"]]
        filename = item["path"].split("/", 1)[1]
        url = f"https://modelscope.cn/api/v1/models/{repo}/repo/files?Revision=master&Recursive=true"
        raw = await self._cached(client, ("modelscope", repo), url, MODEL_HOSTS)
        if not isinstance(raw, bytes):
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or data.get("Code") != 200:
            return None
        payload = data.get("Data")
        if not isinstance(payload, dict) or not isinstance(payload.get("Files"), list):
            return None
        for file in payload["Files"]:
            if (not isinstance(file, dict) or file.get("Path") != filename or
                    file.get("Size") != item["size"] or file.get("Sha256") != item["sha256"] or
                    not re.fullmatch(r"[a-f0-9]{40}", str(file.get("Revision", "")))):
                continue
            query = urlencode({"Revision": file["Revision"], "FilePath": filename})
            return DownloadSource("modelscope", "ModelScope 魔搭", f"https://modelscope.cn/api/v1/models/{repo}/repo?{query}",
                                  MODEL_HOSTS)
        return None

    async def _probe(self, client, source, size):
        started, received, url = time.monotonic(), 0, source.url
        try:
            async with asyncio.timeout(PROBE_SECONDS):
                for _ in range(5):
                    _check_url(url, source.allowed_hosts)
                    async with client.stream("GET", url, follow_redirects=False,
                        headers={"Range": f"bytes=0-{min(PROBE_BYTES, size) - 1}",
                                 "Accept-Encoding": "identity"}) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            url = urljoin(url, response.headers.get("location", ""))
                            _check_url(url, source.allowed_hosts)
                            continue
                        if response.status_code != 206 or not re.fullmatch(
                                rf"bytes 0-{min(PROBE_BYTES, size) - 1}/{size}", response.headers.get("content-range", "")):
                            return None
                        async for chunk in response.aiter_raw():
                            received += len(chunk)
                            if received >= min(PROBE_BYTES, size):
                                return replace(source, speed_bytes=received / max(.001, time.monotonic() - started))
                        return None
        except (TimeoutError, httpx.HTTPError, SourcePolicyError):
            return None
        return None

    async def _resolve(self, item, parts, end):
        async with httpx.AsyncClient(transport=self.transport, trust_env=False, verify=self._tls,
                                     timeout=httpx.Timeout(2.0), follow_redirects=False) as client:
            if not parts:
                model = await self._model_source(client, item)
                return [model] if model else []
            results = await asyncio.gather(*(self._mirror_wheel(client, item, parts, mirror) for mirror in MIRRORS),
                                          self._official_wheel(client, item, parts), return_exceptions=True)
            sources = [result for result in results if isinstance(result, DownloadSource)]
            mirrors = [source for source in sources if source.source_id != "pypi"]
            if ("wheel" not in self._preferred and mirrors and item["size"] >= PROBE_BYTES and
                    end - time.monotonic() > .15):
                measured = await asyncio.gather(*(self._probe(client, source, item["size"]) for source in mirrors))
                good = [source for source in measured if source is not None]
                if good:
                    chosen = max(good, key=lambda source: source.speed_bytes)
                    self._preferred["wheel"] = chosen.source_id
                    self._speeds.update({source.source_id: source.speed_bytes for source in good})
            preferred = self._preferred.get("wheel")
            rank = {preferred: 0} if preferred else {}
            rank.update({key: rank.get(key, index + 1) for index, (key, _, _) in enumerate(MIRRORS)})
            rank["pypi"] = 4
            sources.sort(key=lambda source: rank.get(source.source_id, 5))
            return [replace(source, speed_bytes=self._speeds.get(source.source_id),
                            fallback_reason="source_failed" if self._failed else None) for source in sources]
