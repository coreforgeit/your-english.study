import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as psql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models.base import Base
from enums import AnswerLanguage


class TranslationText(Base):
    __tablename__ = 'translation_texts'
    __table_args__ = (
        sa.Index('ix_translation_texts_level_language', 'level_id', 'language'),
    )

    text: Mapped[str] = mapped_column(sa.Text)
    hints: Mapped[list[dict[str, str]]] = mapped_column(psql.JSONB)
    level_id: Mapped[int] = mapped_column(
        sa.ForeignKey('language_levels.id', ondelete='RESTRICT'),
    )
    language: Mapped[AnswerLanguage] = mapped_column(
        sa.Enum(
            AnswerLanguage,
            name='translation_text_language',
            native_enum=False,
            create_constraint=True,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
            length=20,
        ),
    )

    language_level: Mapped['LanguageLevel'] = relationship()

    @property
    def level(self) -> str:
        return self.language_level.name
