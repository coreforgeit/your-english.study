from collections.abc import Sequence
from typing import Any

from sqlalchemy import JSON, String, Text, cast, false, inspect, or_, select
from sqlalchemy.orm import RelationshipProperty
from sqlalchemy.sql import Select
from starlette.requests import Request
from starlette_admin import DateTimeField, HasOne, IntegerField, StringField
from starlette_admin.contrib.sqla import ModelView
from starlette_admin.exceptions import FormValidationError
from starlette_admin.helpers import slugify_class_name
from starlette_admin.types import RequestAction

from db.models import LanguageLevel, TranslationText, TranslationTopic, User, WordEn


REFERENCE_FIELDS = {
    User: ('full_name', 'username'),
    WordEn: ('word',),
    LanguageLevel: ('name',),
    TranslationTopic: ('name',),
    TranslationText: ('text',),
}
REFERENCE_LABELS = {
    'user': 'Пользователь',
    'word': 'Английское слово',
    'word_en': 'Английское слово',
    'synonym_word_en': 'Синоним',
    'selected_language_level': 'Выбранный уровень',
    'system_language_level': 'Системный уровень',
    'language_level': 'Языковой уровень',
    'topic': 'Тема',
    'text': 'Текст',
}


def reference_label(obj: Any) -> str:
    if isinstance(obj, User):
        return f'{obj.full_name} (@{obj.username})' if obj.username else obj.full_name
    fields = REFERENCE_FIELDS[type(obj)]
    label = str(getattr(obj, fields[0]))
    if isinstance(obj, TranslationText):
        label = ' '.join(label.split())
        if len(label) > 120:
            label = f'{label[:117]}…'
    return label


class ReferenceField(HasOne):
    async def serialize_value(self, request: Request, value: Any) -> Any:
        if request.state.action == RequestAction.EXPORT:
            return reference_label(value)
        return await super().serialize_value(request, value)


class ReadOnlyAdminView(ModelView):
    page_size = 25
    page_size_options = [25, 50, 100]
    fields_default_sort = [('created_at', True), ('id', True)]
    importers = []

    def __init__(self, model: type[Any], *, menu_label: str) -> None:
        mapper = inspect(model)
        columns = mapper.columns
        self.references: dict[str, RelationshipProperty] = {}
        self.fields = []
        for column in columns:
            if not column.foreign_keys:
                self.fields.append(column.key)
                continue
            relation = next(
                relation for relation in mapper.relationships
                if not relation.uselist and column in relation.local_columns
            )
            self.references[relation.key] = relation
            self.fields.append(ReferenceField(
                relation.key,
                key=slugify_class_name(relation.mapper.class_.__name__),
                label=REFERENCE_LABELS[relation.key],
            ))
        self.sortable_fields = [
            field.name if isinstance(field, ReferenceField) else field
            for field in self.fields
        ]
        self.exclude_fields_from_list = [
            column.key for column in columns if isinstance(column.type, (Text, JSON))
        ]
        super().__init__(model, menu_label=menu_label, display_name=menu_label)

    async def repr(self, obj: Any, request: Request) -> str:
        if type(obj) in REFERENCE_FIELDS:
            return reference_label(obj)
        return await super().repr(obj, request)

    def get_search_query(self, request: Request, term: str) -> Any:
        pattern = f'%{term}%'
        searchable_columns = {
            field.name for field in self.get_fields_list(request) if field.searchable
        }
        clauses = [
            cast(getattr(self.model, column.key), String).ilike(pattern)
            for column in inspect(self.model).columns
            if column.key in searchable_columns and isinstance(column.type, String)
        ]
        for name, relation in self.references.items():
            target = relation.mapper.class_
            clauses.append(getattr(self.model, name).has(or_(
                *(getattr(target, field).ilike(pattern)
                  for field in REFERENCE_FIELDS[target]),
            )))
        return or_(false(), *clauses)

    def build_order_clauses(
        self, request: Request, sorts: Sequence[tuple[str, str]], stmt: Select,
    ) -> Select:
        for name, direction in sorts:
            relation = self.references.get(name)
            if relation is None:
                stmt = super().build_order_clauses(request, [(name, direction)], stmt)
                continue
            target = relation.mapper.class_
            # Separate subqueries avoid ambiguous joins when two FKs reference
            # the same table (synonyms or selected/system language levels).
            label = (
                select(getattr(target, REFERENCE_FIELDS[target][0]))
                .where(relation.primaryjoin)
                .correlate(self.model)
                .scalar_subquery()
            )
            stmt = stmt.order_by(label.desc() if direction == 'desc' else label.asc())
        return stmt

    def can_create(self, request: Request) -> bool:
        return False

    def can_edit(self, request: Request) -> bool:
        return False

    def can_delete(self, request: Request) -> bool:
        return False

    def can_import(self, request: Request) -> bool:
        return False


class UserAdminView(ModelView):
    key = 'user'
    menu_label = 'Пользователи'
    display_name = 'Пользователь'
    icon = 'fa fa-users'
    fields = [
        IntegerField('id', label='Telegram ID'),
        StringField('full_name', label='Имя', required=True, maxlength=255),
        StringField('username', label='Username', maxlength=255),
        DateTimeField('created_at', label='Создан'),
        DateTimeField('updated_at', label='Обновлён'),
    ]
    exclude_fields_from_edit = ['id', 'created_at', 'updated_at']
    searchable_fields = ['id', 'full_name', 'username']
    sortable_fields = ['id', 'full_name', 'username', 'created_at', 'updated_at']
    fields_default_sort = [('created_at', True)]
    page_size = 25
    page_size_options = [25, 50, 100]
    importers = []

    async def repr(self, obj: User, request: Request) -> str:
        return reference_label(obj)

    async def validate(self, request: Request, data: dict[str, Any]) -> None:
        errors: dict[str, str] = {}
        full_name = data.get('full_name')
        if not isinstance(full_name, str) or not full_name.strip():
            errors['full_name'] = 'Укажите имя пользователя'
        for name in ('full_name', 'username'):
            value = data.get(name)
            if isinstance(value, str) and len(value) > 255:
                errors[name] = 'Допускается не более 255 символов'
        if errors:
            raise FormValidationError(errors)

    # Registration creates UserSettings; deletion cascades to learning history.
    def can_create(self, request: Request) -> bool:
        return False

    def can_delete(self, request: Request) -> bool:
        return False

    def can_import(self, request: Request) -> bool:
        return False
