import unittest
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import JSON, MetaData, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.exc import SQLAlchemyError
from taskiq.exceptions import SendTaskError
from uvicorn import Config
import yaml

from api.admin import Admin, setup_admin
from api.admin.views import RecordAdminView
from core.config import settings
from db.models import (
    AnswerError, LanguageLevel, LearnedWord, TranslationAnswerError, TranslationText,
    TranslationTextView, TranslationTopic, TranslationErrorCategory, TranslationErrorHint,
    TextModelUsage, User, UserSession, UserSettings,
    WordEn, WordEnSynonym, WordRepetitionAnswer, WordRu,
)
from db.models.base import Base
from enums import AnswerLanguage, LearnedWordStatus, TranslationErrorType, WordStatus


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

    def login(self, *, remember_me: bool = False):
        self.assertEqual(self.client.get('/admin/login').status_code, 200)
        data = {
            'username': 'administrator', 'password': 'test-password',
        }
        if remember_me:
            data['remember_me'] = 'on'
        return self.post('/admin/login', data)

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
        for attribute in ('ep_admin_session=', 'httponly', 'secure', 'path=/admin'):
            self.assertIn(attribute, cookie)
        self.assertNotIn('max-age=', cookie)
        self.assertNotIn('test-password', cookie)
        response = self.client.get('/admin/user/list?q=learner')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Test Learner', response.text)
        self.assertNotIn('Another User', response.text)
        self.assertEqual(self.client.get('/admin/user/detail?pk=42').status_code, 200)

    def test_remember_me_persists_cookie_for_30_days_and_survives_browser_restart(self) -> None:
        response = self.login(remember_me=True)
        self.assertEqual(response.status_code, 303)
        cookie = response.headers['set-cookie'].lower()
        for attribute in ('max-age=2592000', 'httponly', 'secure', 'samesite=lax', 'path=/admin'):
            self.assertIn(attribute, cookie)
        self.client.cookies.jar.clear_session_cookies()
        reopened = self.make_client()
        reopened.cookies.update(self.client.cookies)
        self.assertEqual(reopened.get('/admin/user/list').status_code, 200)

    def test_login_without_remember_me_ends_when_browser_session_cookies_are_cleared(self) -> None:
        response = self.login()
        cookie = response.headers['set-cookie'].lower()
        self.assertNotIn('max-age=', cookie)
        self.assertNotIn('expires=', cookie)
        # A later response must not turn the login into a persistent cookie.
        self.client.get('/admin/user/list')
        self.client.cookies.jar.clear_session_cookies()
        reopened = self.make_client()
        reopened.cookies.update(self.client.cookies)
        self.assertEqual(reopened.get('/admin/user/list').status_code, 303)

    def test_remembered_session_is_accepted_after_29_days_and_expires_after_30(self) -> None:
        issued_at = int(time.time())
        with patch('itsdangerous.timed.TimestampSigner.get_timestamp', return_value=issued_at):
            self.login(remember_me=True)
        original_cookies = dict(self.client.cookies)
        for days, expected_status in ((29, 200), (31, 303)):
            with self.subTest(days=days):
                reopened = self.make_client()
                reopened.cookies.update(original_cookies)
                with patch('itsdangerous.timed.TimestampSigner.get_timestamp', return_value=issued_at + days * 86400):
                    self.assertEqual(reopened.get('/admin/user/list').status_code, expected_status)

    def test_logout_clears_remembered_session(self) -> None:
        self.login(remember_me=True)
        response = self.post('/admin/logout', {})
        self.assertEqual(response.status_code, 303)
        self.assertIn('expires=thu, 01 jan 1970', response.headers['set-cookie'].lower())
        self.assertNotIn('ep_admin_session', self.client.cookies)
        self.assertEqual(self.client.get('/admin/user/list').status_code, 303)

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

    def test_create_and_import_are_denied(self) -> None:
        self.login()
        self.assertEqual(self.client.get('/admin/user/create').status_code, 403)
        response = self.post('/admin/_api/user/import', {})
        self.assertEqual(response.status_code, 403)
        with self.sessions() as session:
            self.assertIsNotNone(session.get(User, 42))

    def test_delete_actions_are_visible_in_all_tables(self) -> None:
        self.seed_reference_records()
        self.login()
        for view in self.admin._model_views:
            with self.subTest(model=view.model.__name__):
                response = self.client.get(f'/admin/{view.key}/list')
                self.assertEqual(response.status_code, 200)
                self.assertIn('data-sa-name="delete"', response.text)
        response = self.client.get('/admin/word-en/detail?pk=100')
        self.assertIn('data-sa-name="delete"', response.text)

    def test_delete_word_cascades_to_related_records(self) -> None:
        self.seed_reference_records()
        with self.engine.connect() as connection:
            connection.exec_driver_sql('PRAGMA foreign_keys=ON')
        self.login()
        response = self.post('/admin/_api/word-en/row-action?name=delete&pk=100', {})
        self.assertEqual(response.status_code, 200)
        with self.sessions() as session:
            self.assertIsNone(session.get(WordEn, 100))
            for model in (WordRu, WordEnSynonym, LearnedWord, AnswerError, WordRepetitionAnswer):
                with self.subTest(model=model.__name__):
                    self.assertEqual(session.query(model).count(), 0)
            self.assertIsNotNone(session.get(WordEn, 200))
            self.assertIsNotNone(session.get(User, 42))

    def test_delete_user_cascades_to_related_records(self) -> None:
        self.seed_reference_records()
        with self.engine.connect() as connection:
            connection.exec_driver_sql('PRAGMA foreign_keys=ON')
        self.login()
        response = self.post('/admin/_api/user/row-action?name=delete&pk=42', {})
        self.assertEqual(response.status_code, 200)
        with self.sessions() as session:
            self.assertIsNone(session.get(User, 42))
            self.assertIsNone(session.get(UserSettings, 1))
            for model in (
                UserSession, LearnedWord, AnswerError, WordRepetitionAnswer,
                TranslationTextView, TranslationAnswerError,
            ):
                with self.subTest(model=model.__name__):
                    self.assertEqual(session.query(model).count(), 0)
            self.assertIsNotNone(session.get(User, 43))
            self.assertIsNotNone(session.get(UserSettings, 2))
            self.assertIsNotNone(session.get(WordEn, 100))

    def test_bulk_delete_removes_only_selected_rows(self) -> None:
        with self.sessions() as session:
            session.add_all([WordEn(id=100, word='one'), WordEn(id=200, word='two'),
                             WordEn(id=300, word='three')])
            session.commit()
        self.login()
        response = self.post('/admin/_api/word-en/action?name=delete&pks=100&pks=200', {})
        self.assertEqual(response.status_code, 200)
        with self.sessions() as session:
            self.assertIsNone(session.get(WordEn, 100))
            self.assertIsNone(session.get(WordEn, 200))
            self.assertIsNotNone(session.get(WordEn, 300))

    def test_delete_requires_login_and_csrf(self) -> None:
        self.client.get('/admin/login')
        paths = (
            '/admin/_api/user/row-action?name=delete&pk=42',
            '/admin/_api/user/action?name=delete&pks=42',
        )
        for path in paths:
            with self.subTest(path=path, authenticated=False):
                self.assertEqual(self.post(path, {}).status_code, 303)
        self.login()
        for path in paths:
            with self.subTest(path=path, authenticated=True):
                self.assertEqual(self.client.post(path).status_code, 403)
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

    def test_new_tables_require_login_and_deny_create_and_import(self) -> None:
        views = [view for view in self.admin._model_views if isinstance(view, RecordAdminView)]
        for view in views:
            with self.subTest(model=view.model.__name__, authenticated=False):
                response = self.client.get(f'/admin/{view.key}/list')
                self.assertEqual(response.status_code, 303)
                self.assertIn('/admin/login?', response.headers['location'])
        self.login()
        for view in views:
            with self.subTest(model=view.model.__name__, authenticated=True):
                for page in ('create',):
                    self.assertEqual(
                        self.client.get(f'/admin/{view.key}/{page}').status_code, 403,
                    )
                    self.assertEqual(
                        self.post(f'/admin/{view.key}/{page}', {}).status_code, 403,
                    )
                self.assertEqual(
                    self.post(f'/admin/_api/{view.key}/import', {}).status_code, 403,
                )

    def test_all_tables_have_edit_forms(self) -> None:
        self.seed_reference_records()
        with self.sessions() as session:
            session.add(TextModelUsage(
                id=1, model='test', scenario='word_review', input_tokens=1,
                output_tokens=1, total_tokens=2, cost_usd=0,
            ))
            session.commit()
        self.login()
        for view in self.admin._model_views:
            with self.subTest(model=view.model.__name__):
                with self.sessions() as session:
                    pk = session.query(view.model).first().id
                response = self.client.get(f'/admin/{view.key}/edit?pk={pk}')
                self.assertEqual(response.status_code, 200)
                for field in ('id', 'created_at', 'updated_at'):
                    self.assertNotIn(f'name="{field}"', response.text)
                response = self.client.get(f'/admin/{view.key}/list')
                self.assertIn('data-sa-name="edit"', response.text)

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_full_word_edit_saves_fields_and_preserves_id_and_created_at(self, enqueue) -> None:
        self.seed_reference_records()
        with self.sessions() as session:
            created_at = session.get(WordEn, 100).created_at
        self.login()
        response = self.post('/admin/word-en/edit?pk=100', {
            'word': 'horse', 'pronunciation': 'hors', 'part_of_speech': 'noun',
            'country': 'both', 'source': 'admin', 'status': 'manual_review',
            'is_reviewed': 'on', 'language_level': '1',
            'id': '999', 'created_at': '2000-01-01T00:00:00',
            'updated_at': '2000-01-01T00:00:00',
        })
        self.assertEqual(response.status_code, 303)
        with self.sessions() as session:
            word = session.get(WordEn, 100)
            self.assertEqual(word.word, 'horse')
            self.assertEqual(word.pronunciation, 'hors')
            self.assertEqual(word.level_id, 1)
            self.assertEqual(word.status, WordStatus.MANUAL_REVIEW)
            self.assertTrue(word.is_reviewed)
            self.assertEqual(word.created_at, created_at)
            self.assertNotEqual(word.updated_at.year, 2000)
            self.assertIsNone(session.get(WordEn, 999))
        enqueue.assert_not_awaited()

    def test_learned_word_full_edit_saves_status_and_relations(self) -> None:
        self.seed_reference_records()
        self.login()
        response = self.post('/admin/learned-word/edit?pk=1', {
            'user': '43', 'word': '200', 'session_id': 'changed-session',
            'review_count': '3', 'status': 'learned',
        })
        self.assertEqual(response.status_code, 303)
        with self.sessions() as session:
            record = session.get(LearnedWord, 1)
            self.assertEqual((record.user_id, record.word_id), (43, 200))
            self.assertEqual(record.review_count, 3)
            self.assertEqual(record.status, LearnedWordStatus.LEARNED)
            self.assertEqual(record.session_id, 'changed-session')

    def test_edit_persists_view_only_foreign_keys(self) -> None:
        self.seed_reference_records()
        self.login()
        for key, model, data in (
            ('word-repetition-answer', WordRepetitionAnswer, {
                'user': '43', 'word': '200', 'session_id': 'test-session',
                'is_correct': 'on', 'word_status': 'familiar',
            }),
            ('translation-text-view', TranslationTextView, {'user': '43', 'text': '2'}),
            ('translation-answer-error', TranslationAnswerError, {
                'user': '43', 'text': '2', 'error_index': '0',
                'answer_id': 'abcdefab-0000-0000-0000-000000000042',
                'original': 'a error', 'corrected': 'an error',
                'comment': 'Updated', 'error_category': '1',
            }),
        ):
            with self.subTest(model=model.__name__):
                response = self.post(f'/admin/{key}/edit?pk=1', data)
                self.assertEqual(response.status_code, 303)
                with self.sessions() as session:
                    record = session.get(model, 1)
                    self.assertEqual(record.user_id, 43)
                    if model is WordRepetitionAnswer:
                        self.assertEqual(record.word_id, 200)
                    else:
                        self.assertEqual(record.text_id, 2)

    def test_edit_saves_json_and_clears_optional_reference(self) -> None:
        self.seed_reference_records()
        self.login()
        response = self.post('/admin/translation-text/edit?pk=1', {
            'text': 'Updated text', 'hints': '[{"word": "updated"}]',
            'language_level': '2', 'topic': '', 'language': 'en',
        })
        self.assertEqual(response.status_code, 303)
        with self.sessions() as session:
            record = session.get(TranslationText, 1)
            self.assertEqual(record.text, 'Updated text')
            self.assertEqual(record.hints, [{'word': 'updated'}])
            self.assertEqual(record.level_id, 2)
            self.assertIsNone(record.topic_id)

    def test_edit_rejects_invalid_uuid(self) -> None:
        self.seed_reference_records()
        self.login()
        response = self.post('/admin/translation-answer-error/edit?pk=1', {
            'user': '42', 'text': '1', 'answer_id': 'invalid', 'error_index': '0',
            'original': 'a error', 'corrected': 'an error', 'comment': 'changed',
            'error_type': TranslationErrorType.ARTICLES.value,
        })
        self.assertEqual(response.status_code, 422)
        with self.sessions() as session:
            record = session.get(TranslationAnswerError, 1)
            self.assertEqual(record.answer_id, UUID('abcdefab-0000-0000-0000-000000000042'))
            self.assertEqual(record.comment, 'Article')

    def test_edit_rejects_invalid_and_missing_references(self) -> None:
        self.seed_reference_records()
        self.login()
        for word_id in ('99999', ''):
            with self.subTest(word_id=word_id):
                response = self.post('/admin/word-ru/edit?pk=1', {
                    'word': 'changed', 'word_en': word_id,
                })
                self.assertEqual(response.status_code, 422)
        with self.sessions() as session:
            record = session.get(WordRu, 1)
            self.assertEqual(record.word, 'зебра')
            self.assertEqual(record.word_en_id, 100)

    def test_full_edit_requires_login_and_csrf(self) -> None:
        self.seed_reference_records()
        self.client.get('/admin/login')
        path = '/admin/word-ru/edit?pk=1'
        self.assertEqual(self.client.get(path).status_code, 303)
        self.assertEqual(self.post(path, {'word': 'changed', 'word_en': '200'}).status_code, 303)
        self.login()
        self.assertEqual(self.client.post(path, data={'word': 'changed'}).status_code, 403)
        with self.sessions() as session:
            self.assertEqual(session.get(WordRu, 1).word, 'зебра')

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

    def test_linked_words_display_search_sort_and_export_as_text(self) -> None:
        with self.sessions() as session:
            session.add_all([
                WordEn(id=100, word='zebra'),
                WordEn(id=200, word='apple'),
                LearnedWord(id=1, user_id=42, word_id=100, session_id='test-session'),
                LearnedWord(id=2, user_id=42, word_id=200, session_id='test-session'),
                WordRu(id=1, word_en_id=100, word='зебра'),
                WordRu(id=2, word_en_id=200, word='яблоко'),
            ])
            session.commit()
        self.login()
        for key, relation in (('learned-word', 'word'), ('word-ru', 'word_en')):
            with self.subTest(key=key):
                response = self.client.get(f'/admin/{key}/list?sort={relation}__asc')
                self.assertEqual(response.status_code, 200)
                self.assertLess(response.text.index('>apple</a>'), response.text.index('>zebra</a>'))
                self.assertIn('/admin/word-en/detail?pk=200', response.text)
                response = self.client.get(f'/admin/{key}/list?q=apple')
                self.assertEqual(response.status_code, 200)
                self.assertIn('>apple</a>', response.text)
                self.assertNotIn('>zebra</a>', response.text)
                response = self.client.get(f'/admin/{key}/detail?pk=2')
                self.assertEqual(response.status_code, 200)
                self.assertIn('apple', response.text)
                for export_format in ('json', 'csv'):
                    response = self.post(
                        f'/admin/_api/{key}/action?name=export',
                        {'format': export_format, 'scope': 'page'},
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertIn('apple', response.text)
                    self.assertIn('zebra', response.text)

    def test_without_debug_http_does_not_send_session_cookie(self) -> None:
        self.client.base_url = 'http://testserver'
        response = self.login()
        self.assertEqual(response.status_code, 303)
        self.assertIn('; secure', response.headers['set-cookie'].lower())
        response = self.client.get('/admin/user/list')
        self.assertEqual(response.status_code, 303)
        self.assertIn('/admin/login?', response.headers['location'])

    def seed_reference_records(self) -> None:
        with self.sessions() as session:
            session.add_all([
                LanguageLevel(id=1, name='A1', grade=1),
                LanguageLevel(id=2, name='B1', grade=3),
                TranslationTopic(id=1, name='Daily life'),
                TranslationErrorCategory(
                    id=1, code='G01', name='Артикли', description='употребление артиклей',
                ),
                TranslationErrorHint(id=1, error_type_id=1, hint='Артикли a / an', order=1),
                WordEn(id=100, word='zebra', level_id=2),
                WordEn(id=200, word='apple', level_id=1),
                WordEn(id=300, word='unknown-level'),
                WordRu(id=1, word_en_id=100, word='зебра'),
                WordEnSynonym(id=1, word_en_id=100, synonym_word_en_id=200),
                WordEnSynonym(id=2, word_en_id=200, synonym_word_en_id=100),
                UserSettings(id=1, user_id=42, selected_language_level_id=1, system_language_level_id=2),
                UserSettings(id=2, user_id=43, selected_language_level_id=2, system_language_level_id=1),
                UserSession(id=1, user_id=42, session_id='test-session'),
                LearnedWord(id=1, user_id=42, word_id=100, session_id='test-session'),
                WordRepetitionAnswer(id=1, user_id=42, word_id=100, session_id='test-session', is_correct=True),
                AnswerError(
                    id=1, user_id=42, word_id=100, answer_type='text',
                    answer_language='en', user_answer='wrong', correct_answer='zebra',
                    is_correct=False,
                ),
                TranslationText(
                    id=1, text='A sample text', hints=[], level_id=1, topic_id=1,
                    language=AnswerLanguage.EN,
                ),
                TranslationText(
                    id=2, text='Legacy text', hints=[], level_id=2,
                    language=AnswerLanguage.EN,
                ),
                TranslationTextView(id=1, user_id=42, text_id=1),
                TranslationAnswerError(
                    id=1, user_id=42, text_id=1,
                    answer_id=UUID('abcdefab-0000-0000-0000-000000000042'),
                    error_index=0, original='a error', corrected='an error',
                    comment='Article', error_type=TranslationErrorType.ARTICLES,
                ),
            ])
            session.commit()

    def test_all_foreign_keys_are_replaced_by_related_fields(self) -> None:
        for view in self.admin._model_views:
            field_names = {field.name for field in view.fields}
            for column in view.model.__table__.columns:
                if column.foreign_keys:
                    with self.subTest(model=view.model.__name__, column=column.key):
                        self.assertNotIn(column.key, field_names)
                        self.assertTrue(any(
                            column in relation.local_columns and name in field_names
                            for name, relation in view.references.items()
                        ))

    def test_all_reference_labels_links_search_and_exports(self) -> None:
        self.seed_reference_records()
        user = ('Test Learner (@learner)', 'user', 42)
        word = ('zebra', 'word-en', 100)
        text = ('A sample text', 'translation-text', 1)
        expected = {
            'user-settings': {
                'user': user, 'selected_language_level': ('A1', 'language-level', 1),
                'system_language_level': ('B1', 'language-level', 2),
            },
            'user-session': {'user': user},
            'word-en': {'language_level': ('B1', 'language-level', 2)},
            'word-ru': {'word_en': word},
            'word-en-synonym': {'word_en': word, 'synonym_word_en': ('apple', 'word-en', 200)},
            'learned-word': {'user': user, 'word': word},
            'word-repetition-answer': {'user': user, 'word': word},
            'answer-error': {'user': user, 'word': word},
            'translation-text': {'language_level': ('A1', 'language-level', 1), 'topic': ('Daily life', 'translation-topic', 1)},
            'translation-text-view': {'user': user, 'text': text},
            'translation-answer-error': {'user': user, 'text': text},
        }
        self.login()
        for key, references in expected.items():
            pk = 100 if key == 'word-en' else 1
            with self.subTest(key=key):
                detail = self.client.get(f'/admin/{key}/detail?pk={pk}')
                self.assertEqual(detail.status_code, 200)
                exported = self.post(
                    f'/admin/_api/{key}/action?name=export',
                    {'format': 'json', 'scope': 'page'},
                )
                self.assertEqual(exported.status_code, 200)
                record = next(row for row in exported.json() if row['Id'] == pk)
                view = next(view for view in self.admin._model_views if view.key == key)
                captions = {field.name: field.label for field in view.fields}
                for field, (label, target, target_pk) in references.items():
                    self.assertIn(label, detail.text)
                    self.assertIn(f'/admin/{target}/detail?pk={target_pk}', detail.text)
                    self.assertEqual(record[captions[field]], label)
                    response = self.client.get(f'/admin/{key}/list', params={'q': label.split()[0]})
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(label, response.text)

    def test_repeated_targets_sort_without_ambiguous_joins(self) -> None:
        self.seed_reference_records()
        self.login()
        for key, fields in (
            ('word-en-synonym', ('word_en', 'synonym_word_en')),
            ('user-settings', ('selected_language_level', 'system_language_level')),
        ):
            with self.subTest(key=key):
                response = self.client.get(f'/admin/{key}/list', params=[
                    ('sort', f'{fields[0]}__asc'), ('sort', f'{fields[1]}__desc'),
                ])
                self.assertEqual(response.status_code, 200)

    def test_nullable_references_remain_empty(self) -> None:
        self.seed_reference_records()
        self.login()
        for key, pk, field in (('word-en', 300, 'language_level'), ('translation-text', 2, 'topic')):
            with self.subTest(key=key):
                self.assertEqual(self.client.get(f'/admin/{key}/detail?pk={pk}').status_code, 200)
                response = self.post(
                    f'/admin/_api/{key}/action?name=export',
                    {'format': 'json', 'scope': 'page'},
                )
                self.assertEqual(response.status_code, 200)
                record = next(row for row in response.json() if row['Id'] == pk)
                caption = 'Языковой уровень' if field == 'language_level' else 'Тема'
                self.assertIsNone(record[caption])

    def test_admin_rejects_incomplete_configuration(self) -> None:
        for name, value in (
            ('admin_username', ''), ('admin_password', SecretStr('')),
            ('admin_session_secret', SecretStr('short')),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                setup_admin(FastAPI(), self.config.model_copy(update={name: value}))

    def test_inline_status_editor_is_available_for_both_word_tables(self) -> None:
        self.seed_reference_records()
        self.login()
        for key, pk, expected_status in (
            ('word-en', 100, WordStatus.FORBIDDEN.value),
            ('learned-word', 1, LearnedWordStatus.LEARNED.value),
        ):
            with self.subTest(key=key):
                response = self.client.get(f'/admin/{key}/list')
                self.assertEqual(response.status_code, 200)
                self.assertIn('data-sa-inline-edit', response.text)
                self.assertIn('data-sa-name="edit"', response.text)
                response = self.client.get(
                    f'/admin/_api/{key}/inline-edit?pk={pk}&field=status',
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(f'value="{expected_status}"', response.text)

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_https_proxy_generates_secure_action_and_inline_edit_urls(self, enqueue) -> None:
        production = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / 'docker' / 'docker-compose.prod.yml')
            .read_text(encoding='utf-8'),
        )
        api_service = production['services']['api']
        # Trusting the private proxy requires keeping the API port unpublished.
        self.assertNotIn('ports', api_service)
        trusted_ips = api_service.get('environment', {}).get('FORWARDED_ALLOW_IPS', '127.0.0.1')
        server = Config(
            self.client.app, forwarded_allow_ips=trusted_ips,
            log_config=None, interface='asgi3', lifespan='off',
        )
        server.load()

        async def behind_caddy(scope, receive, send):
            # The browser uses HTTPS, while Caddy reaches Uvicorn over HTTP
            # from a Docker bridge address and sets X-Forwarded-Proto.
            upstream_scope = {**scope, 'scheme': 'http', 'client': ('172.28.0.2', 12345)}
            await server.loaded_app(upstream_scope, receive, send)

        self.client = TestClient(
            behind_caddy, base_url='https://testserver', follow_redirects=False,
            headers={'X-Forwarded-Proto': 'https'},
        )
        self.addCleanup(self.client.close)
        self.seed_reference_records()
        login_response = self.login()
        self.assertEqual(login_response.status_code, 303)
        self.assertTrue(login_response.headers['location'].startswith('https://testserver/admin/'))
        response = self.client.get('/admin/word-en/list?sort=status__desc')
        self.assertEqual(response.status_code, 200)
        for endpoint in ('row-action', 'inline-edit', 'inline-edit/row'):
            self.assertIn(f'https://testserver/admin/_api/word-en/{endpoint}', response.text)
            self.assertNotIn(f'http://testserver/admin/_api/word-en/{endpoint}', response.text)
        response = self.post('/admin/_api/word-en/row-action?name=review&pk=100', {})
        self.assertEqual(response.status_code, 200)
        enqueue.assert_awaited_once_with(100)
        self.assertTrue(response.json()['redirect'].startswith('https://testserver/admin/'))
        response = self.post(
            '/admin/_api/word-en/inline-edit?pk=100&field=status',
            {'status': WordStatus.FORBIDDEN.value},
        )
        self.assertEqual(response.status_code, 200)
        with self.sessions() as session:
            self.assertEqual(session.get(WordEn, 100).status, WordStatus.FORBIDDEN)

    def test_inline_status_updates_only_status_and_refreshes_row(self) -> None:
        self.seed_reference_records()
        self.login()
        for key, model, pk, status in (
            ('word-en', WordEn, 100, WordStatus.FORBIDDEN),
            ('learned-word', LearnedWord, 1, LearnedWordStatus.LEARNED),
        ):
            with self.subTest(key=key):
                response = self.post(
                    f'/admin/_api/{key}/inline-edit?pk={pk}&field=status',
                    {'status': status.value, 'word': 'unexpected', 'user_id': '43', 'review_count': '99'},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['field'], 'status')
                with self.sessions() as session:
                    record = session.get(model, pk)
                    self.assertEqual(record.status, status)
                    if model is WordEn:
                        self.assertEqual(record.word, 'zebra')
                    else:
                        self.assertEqual(record.user_id, 42)
                        self.assertEqual(record.review_count, 0)
                response = self.client.get(f'/admin/_api/{key}/inline-edit/row?pk={pk}')
                self.assertEqual(response.status_code, 200)
                self.assertIn(status.name, response.text)

    def test_inline_status_rejects_unknown_values_and_other_fields(self) -> None:
        self.seed_reference_records()
        self.login()
        for key, pk in (('word-en', 100), ('learned-word', 1)):
            with self.subTest(key=key):
                wrong_enum_value = 'new' if key == 'word-en' else 'allowed'
                for invalid_status in ('invalid', '', wrong_enum_value):
                    response = self.post(
                        f'/admin/_api/{key}/inline-edit?pk={pk}&field=status',
                        {'status': invalid_status},
                    )
                    self.assertEqual(response.status_code, 422)
                for field in ('word', 'user_id', 'is_reviewed', 'review_count'):
                    response = self.post(
                        f'/admin/_api/{key}/inline-edit?pk={pk}&field={field}', {field: '99'},
                    )
                    self.assertEqual(response.status_code, 403)
                self.assertEqual(self.client.get(f'/admin/{key}/edit?pk={pk}').status_code, 200)
        with self.sessions() as session:
            self.assertEqual(session.get(WordEn, 100).status, WordStatus.ALLOWED)
            self.assertEqual(session.get(LearnedWord, 1).status, LearnedWordStatus.NEW)

    def test_inline_status_requires_login_and_csrf(self) -> None:
        self.seed_reference_records()
        for key, pk in (('word-en', 100), ('learned-word', 1)):
            response = self.client.get(f'/admin/_api/{key}/inline-edit?pk={pk}&field=status')
            self.assertEqual(response.status_code, 303)
        self.login()
        for key, pk in (('word-en', 100), ('learned-word', 1)):
            response = self.client.post(
                f'/admin/_api/{key}/inline-edit?pk={pk}&field=status', data={'status': 'allowed'},
            )
            self.assertEqual(response.status_code, 403)
        response = self.post('/admin/_api/word-ru/inline-edit?pk=1&field=word', {'word': 'test'})
        self.assertEqual(response.status_code, 403)

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_english_word_review_button_sends_task_and_shows_message(self, enqueue) -> None:
        self.seed_reference_records()
        self.login()
        for page in ('list', 'detail?pk=100'):
            response = self.client.get(f'/admin/word-en/{page}')
            self.assertEqual(response.status_code, 200)
            self.assertIn('data-sa-name="review"', response.text)
            self.assertIn('Проверить', response.text)
        response = self.post('/admin/_api/word-en/row-action?name=review&pk=100', {})
        self.assertEqual(response.status_code, 200)
        enqueue.assert_awaited_once_with(100)
        response = self.client.get(response.json()['redirect'])
        self.assertIn('Слово отправлено на проверку', response.text)

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_review_requires_login_and_csrf(self, enqueue) -> None:
        self.client.get('/admin/login')
        path = '/admin/_api/word-en/row-action?name=review&pk=100'
        self.assertEqual(self.post(path, {}).status_code, 303)
        self.login()
        self.assertEqual(self.client.post(path).status_code, 403)
        enqueue.assert_not_awaited()

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_review_is_only_available_for_english_words(self, enqueue) -> None:
        self.login()
        response = self.post('/admin/_api/user/row-action?name=review&pk=42', {})
        self.assertEqual(response.status_code, 400)
        enqueue.assert_not_awaited()

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_review_reports_queue_database_and_missing_errors(self, enqueue) -> None:
        self.seed_reference_records()
        self.login()
        for error, expected in (
            (SendTaskError(), 'Не удалось отправить слово'),
            (SQLAlchemyError('private database details'), 'Не удалось сохранить статус'),
            (LookupError(), 'Слово не найдено'),
        ):
            with self.subTest(error=type(error).__name__):
                enqueue.side_effect = error
                response = self.post('/admin/_api/word-en/row-action?name=review&pk=100', {})
                self.assertEqual(response.status_code, 400)
                self.assertIn(expected, response.json()['msg'])
                self.assertNotIn('private database details', response.text)

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_review_button_resubmits_word_with_checking_status(self, enqueue) -> None:
        self.seed_reference_records()
        with self.sessions() as session:
            session.get(WordEn, 100).status = WordStatus.CHECKING
            session.commit()
        self.login()
        response = self.post('/admin/_api/word-en/row-action?name=review&pk=100', {})
        self.assertEqual(response.status_code, 200)
        enqueue.assert_awaited_once_with(100)

    @patch('api.admin.views.enqueue_word_review', new_callable=AsyncMock)
    def test_review_rejects_invalid_word_ids(self, enqueue) -> None:
        self.login()
        for word_id in ('bad', '0', '-1', ''):
            with self.subTest(word_id=word_id):
                response = self.post(f'/admin/_api/word-en/row-action?name=review&pk={word_id}', {})
                self.assertEqual(response.status_code, 400)
        enqueue.assert_not_awaited()
