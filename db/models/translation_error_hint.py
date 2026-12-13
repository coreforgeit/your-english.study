import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models.base import Base


class TranslationErrorHint(Base):
    __tablename__ = 'translation_error_hints'

    error_type_id: Mapped[int] = mapped_column(
        sa.ForeignKey('translation_error_types.id', ondelete='CASCADE'), index=True,
    )
    hint: Mapped[str] = mapped_column(sa.Text)
    order: Mapped[int] = mapped_column(sa.Integer)

    error_type: Mapped['TranslationErrorCategory'] = relationship(back_populates='hints')
