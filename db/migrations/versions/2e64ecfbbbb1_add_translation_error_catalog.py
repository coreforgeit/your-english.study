"""add_translation_error_catalog

Revision ID: 2e64ecfbbbb1
Revises: a838d8cd3d55
Create Date: 2026-12-13 06:57:41.781308+00:00
"""

from collections.abc import Sequence
import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa


revision: str = '2e64ecfbbbb1'
down_revision: str | None = 'a838d8cd3d55'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

def _snapshot() -> dict:
    path = Path(__file__).resolve().parents[1] / 'fixtures' / '2e64ecfbbbb1_translation_errors.json'
    return json.loads(path.read_text(encoding='utf-8'))


def upgrade() -> None:
    op.create_table('translation_error_types',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('code', sa.String(length=50), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code')
    )
    op.create_table('translation_error_hints',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('error_type_id', sa.BigInteger(), nullable=False),
    sa.Column('hint', sa.Text(), nullable=False),
    sa.Column('order', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['error_type_id'], ['translation_error_types.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_translation_error_hints_error_type_id'), 'translation_error_hints', ['error_type_id'], unique=False)
    op.add_column('translation_answer_errors', sa.Column('legacy_error_type', sa.String(length=50), nullable=True))
    _migrate_errors()
    op.create_foreign_key('fk_translation_answer_errors_error_type', 'translation_answer_errors', 'translation_error_types', ['error_type'], ['code'], ondelete='RESTRICT')
    op.add_column('translation_texts', sa.Column('practice_error_code', sa.String(length=50), nullable=True))
    op.create_index(op.f('ix_translation_texts_practice_error_code'), 'translation_texts', ['practice_error_code'], unique=False)
    op.create_foreign_key('fk_translation_texts_practice_error_code', 'translation_texts', 'translation_error_types', ['practice_error_code'], ['code'], ondelete='RESTRICT')


def downgrade() -> None:
    op.drop_constraint('fk_translation_texts_practice_error_code', 'translation_texts', type_='foreignkey')
    op.drop_index(op.f('ix_translation_texts_practice_error_code'), table_name='translation_texts')
    op.drop_column('translation_texts', 'practice_error_code')
    op.drop_constraint('fk_translation_answer_errors_error_type', 'translation_answer_errors', type_='foreignkey')
    _restore_legacy_errors()
    op.drop_column('translation_answer_errors', 'legacy_error_type')
    op.drop_index(op.f('ix_translation_error_hints_error_type_id'), table_name='translation_error_hints')
    op.drop_table('translation_error_hints')
    op.drop_table('translation_error_types')


def _migrate_errors() -> None:
    # Use immutable revision data and SQL tables, independent of future application models.
    data = _snapshot()
    connection = op.get_bind()
    types = sa.table('translation_error_types', sa.column('id', sa.BigInteger),
                     sa.column('code', sa.String), sa.column('name', sa.String),
                     sa.column('description', sa.Text), sa.column('is_active', sa.Boolean))
    hints = sa.table('translation_error_hints', sa.column('error_type_id', sa.BigInteger),
                     sa.column('hint', sa.Text), sa.column('order', sa.Integer))
    errors = sa.table('translation_answer_errors', sa.column('error_type', sa.String),
                      sa.column('legacy_error_type', sa.String))
    mapping = data['legacy_mapping']
    codes = {row['id'] for row in data['types']}
    stored = set(connection.scalars(sa.select(errors.c.error_type).distinct()))
    if stored - set(mapping) - codes:
        raise ValueError('Unknown stored translation error types; migration aborted')
    op.bulk_insert(types, [
        {'code': row['id'], 'name': row['error_type'], 'description': row['description'], 'is_active': True}
        for row in data['types']
    ])
    ids = {row.code: row.id for row in connection.execute(sa.select(types.c.id, types.c.code))}
    op.bulk_insert(hints, [
        {'error_type_id': ids[row['error_id']], 'hint': row['hint'], 'order': row['order']}
        for row in data['hints']
    ])
    op.drop_constraint('translation_error_type', 'translation_answer_errors', type_='check')
    connection.execute(sa.update(errors).where(errors.c.error_type.in_(mapping)).values(
        legacy_error_type=errors.c.error_type,
        error_type=sa.case(mapping, value=errors.c.error_type),
    ))


def _restore_legacy_errors() -> None:
    data = _snapshot()
    errors = sa.table('translation_answer_errors', sa.column('error_type', sa.String),
                      sa.column('legacy_error_type', sa.String))
    op.get_bind().execute(sa.update(errors).values(error_type=sa.func.coalesce(
        errors.c.legacy_error_type,
        sa.case(data['downgrade_mapping'], value=errors.c.error_type),
    )))
    # A many-to-one mapping is reversible for old records through legacy_error_type.
    old_values = ', '.join("'" + value + "'" for value in data['legacy_mapping'])
    op.create_check_constraint('translation_error_type', 'translation_answer_errors',
                               f'error_type IN ({old_values})')
