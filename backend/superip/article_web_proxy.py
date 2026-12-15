"""Network policy for the isolated article-reading WebView."""
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import selectors
import socket
import threading
import time
from urllib.parse import urlsplit

from .article_content import public_url
from .article_download import public_addresses


def public_socket(host, port):
    for address in public_addresses(host, port):
        try:
            return socket.create_connection((address, port), timeout=8)
        except OSError:
            continue
    raise OSError('Public website unavailable')


class ArticleProxyHandler(BaseHTTPRequestHandler):
    timeout = 12
    protocol_version = 'HTTP/1.0'
    rbufsize = 0

    def log_message(self, *_):
        pass  # Article URLs may contain expiring tokens.

    def do_CONNECT(self):
        try:
            url = urlsplit(public_url('https://' + self.path))
            if url.path != '/' or url.query or url.port != 443:
                raise ValueError('Invalid HTTPS authority')
            upstream = public_socket(url.hostname, 443)
        except (OSError, ValueError):
            self.send_error(403)
            return
        with upstream, selectors.DefaultSelector() as selector:
            self.send_response_only(200, 'Connection established')
            self.end_headers()
            selector.register(self.connection, selectors.EVENT_READ, upstream)
            selector.register(upstream, selectors.EVENT_READ, self.connection)
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline and not self.server.stopping.is_set():
                for key, _ in selector.select(timeout=1):
                    try:
                        data = key.fileobj.recv(64 * 1024)
                        if not data:
                            return
                        key.data.sendall(data)
                    except OSError:
                        return

    def do_GET(self):
        try:
            url = urlsplit(public_url(self.path))
            if url.scheme != 'http' or url.port not in (None, 80):
                raise ValueError('Invalid HTTP target')
            upstream = HTTPConnection(url.hostname, 80, timeout=8)
            upstream.sock = public_socket(url.hostname, 80)
        except (OSError, ValueError):
            self.send_error(403)
            return
        try:
            # Ordinary HTTP pages are read without forwarding stored credentials.
            upstream.request('GET', url.path + ('?' + url.query if url.query else ''),
                             headers={'User-Agent': self.headers.get('User-Agent', 'Mozilla/5.0'),
                                      'Accept': self.headers.get('Accept', '*/*'), 'Connection': 'close'})
            response = upstream.getresponse()
            self.send_response_only(response.status)
            for name in ('Content-Type', 'Content-Encoding', 'Location', 'Cache-Control'):
                if (value := response.getheader(name)) is not None:
                    self.send_header(name, value)
            self.end_headers()
            remaining = 128 * 1024 * 1024
            deadline = time.monotonic() + 90
            while remaining and time.monotonic() < deadline and not self.server.stopping.is_set():
                data = response.read1(min(remaining, 64 * 1024))
                if not data:
                    break
                remaining -= len(data)
                self.wfile.write(data)
        except (OSError, HTTPException):
            pass
        finally:
            upstream.close()


class ArticleProxy(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), ArticleProxyHandler)
        self.stopping = threading.Event()
        self.slots = threading.BoundedSemaphore(32)
        threading.Thread(target=self.serve_forever, kwargs={'poll_interval': .2},
                         daemon=True, name='article-web-proxy').start()

    def process_request(self, request, address):
        if self.slots.acquire(blocking=False):
            try:
                super().process_request(request, address)
            except BaseException:
                self.slots.release()
                raise
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def close(self):
        self.stopping.set()
        self.shutdown()
        self.server_close()

    def browser_arguments(self):
        return (f'--proxy-server=http://127.0.0.1:{self.server_port} --proxy-bypass-list=<-loopback> '
                '--host-resolver-rules="MAP * ~NOTFOUND, EXCLUDE 127.0.0.1" --disable-quic '
                '--force-webrtc-ip-handling-policy=disable_non_proxied_udp')
