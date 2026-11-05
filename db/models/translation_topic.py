import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from db.models.base import Base


class TranslationTopic(Base):
    __tablename__ = 'translation_topics'

    name: Mapped[str] = mapped_column(sa.String(255), unique=True)
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean,
        default=True,
        server_default=sa.true(),
    )
