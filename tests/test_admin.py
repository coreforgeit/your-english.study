import unittest
from unittest.mock import patch
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import JSON, MetaData, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.admin import Admin, setup_admin
from api.admin.views import ReadOnlyAdminView
from core.config import settings
from db.models import (
    LanguageLevel, TranslationAnswerError, TranslationText, TranslationTopic,
    User, WordEn,
)
from db.models.base import Base
from enums import AnswerLanguage, TranslationErrorType


class AdminTest(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            'sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        # Keep PostgreSQL metadata unchanged; only the isolated SQLite schema
        # uses JSON in place of JSONB.
        test_metadata = MetaData()
        for table in Base.metadata.sorted_tables:
            copied_table = table.to_metadata(test_metadata)
            for column in copied_table.columns:
                if isinstance(column.type, JSONB):
                    column.type = JSON()
        test_metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        with self.sessions() as session:
            session.add_all([
                User(id=42, full_name='Test Learner', username='learner'),
                User(id=43, full_name='Another User', username=None),
            ])
            session.commit()
        self.config = settings.model_copy(update={
            'admin_username': 'administrator',
            'admin_password': SecretStr('test-password'),
            'admin_session_secret': SecretStr('test-session-secret-' * 3),
            'debug': False,
        })
        self.client = self.make_client()

    def make_client(self) -> TestClient:
        app = FastAPI()

        def create_admin(*args, **kwargs):
            self.admin = Admin(*args, **kwargs)
            return self.admin

        with (
            patch('api.admin.async_session_factory', self.sessions),
            patch('api.admin.Admin', side_effect=create_admin),
        ):
            setup_admin(app, self.config)
        client = TestClient(app, base_url='https://testserver', follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def post(self, path: str, data: dict[str, str]):
        return self.client.post(path, data={
            **data,
            'csrftoken': self.client.cookies['starlette_admin_csrftoken'],
        })

    def login(self):
        self.assertEqual(self.client.get('/admin/login').status_code, 200)
        return self.post('/admin/login', {
            'username': 'administrator', 'password': 'test-password',
        })

    def test_anonymous_requests_require_browser_login(self) -> None:
        for path in ('/admin/', '/admin/user/list', '/admin/user/detail?pk=42'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 303)
                self.assertIn('/admin/login?', response.headers['location'])
                self.assertNotIn('Test Learner', response.text)

    def test_wrong_credentials_do_not_grant_access(self) -> None:
        self.client.get('/admin/login')
        for username, password in (
            ('administrator', 'wrong'), ('wrong', 'test-password'), ('юзер', 'пароль'),
        ):
            with self.subTest(username=username):
                response = self.post('/admin/login', {
                    'username': username, 'password': password,
                })
                self.assertEqual(response.status_code, 400)
                self.assertNotIn('ep_admin_session', self.client.cookies)

    def test_login_cookie_and_users_search(self) -> None:
        response = self.login()
        self.assertEqual(response.status_code, 303)
        cookie = response.headers['set-cookie'].lower()
        for attribute in ('ep_admin_session=', 'httponly', 'secure', 'path=/admin', 'max-age=3600'):
            self.assertIn(attribute, cookie)
        self.assertNotIn('test-password', cookie)
        response = self.client.get('/admin/user/list?q=learner')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Test Learner', response.text)
        self.assertNotIn('Another User', response.text)
        self.assertEqual(self.client.get('/admin/user/detail?pk=42').status_code, 200)

    def test_edit_saves_only_profile_fields(self) -> None:
        self.login()
        self.assertEqual(self.client.get('/admin/user/edit?pk=42').status_code, 200)
        response = self.post('/admin/user/edit?pk=42', {
            'full_name': 'Updated Name', 'username': 'updated', 'id': '99',
            'created_at': '2000-01-01',
        })
        self.assertEqual(response.status_code, 303)
        with self.sessions() as session:
            user = session.get(User, 42)
            self.assertEqual(user.full_name, 'Updated Name')
            self.assertEqual(user.username, 'updated')
            self.assertNotEqual(user.created_at.year, 2000)
            self.assertIsNone(session.get(User, 99))

    def test_invalid_edit_does_not_change_user(self) -> None:
        self.login()
        for full_name, username in ((' ', 'learner'), ('x' * 256, 'learner'), ('Valid', 'x' * 256)):
            response = self.post('/admin/user/edit?pk=42', {
                'full_name': full_name, 'username': username,
            })
            self.assertEqual(response.status_code, 422)
        with self.sessions() as session:
            self.assertEqual(session.get(User, 42).full_name, 'Test Learner')

    def test_csrf_is_required_for_login_and_edit(self) -> None:
        self.client.get('/admin/login')
        response = self.client.post('/admin/login', data={
            'username': 'administrator', 'password': 'test-password',
        })
        self.assertEqual(response.status_code, 403)
        self.login()
        self.assertEqual(self.client.post('/admin/user/edit?pk=42', data={
            'full_name': 'Changed',
        }).status_code, 403)

    def test_create_delete_and_import_are_denied(self) -> None:
        self.login()
        self.assertEqual(self.client.get('/admin/user/create').status_code, 403)
        response = self.client.post('/admin/_api/user/row-action',
            params={'name': 'delete', 'pk': '42'},
            headers={'X-CSRFToken': self.client.cookies['starlette_admin_csrftoken']},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('Forbidden', response.text)
        response = self.post('/admin/_api/user/import', {})
        self.assertEqual(response.status_code, 403)
        with self.sessions() as session:
            self.assertIsNotNone(session.get(User, 42))

    def test_logout_and_tampered_cookie_revoke_access(self) -> None:
        self.login()
        self.assertEqual(self.post('/admin/logout', {}).status_code, 303)
        self.assertEqual(self.client.get('/admin/user/list').status_code, 303)
        self.client.cookies.clear()
        self.client.cookies.set('ep_admin_session', 'forged-cookie')
        self.assertEqual(self.client.get('/admin/user/list').status_code, 303)

    def test_password_change_invalidates_existing_session(self) -> None:
        self.login()
        self.config.admin_password = SecretStr('changed-password')
        other_client = self.make_client()
        other_client.cookies.update(self.client.cookies)
        self.assertEqual(other_client.get('/admin/user/list').status_code, 303)

    def test_admin_is_always_mounted(self) -> None:
        self.assertEqual(self.client.get('/admin/login').status_code, 200)

    def test_all_models_have_working_list_pages(self) -> None:
        self.assertEqual(
            {view.model for view in self.admin._model_views},
            {mapper.class_ for mapper in Base.registry.mappers},
        )
        self.login()
        response = self.client.get('/admin/')
        self.assertEqual(response.status_code, 200)
        for view in self.admin._model_views:
            with self.subTest(model=view.model.__name__):
                self.assertIn(view.menu_label, response.text)
                self.assertEqual(
                    self.client.get(f'/admin/{view.key}/list').status_code, 200,
                )

    def test_new_tables_require_login_and_deny_writes(self) -> None:
        views = [view for view in self.admin._model_views if isinstance(view, ReadOnlyAdminView)]
        for view in views:
            with self.subTest(model=view.model.__name__, authenticated=False):
                response = self.client.get(f'/admin/{view.key}/list')
                self.assertEqual(response.status_code, 303)
                self.assertIn('/admin/login?', response.headers['location'])
        self.login()
        for view in views:
            with self.subTest(model=view.model.__name__, authenticated=True):
                for page in ('create', 'edit?pk=42'):
                    self.assertEqual(
                        self.client.get(f'/admin/{view.key}/{page}').status_code, 403,
                    )
                    self.assertEqual(
                        self.post(f'/admin/{view.key}/{page}', {}).status_code, 403,
                    )
                self.assertEqual(
                    self.post(f'/admin/_api/{view.key}/import', {}).status_code, 403,
                )
                response = self.post(
                    f'/admin/_api/{view.key}/row-action?name=delete&pk=42', {},
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn('Forbidden', response.text)

    def test_enum_json_and_uuid_records_render_and_export(self) -> None:
        answer_id = UUID('abcdefab-0000-0000-0000-000000000042')
        with self.sessions() as session:
            session.add_all([
                LanguageLevel(id=1, name='A1', grade=1),
                TranslationTopic(id=1, name='Daily life'),
                WordEn(id=1, word='example'),
                TranslationText(
                    id=1, text='A sample text', hints=[{'word': 'example'}],
                    level_id=1, topic_id=1, language=AnswerLanguage.EN,
                ),
                TranslationAnswerError(
                    id=1, user_id=42, text_id=1, answer_id=answer_id, error_index=0,
                    original='a error', corrected='an error', comment='Article',
                    error_type=TranslationErrorType.ARTICLES,
                ),
            ])
            session.commit()
        self.login()
        for model, expected_text in (
            (WordEn, 'example'), (TranslationText, 'A sample text'),
            (TranslationAnswerError, str(answer_id)),
        ):
            view = next(view for view in self.admin._model_views if view.model is model)
            with self.subTest(model=model.__name__):
                response = self.client.get(f'/admin/{view.key}/list?q=1')
                self.assertEqual(response.status_code, 200)
                response = self.client.get(f'/admin/{view.key}/detail?pk=1')
                self.assertEqual(response.status_code, 200)
                self.assertIn(expected_text, response.text)
                response = self.post(
                    f'/admin/_api/{view.key}/action?name=export',
                    {'format': 'json', 'scope': 'page'},
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(expected_text, response.text)

    def test_debug_allows_http_cookie_with_valid_signature(self) -> None:
        self.config.debug = True
        self.client = self.make_client()
        self.client.base_url = 'http://testserver'
        response = self.login()
        self.assertEqual(response.status_code, 303)
        self.assertNotIn('; secure', response.headers['set-cookie'].lower())
        self.assertEqual(self.client.get('/admin/user/list').status_code, 200)
        self.client.cookies.clear()
        self.client.cookies.set('ep_admin_session', 'forged-cookie')
        self.assertEqual(self.client.get('/admin/user/list').status_code, 303)

    def test_without_debug_http_does_not_send_session_cookie(self) -> None:
        self.client.base_url = 'http://testserver'
        response = self.login()
        self.assertEqual(response.status_code, 303)
        self.assertIn('; secure', response.headers['set-cookie'].lower())
        response = self.client.get('/admin/user/list')
        self.assertEqual(response.status_code, 303)
        self.assertIn('/admin/login?', response.headers['location'])

    def test_admin_rejects_incomplete_configuration(self) -> None:
        for name, value in (
            ('admin_username', ''), ('admin_password', SecretStr('')),
            ('admin_session_secret', SecretStr('short')),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                setup_admin(FastAPI(), self.config.model_copy(update={name: value}))
