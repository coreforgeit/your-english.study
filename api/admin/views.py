from typing import Any

from sqlalchemy import JSON, Text, inspect
from starlette.requests import Request
from starlette_admin import DateTimeField, IntegerField, StringField
from starlette_admin.contrib.sqla import ModelView
from starlette_admin.exceptions import FormValidationError


class ReadOnlyAdminView(ModelView):
    page_size = 25
    page_size_options = [25, 50, 100]
    fields_default_sort = [('created_at', True), ('id', True)]
    importers = []

    def __init__(self, model: type[Any], *, menu_label: str) -> None:
        # Use columns only: relationships may load large collections and require
        # custom forms or lifecycle logic. Foreign-key IDs remain searchable.
        columns = inspect(model).columns
        self.fields = [column.key for column in columns]
        self.exclude_fields_from_list = [
            column.key for column in columns if isinstance(column.type, (Text, JSON))
        ]
        super().__init__(model, menu_label=menu_label, display_name=menu_label)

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
