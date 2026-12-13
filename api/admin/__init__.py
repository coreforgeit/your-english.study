from fastapi import FastAPI
from starlette.middleware import Middleware
from starlette_admin.contrib.sqla import Admin

from api.admin.auth import AdminAuthProvider
from api.admin.session import ADMIN_SESSION_MAX_AGE, AdminSessionMiddleware
from api.admin.views import (
    RecordAdminView,
    StatusEditableAdminView,
    TranslationErrorTypeAdminView,
    UserAdminView,
    WordAdminView,
)
from core.config import Settings
from db.models import (
    AnswerError,
    LanguageLevel,
    LearnedWord,
    TextModelUsage,
    TranslationAnswerError,
    TranslationErrorCategory,
    TranslationErrorHint,
    TranslationText,
    TranslationTextView,
    TranslationTopic,
    User,
    UserSession,
    UserSettings,
    WordEn,
    WordEnSynonym,
    WordRepetitionAnswer,
    WordRu,
)
from db.session import async_session_factory


def setup_admin(app: FastAPI, config: Settings) -> None:
    if not config.admin_username.strip() or not config.admin_password.get_secret_value():
        raise ValueError('Для админки задайте ADMIN_USERNAME и ADMIN_PASSWORD')
    secret = config.admin_session_secret.get_secret_value()
    if len(secret) < 32:
        raise ValueError('ADMIN_SESSION_SECRET должен содержать минимум 32 символа')

    admin = Admin(
        async_session_factory,
        title='English Practice — админка',
        auth_provider=AdminAuthProvider(config),
        secret_key=secret,
        middlewares=[
            Middleware(
                AdminSessionMiddleware,
                secret_key=secret,
                session_cookie='ep_admin_session',
                path='/admin',
                max_age=ADMIN_SESSION_MAX_AGE,
                same_site='lax',
                https_only=not config.debug,
            ),
        ],
    )
    admin.add_view(UserAdminView(User))
    for model, menu_label in (
        (UserSettings, 'Настройки пользователей'),
        (UserSession, 'Сессии пользователей'),
        (LanguageLevel, 'Языковые уровни'),
        (WordEn, 'Английские слова'),
        (WordRu, 'Русские переводы'),
        (WordEnSynonym, 'Синонимы'),
        (LearnedWord, 'Изучаемые слова'),
        (WordRepetitionAnswer, 'Ответы на повторения'),
        (AnswerError, 'Ошибки в словах'),
        (TranslationTopic, 'Темы переводов'),
        (TranslationErrorCategory, 'Типы ошибок перевода'),
        (TranslationErrorHint, 'Подсказки по ошибкам перевода'),
        (TranslationText, 'Тексты для перевода'),
        (TranslationTextView, 'Просмотры текстов'),
        (TranslationAnswerError, 'Ошибки в переводах'),
        (TextModelUsage, 'Использование AI'),
    ):
        if model is TranslationErrorCategory:
            view_type = TranslationErrorTypeAdminView
        elif model is WordEn:
            view_type = WordAdminView
        elif model is LearnedWord:
            view_type = StatusEditableAdminView
        else:
            view_type = RecordAdminView
        admin.add_view(view_type(model, menu_label=menu_label))
    admin.mount_to(app)
