"""Windows-user protection for persisted login sessions, including refresh tokens."""
import base64
import json

from .integrations import WindowsDpapiProtector


class SessionStorageError(Exception):
    def __init__(self, code, message):
        self.code, self.message, self.status = code, message, 503
        super().__init__(message)


class SessionDpapiProtector(WindowsDpapiProtector):
    entropy = b"super-ip-workbench/login-session/v1"


class SessionCodec:
    def __init__(self, protector=None):
        self.protector = protector

    def _protector(self):
        if self.protector is None:
            self.protector = SessionDpapiProtector()
        return self.protector

    def encode(self, value):
        try:
            if not isinstance(value, dict):
                raise ValueError("invalid session")
            plain = json.dumps(value, ensure_ascii=False).encode("utf-8")
            protected = self._protector().protect(plain)
            return json.dumps({"_superip_session": 1,
                               "protected": base64.b64encode(protected).decode("ascii")})
        except Exception:
            raise SessionStorageError("session_storage_failed",
                                      "无法安全保存本机登录凭据，请重试；原有资料与登录记录已保留。") from None

    def decode(self, raw):
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError("invalid session")
            if "_superip_session" not in value:
                return value, True
            if value["_superip_session"] != 1:
                raise ValueError("unsupported session format")
            payload = base64.b64decode(value["protected"], validate=True)
            session = json.loads(self._protector().unprotect(payload).decode("utf-8"))
            if not isinstance(session, dict):
                raise ValueError("invalid protected session")
            return session, False
        except Exception:
            raise SessionStorageError("session_secret_unavailable",
                                      "当前 Windows 用户无法读取保存的登录凭据。可重试，或清除本机登录后重新登录；已有资料会保留。") from None
