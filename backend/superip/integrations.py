"""Per-user external service settings. Secrets never leave the local service."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import sys
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

import httpx


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class IntegrationError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


class SecretProtector(Protocol):
    def protect(self, value: bytes) -> bytes: ...
    def unprotect(self, value: bytes) -> bytes: ...


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


class WindowsDpapiProtector:
    """Bind credentials to the current Windows user through DPAPI."""

    entropy = b"super-ip-workbench/integration-settings/v1"

    def __init__(self):
        if sys.platform != "win32":
            self.crypt32 = self.kernel32 = None
            return
        self.crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        self.crypt32.CryptProtectData.restype = wintypes.BOOL
        self.crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
        ]
        self.crypt32.CryptUnprotectData.restype = wintypes.BOOL
        self.kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self.kernel32.LocalFree.restype = ctypes.c_void_p

    @staticmethod
    def _blob(value: bytes):
        buffer = ctypes.create_string_buffer(value)
        blob = _DataBlob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
        return blob, buffer

    def _require_windows(self):
        if not self.crypt32 or not self.kernel32:
            raise IntegrationError(
                "secret_storage_unavailable",
                "当前系统不支持 Windows 用户密钥保护，无法安全保存 API Key",
                409,
            )

    def protect(self, value: bytes) -> bytes:
        self._require_windows()
        source, source_buffer = self._blob(value)
        entropy, entropy_buffer = self._blob(self.entropy)
        output = _DataBlob()
        if not self.crypt32.CryptProtectData(
            ctypes.byref(source), "超级 IP 工作台", ctypes.byref(entropy),
            None, None, 0x1, ctypes.byref(output),
        ):
            raise IntegrationError("secret_storage_failed", "API Key 安全保存失败", 500)
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            self.kernel32.LocalFree(output.pbData)
            del source_buffer, entropy_buffer

    def unprotect(self, value: bytes) -> bytes:
        self._require_windows()
        source, source_buffer = self._blob(value)
        entropy, entropy_buffer = self._blob(self.entropy)
        output = _DataBlob()
        description = wintypes.LPWSTR()
        if not self.crypt32.CryptUnprotectData(
            ctypes.byref(source), ctypes.byref(description), ctypes.byref(entropy),
            None, None, 0x1, ctypes.byref(output),
        ):
            raise IntegrationError(
                "secret_unavailable",
                "API Key 无法由当前 Windows 用户解密，请重新配置",
                409,
            )
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            if description:
                self.kernel32.LocalFree(description)
            self.kernel32.LocalFree(output.pbData)
            del source_buffer, entropy_buffer


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    category: str
    category_label: str
    description: str
    credential_label: str
    signup_url: str
    help_url: str
    default_base_url: str
    base_urls: tuple[tuple[str, str], ...]


AITOEARN = Provider(
    id="aitoearn",
    name="AiToEarn",
    category="publishing",
    category_label="内容发布",
    description="连接你自己的 AiToEarn 账号，用于多平台账号授权、素材上传、发布任务与结果查询。",
    credential_label="API Key",
    signup_url="https://aitoearn.cn/",
    help_url="https://docs.aitoearn.cn/",
    default_base_url="https://aitoearn.cn/api",
    base_urls=(
        ("https://aitoearn.cn/api", "中国区 · aitoearn.cn"),
        ("https://aitoearn.ai/api", "国际区 · aitoearn.ai"),
    ),
)
PROVIDERS = {AITOEARN.id: AITOEARN}


def _provider(provider_id: str) -> Provider:
    provider = PROVIDERS.get(provider_id)
    if not provider:
        raise IntegrationError("integration_not_found", "连接器不存在", 404)
    return provider


def _base_url(provider: Provider, value: str | None) -> str:
    normalized = (value or provider.default_base_url).strip().rstrip("/")
    if normalized not in {item[0] for item in provider.base_urls}:
        raise IntegrationError("invalid_base_url", "请选择连接器支持的服务区域")
    return normalized


def _api_key(value: str | None, *, required: bool = True) -> str:
    normalized = (value or "").strip()
    if required and not normalized:
        raise IntegrationError("api_key_required", "请填写 API Key")
    if len(normalized) > 2048 or any(char in normalized for char in "\r\n\0"):
        raise IntegrationError("invalid_api_key", "API Key 格式无效")
    return normalized


class IntegrationManager:
    def __init__(self, store, *, protector: SecretProtector | None = None, transport=None, timeout=12.0):
        self.store = store
        self.protector = protector or WindowsDpapiProtector()
        self.client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        )

    def close(self):
        self.client.close()

    def _row(self, user_id: str, provider_id: str):
        row = self.store.one(
            "SELECT value FROM integration_config WHERE user_id=? AND provider=?",
            (user_id, provider_id),
        )
        return json.loads(row["value"]) if row else None

    def _write(self, user_id: str, provider_id: str, value: dict):
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO integration_config(user_id,provider,value) VALUES(?,?,?) "
                "ON CONFLICT(user_id,provider) DO UPDATE SET value=excluded.value",
                (user_id, provider_id, encoded),
            )

    def _write_if_generation(self, user_id: str, provider_id: str, previous: dict, value: dict) -> bool:
        """A slow connection test must not overwrite a newly saved or removed Key."""
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        with self.store.transaction() as db:
            row = db.execute("SELECT value FROM integration_config WHERE user_id=? AND provider=?",
                             (user_id, provider_id)).fetchone()
            if not row or self._generation(json.loads(row["value"])) != self._generation(previous):
                return False
            db.execute("UPDATE integration_config SET value=? WHERE user_id=? AND provider=?",
                       (encoded, user_id, provider_id))
        return True

    def _public(self, provider: Provider, row: dict | None):
        configured = bool(row and row.get("secret"))
        return {
            "id": provider.id,
            "name": provider.name,
            "category": provider.category,
            "category_label": provider.category_label,
            "description": provider.description,
            "credential_label": provider.credential_label,
            "signup_url": provider.signup_url,
            "help_url": provider.help_url,
            "default_base_url": provider.default_base_url,
            "base_urls": [{"value": value, "label": label} for value, label in provider.base_urls],
            "configured": configured,
            "masked_credential": f"•••• •••• •••• {row['hint']}" if configured else None,
            "base_url": row.get("base_url", provider.default_base_url) if row else provider.default_base_url,
            "status": row.get("status", "saved") if configured else "not_configured",
            "status_message": row.get("status_message", "已安全保存，尚未测试") if configured else "尚未配置",
            "last_tested_at": row.get("last_tested_at") if row else None,
            "updated_at": row.get("updated_at") if row else None,
        }

    def list(self, user_id: str):
        return {"items": [self._public(provider, self._row(user_id, provider.id)) for provider in PROVIDERS.values()]}

    def save(self, user_id: str, provider_id: str, api_key: str | None, base_url: str | None):
        provider = _provider(provider_id)
        previous = self._row(user_id, provider_id) or {}
        supplied = _api_key(api_key, required=False)
        if not supplied and not previous.get("secret"):
            raise IntegrationError("api_key_required", "请填写 API Key")
        normalized_url = _base_url(provider, base_url or previous.get("base_url"))
        try:
            existing_key = self._saved_key(previous) if previous.get("secret") else None
        except IntegrationError:
            # A replacement key must still be accepted when an old DPAPI blob is unreadable.
            if not supplied:
                raise
            existing_key = None
        key_changed = bool(supplied and supplied != existing_key)
        changed = key_changed or normalized_url != previous.get("base_url", provider.default_base_url)
        if key_changed:
            secret = base64.b64encode(self.protector.protect(supplied.encode("utf-8"))).decode("ascii")
            hint = supplied[-4:] if len(supplied) >= 4 else "••••"
        else:
            secret, hint = previous["secret"], previous["hint"]
        row = {
            "base_url": normalized_url,
            "secret": secret,
            "hint": hint,
            "status": "saved" if changed else previous.get("status", "saved"),
            "status_message": "已安全保存，尚未测试" if changed else previous.get("status_message", "已安全保存，尚未测试"),
            "last_tested_at": None if changed else previous.get("last_tested_at"),
            "generation": uuid.uuid4().hex if changed or not previous else self._generation(previous),
            "updated_at": now(),
        }
        self._write(user_id, provider_id, row)
        return self._public(provider, row)

    def remove(self, user_id: str, provider_id: str):
        _provider(provider_id)
        with self.store.transaction() as db:
            cursor = db.execute(
                "DELETE FROM integration_config WHERE user_id=? AND provider=?",
                (user_id, provider_id),
            )
        return {"removed": cursor.rowcount > 0}

    def _saved_key(self, row: dict | None):
        if not row or not row.get("secret"):
            raise IntegrationError("api_key_required", "请先填写或保存 API Key")
        try:
            encrypted = base64.b64decode(row["secret"], validate=True)
            return self.protector.unprotect(encrypted).decode("utf-8")
        except IntegrationError:
            raise
        except (ValueError, UnicodeDecodeError):
            raise IntegrationError("secret_unavailable", "API Key 无法解密，请重新配置", 409) from None

    @staticmethod
    def _generation(row: dict) -> str:
        """Stable generation for settings saved before this field existed."""
        value = row.get("generation")
        if isinstance(value, str) and value:
            return value
        encoded = f"{row.get('base_url', AITOEARN.default_base_url)}\0{row.get('secret', '')}"
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def publisher_credentials(self, user_id: str) -> dict[str, str]:
        """Internal-only publication credential snapshot; never serialize to API clients."""
        row = self._row(user_id, AITOEARN.id)
        if not row:
            raise IntegrationError("api_key_required", "请先配置 AiToEarn API Key", 409)
        return {
            "base_url": _base_url(AITOEARN, row.get("base_url")),
            "api_key": self._saved_key(row),
            "generation": self._generation(row),
        }

    def test(self, user_id: str, provider_id: str, api_key: str | None, base_url: str | None):
        provider = _provider(provider_id)
        previous = self._row(user_id, provider_id)
        supplied = _api_key(api_key, required=False)
        secret = supplied or self._saved_key(previous)
        normalized_url = _base_url(provider, base_url or (previous or {}).get("base_url"))
        tested_at = now()
        try:
            response = self.client.get(
                f"{normalized_url}/v2/channels/accounts",
                headers={"Accept": "application/json", "X-Api-Key": secret},
            )
            if response.status_code in (401, 403):
                raise IntegrationError("integration_auth_failed", "API Key 无效，或与中国区/国际区不匹配", 502)
            if not response.is_success:
                raise IntegrationError("integration_test_failed", f"AiToEarn 返回 HTTP {response.status_code}，请稍后重试", 502)
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if not isinstance(payload, dict) or type(payload.get("code")) is not int or payload["code"] != 0:
                raise IntegrationError("integration_test_failed", "AiToEarn 返回了无效的业务响应", 502)
            data = payload.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("list"), list) or type(data.get("total")) is not int:
                raise IntegrationError("integration_test_failed", "AiToEarn 账号列表格式无效", 502)
            items = data["list"]
            if data["total"] < 0 or len(items) != data["total"]:
                raise IntegrationError("integration_accounts_incomplete", "AiToEarn 账号列表未完整返回，请稍后重试", 502)
            count = len(items)
            message = f"连接成功，检测到 {count} 个已授权账号" if count else "连接成功，暂未检测到已授权平台账号"
        except IntegrationError as error:
            if previous and not supplied:
                failed = {**previous, "status": "failed", "status_message": error.message,
                          "last_tested_at": tested_at, "updated_at": now()}
                if not self._write_if_generation(user_id, provider_id, previous, failed):
                    raise IntegrationError("integration_changed", "连接配置已变化，请重新测试", 409) from None
            raise
        except httpx.TimeoutException:
            error = IntegrationError("integration_test_timeout", "连接测试超时，请稍后重试", 502)
            if previous and not supplied:
                failed = {**previous, "status": "failed", "status_message": error.message,
                          "last_tested_at": tested_at, "updated_at": now()}
                if not self._write_if_generation(user_id, provider_id, previous, failed):
                    raise IntegrationError("integration_changed", "连接配置已变化，请重新测试", 409) from None
            raise error from None
        except httpx.HTTPError:
            error = IntegrationError("integration_unavailable", "无法连接 AiToEarn，请检查网络和服务区域", 502)
            if previous and not supplied:
                failed = {**previous, "status": "failed", "status_message": error.message,
                          "last_tested_at": tested_at, "updated_at": now()}
                if not self._write_if_generation(user_id, provider_id, previous, failed):
                    raise IntegrationError("integration_changed", "连接配置已变化，请重新测试", 409) from None
            raise error from None
        if previous and not supplied:
            connected = {**previous, "base_url": normalized_url, "status": "connected",
                         "status_message": message, "last_tested_at": tested_at, "updated_at": now()}
            if not self._write_if_generation(user_id, provider_id, previous, connected):
                raise IntegrationError("integration_changed", "连接配置已变化，请重新测试", 409)
        return {"success": True, "status": "connected", "message": message,
                "account_count": count, "tested_at": tested_at}
