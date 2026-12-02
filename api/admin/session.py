from http.cookies import SimpleCookie

from starlette.middleware.sessions import SessionMiddleware
from starlette.types import Message, Receive, Scope, Send


ADMIN_SESSION_MAX_AGE = 30 * 24 * 60 * 60
REMEMBER_ME_KEY = 'admin_remember_me'


class AdminSessionMiddleware(SessionMiddleware):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_session_cookie(message: Message) -> None:
            session = scope.get('session', {})
            if (
                message['type'] == 'http.response.start'
                and session
                and not session.get(REMEMBER_ME_KEY, False)
            ):
                # Keep Starlette's signing and cookie security flags. Only
                # non-remembered logins use a cookie without an expiry date.
                headers = []
                for name, value in message['headers']:
                    if name.lower() == b'set-cookie':
                        cookie = SimpleCookie()
                        cookie.load(value.decode('latin-1'))
                        morsel = cookie.get(self.session_cookie)
                        if morsel is not None:
                            morsel['max-age'] = ''
                            morsel['expires'] = ''
                            value = morsel.OutputString().encode('latin-1')
                    headers.append((name, value))
                message['headers'] = headers
            await send(message)

        await super().__call__(scope, receive, send_session_cookie)
