import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models.base import Base


class TranslationErrorCategory(Base):
    __tablename__ = 'translation_error_types'

    code: Mapped[str] = mapped_column(sa.String(50), unique=True)
    name: Mapped[str] = mapped_column(sa.String(255))
    description: Mapped[str] = mapped_column(sa.Text)
    is_active: Mapped[bool] = mapped_column(default=True, server_default=sa.true())

    hints: Mapped[list['TranslationErrorHint']] = relationship(
        back_populates='error_type', order_by='(TranslationErrorHint.order, TranslationErrorHint.id)',
    )
