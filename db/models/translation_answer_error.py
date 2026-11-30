from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as psql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models.base import Base
from enums import TranslationErrorType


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
    error_type: Mapped[TranslationErrorType] = mapped_column(
        sa.Enum(
            TranslationErrorType,
            name='translation_error_type',
            native_enum=False,
            create_constraint=True,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
            length=50,
        ),
        index=True,
    )

    user: Mapped['User'] = relationship(viewonly=True)
    text: Mapped['TranslationText'] = relationship(viewonly=True)
