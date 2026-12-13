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
    # Existing texts have no known topic; every newly generated text gets one.
    topic_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey(
            'translation_topics.id',
            name='fk_translation_texts_topic_id',
            ondelete='RESTRICT',
        ),
        index=True,
    )
    practice_error_code: Mapped[str | None] = mapped_column(
        sa.String(50),
        sa.ForeignKey(
            'translation_error_types.code',
            name='fk_translation_texts_practice_error_code', ondelete='RESTRICT',
        ),
        index=True,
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
    topic: Mapped['TranslationTopic | None'] = relationship()
    practice_error: Mapped['TranslationErrorCategory | None'] = relationship()

    @property
    def level(self) -> str:
        return self.language_level.name
