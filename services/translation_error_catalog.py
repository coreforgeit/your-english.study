"""Validated seed data and the frozen mapping used to migrate the old error catalog."""

import json
from pathlib import Path

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Connection

from enums import TranslationErrorType


CATALOG_PATH = Path(__file__).with_name('translation_catalog')


class ErrorTypeSeed(BaseModel):
    model_config = ConfigDict(extra='forbid')

    id: TranslationErrorType
    error_type: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)


class ErrorHintSeed(BaseModel):
    model_config = ConfigDict(extra='forbid')

    error_id: TranslationErrorType
    hint: str = Field(min_length=1)
    order: int = Field(ge=1)


class LegacyErrorMapping(BaseModel):
    model_config = ConfigDict(extra='forbid')

    code: TranslationErrorType
    approximate: bool
    reason: str | None = None


def load_error_catalog() -> tuple[list[ErrorTypeSeed], list[ErrorHintSeed]]:
    types = [ErrorTypeSeed.model_validate(row) for row in json.loads(
        (CATALOG_PATH / 'error_types.json').read_text(encoding='utf-8'),
    )]
    hints = [ErrorHintSeed.model_validate(row) for row in json.loads(
        (CATALOG_PATH / 'hints.json').read_text(encoding='utf-8'),
    )]
    codes = {row.id for row in types}
    if len(codes) != len(types) or codes != set(TranslationErrorType):
        raise ValueError('The seed catalog must contain each supported error type once')
    if any(hint.error_id not in codes for hint in hints):
        raise ValueError('A hint references an unknown error type')
    return types, hints


def load_legacy_error_mapping() -> dict[str, LegacyErrorMapping]:
    raw = json.loads((CATALOG_PATH / 'legacy_mapping.json').read_text(encoding='utf-8'))
    return {code: LegacyErrorMapping.model_validate(value) for code, value in raw.items()}


def seed_translation_error_catalog(connection: Connection) -> None:
    """Import the catalog in the caller's transaction, preserving existing editorial changes."""
    from db.models import TranslationErrorCategory, TranslationErrorHint

    types, hints = load_error_catalog()
    for row in types:
        type_id = connection.scalar(sa.select(TranslationErrorCategory.id).where(
            TranslationErrorCategory.code == row.id.value,
        ))
        if type_id is None:
            type_id = connection.scalar(sa.insert(TranslationErrorCategory).values(
                code=row.id.value, name=row.error_type, description=row.description, is_active=True,
            ).returning(TranslationErrorCategory.id))
        if connection.scalar(sa.select(TranslationErrorHint.id).where(
            TranslationErrorHint.error_type_id == type_id,
        ).limit(1)) is None:
            connection.execute(sa.insert(TranslationErrorHint), [
                {'error_type_id': type_id, 'hint': hint.hint, 'order': hint.order}
                for hint in hints if hint.error_id == row.id
            ])


def remap_legacy_translation_errors(connection: Connection) -> None:
    """Backfill after dropping the old CHECK and before installing the catalog foreign key."""
    from db.models import TranslationAnswerError

    mapping = load_legacy_error_mapping()
    stored_codes = set(connection.scalars(sa.select(TranslationAnswerError.error_type).distinct()))
    if stored_codes - set(mapping) - {code.value for code in TranslationErrorType}:
        raise ValueError('Unknown stored error types must be resolved before migrating')
    connection.execute(sa.update(TranslationAnswerError).where(
        TranslationAnswerError.error_type.in_(mapping),
    ).values(
        legacy_error_type=sa.func.coalesce(
            TranslationAnswerError.legacy_error_type, TranslationAnswerError.error_type,
        ),
        error_type=sa.case(
            {old: row.code.value for old, row in mapping.items()},
            value=TranslationAnswerError.error_type,
        ),
        updated_at=TranslationAnswerError.updated_at,
    ))
