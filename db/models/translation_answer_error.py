from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as psql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models.base import Base


class TranslationAnswerError(Base):
    __tablename__ = 'translation_answer_errors'
    __table_args__ = (
        sa.UniqueConstraint(
            'answer_id', 'error_index', name='uq_translation_answer_errors_answer_index',
        ),
        sa.CheckConstraint('error_index >= 0', name='ck_translation_answer_errors_index'),
    )

    user_id: Mapped[int] = mapped_column(
        sa.ForeignKey('users.id', ondelete='CASCADE'),
        index=True,
    )
    text_id: Mapped[int] = mapped_column(
        sa.ForeignKey('translation_texts.id', ondelete='CASCADE'),
        index=True,
    )
    answer_id: Mapped[UUID] = mapped_column(psql.UUID(as_uuid=True))
    error_index: Mapped[int] = mapped_column(sa.SmallInteger)
    original: Mapped[str] = mapped_column(sa.Text)
    corrected: Mapped[str] = mapped_column(sa.Text)
    comment: Mapped[str] = mapped_column(sa.Text)
    error_type: Mapped[str] = mapped_column(
        sa.String(50),
        sa.ForeignKey(
            'translation_error_types.code',
            name='fk_translation_answer_errors_error_type', ondelete='RESTRICT',
        ),
        index=True,
    )
    # Preserve the original classification for approximate or many-to-one mappings.
    legacy_error_type: Mapped[str | None] = mapped_column(sa.String(50))

    user: Mapped['User'] = relationship(viewonly=True)
    text: Mapped['TranslationText'] = relationship(viewonly=True)
    error_category: Mapped['TranslationErrorCategory'] = relationship()
