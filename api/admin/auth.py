import hashlib
import hmac

from starlette.requests import Request
from starlette_admin.auth import AdminUser, AuthProvider, LoginFailed

from api.admin.session import REMEMBER_ME_KEY
from core.config import Settings


class AdminAuthProvider(AuthProvider):
    def __init__(self, config: Settings) -> None:
        super().__init__()
        self.username = config.admin_username
        self._username_digest = hashlib.sha256(self.username.encode()).digest()
        self._password_digest = hashlib.sha256(
            config.admin_password.get_secret_value().encode(),
        ).digest()
        # Bind sessions to the credentials so changing the password revokes them.
        self._session_token = hmac.new(
            config.admin_session_secret.get_secret_value().encode(),
            self._username_digest + self._password_digest,
            hashlib.sha256,
        ).hexdigest()

    async def login(
        self,
        username: str,
        password: str,
        remember_me: bool,
        request: Request,
    ) -> None:
        username_matches = hmac.compare_digest(
            hashlib.sha256(username.encode()).digest(), self._username_digest,
        )
        password_matches = hmac.compare_digest(
            hashlib.sha256(password.encode()).digest(), self._password_digest,
        )
        if not (username_matches and password_matches):
            raise LoginFailed('Неверный логин или пароль')
        request.session.clear()
        request.session['admin_token'] = self._session_token
        request.session[REMEMBER_ME_KEY] = remember_me

    async def authenticate(self, request: Request) -> AdminUser | None:
        token = request.session.get('admin_token')
        if isinstance(token, str) and hmac.compare_digest(
            token.encode(), self._session_token.encode(),
        ):
            return AdminUser(username=self.username)
        return None

    async def logout(self, request: Request) -> None:
        request.session.clear()
