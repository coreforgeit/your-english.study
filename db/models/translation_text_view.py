import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models.base import Base


class TranslationTextView(Base):
    __tablename__ = 'translation_text_views'
    __table_args__ = (
        sa.UniqueConstraint(
            'user_id', 'text_id', name='uq_translation_text_views_user_text',
        ),
    )

    text_id: Mapped[int] = mapped_column(
        sa.ForeignKey('translation_texts.id', ondelete='CASCADE'),
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        sa.ForeignKey('users.id', ondelete='CASCADE'),
    )

    user: Mapped['User'] = relationship(viewonly=True)
    text: Mapped['TranslationText'] = relationship(viewonly=True)
