"""Private, pinned CLI deployment. Never runs the vendor's global installer."""
from pathlib import Path
import hashlib
import os
import threading
import time
import uuid
import zipfile
import httpx

from .codebuddy_install import CodeBuddyInstaller, NATIVE_RELEASES, MAX_ARCHIVE_BYTES, MAX_BINARY_BYTES, InstallError, _default_run, _version_from_output

VERSION = '2.178.1'
ARCHIVE = 'codebuddy-code_Windows_x86_64.zip'
SHA256 = '729f364a5d34dc187872adecd394c3712558a417a11eb9064fbe60bf232ec862'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class ManagedCodeBuddy:
    def __init__(self, root, downloader=None, runner=None):
        self.root = Path(root) / 'runtimes' / 'codebuddy' / VERSION
        self.download = downloader
        self.run = runner or _default_run
        self.lock = threading.Lock()

    def ensure(self, checkpoint, report):
        from .workdir import _hold_byte_lock
        if self.root.resolve() != self.root.absolute():
            raise InstallError('AI 助手目录不是独立的本机目录')
        with self.lock, _hold_byte_lock(self.root / 'prepare.lock'):
            checkpoint()
            self.root.mkdir(parents=True, exist_ok=True)
            if self.root.resolve() != self.root.absolute():
                raise InstallError('AI 助手目录不是独立的本机目录')
            binary = self.root / 'codebuddy.exe'
            receipt = self.root / 'binary.sha256'
            if binary.is_symlink() or receipt.is_symlink():
                raise InstallError('AI 助手文件位置异常，请恢复受管理的组件目录')
            if binary.is_file() and receipt.is_file() and digest(binary) == receipt.read_text().strip():
                return str(binary)
            archive = self.root / ARCHIVE
            if not archive.is_file() or digest(archive) != SHA256:
                report('downloading', '正在下载 AI 助手，无需配置程序路径…')
                temporary = self.root / 'download.part'
                url = f'{NATIVE_RELEASES}/download/{VERSION}/{ARCHIVE}'
                if self.download:
                    self.download(url, temporary, MAX_ARCHIVE_BYTES)
                else:
                    self._download(url, temporary, checkpoint, report)
                checkpoint()
                if digest(temporary) != SHA256:
                    temporary.unlink(missing_ok=True)
                    raise InstallError('AI 助手下载校验失败，请重试')
                os.replace(temporary, archive)
            report('installing', '正在配置 AI 助手…')
            staged = self.root / ('candidate-' + uuid.uuid4().hex + '.exe')
            try:
                with zipfile.ZipFile(archive) as package:
                    entries = [entry for entry in package.infolist() if entry.filename == 'codebuddy.exe']
                    if len(entries) != 1 or entries[0].file_size > MAX_BINARY_BYTES:
                        raise InstallError('AI 助手安装文件不完整')
                    with package.open(entries[0]) as source, staged.open('xb') as target:
                        while chunk := source.read(1024 * 1024):
                            checkpoint()
                            target.write(chunk)
                        target.flush()
                        os.fsync(target.fileno())
                checkpoint()
                report('verifying', '正在检查 AI 助手程序…')
                result = self.run([str(staged), '--version'], 30)
                if result.returncode or _version_from_output(result.stdout) != VERSION:
                    raise InstallError('AI 助手程序运行检查未通过')
                checkpoint()
                binary_hash = digest(staged)
                for attempt in range(25):
                    checkpoint()
                    try:
                        os.replace(staged, binary)
                        break
                    except PermissionError:
                        if attempt == 24:
                            raise InstallError('AI 助手文件暂时被占用，准备进度已保留') from None
                        time.sleep(.2)
                receipt.write_text(binary_hash, encoding='ascii')
                return str(binary)
            finally:
                try:
                    staged.unlink(missing_ok=True)
                except PermissionError:
                    pass  # Keep a locked candidate; never stop an unrelated process.

    def _download(self, url, path, checkpoint, report):
        CodeBuddyInstaller._check_url(url)
        if path.is_symlink():
            raise InstallError('下载暂存路径不可用')
        offset = path.stat().st_size if path.exists() else 0
        if offset >= MAX_ARCHIVE_BYTES:
            path.unlink()
            offset = 0
        headers = {'Accept-Encoding': 'identity'}
        if offset:
            headers['Range'] = f'bytes={offset}-'
        deadline = time.monotonic() + 300
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            with client.stream('GET', url, headers=headers) as response:
                if response.status_code not in (200, 206):
                    response.raise_for_status()
                    raise InstallError('组件下载响应异常')
                if response.status_code == 206:
                    if not response.headers.get('content-range', '').startswith(f'bytes {offset}-'):
                        raise InstallError('组件续传范围不匹配')
                else:
                    offset = 0
                total = offset + int(response.headers.get('content-length', '0'))
                if total > MAX_ARCHIVE_BYTES:
                    raise InstallError('组件下载超过大小限制')
                with path.open('ab' if offset else 'wb') as output:
                    last_report = 0
                    for chunk in response.iter_raw():
                        checkpoint()
                        if time.monotonic() > deadline:
                            raise TimeoutError('组件下载超时，进度已保留')
                        offset += len(chunk)
                        if offset > MAX_ARCHIVE_BYTES:
                            raise InstallError('组件下载超过大小限制')
                        output.write(chunk)
                        if time.monotonic() - last_report >= 1:
                            report('downloading', '正在下载 AI 助手，进度会自动保留…')
                            last_report = time.monotonic()
