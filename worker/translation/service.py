import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as psql
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import TranslationText, TranslationTextView, WordEn, WordRu
from enums import TextModel, WordSource, WordStatus
from services.translation_text import TranslationHint, TranslationTextContent
from task_queue.contracts import TranslationTextViewedTask
from worker.translation.audio import ensure_hint_audio
from worker.vocabulary.learning_service import VocabularyLearningService
from worker.vocabulary.service import VocabularyReviewService


class TranslationProcessingService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record_view(
        self,
        payload: TranslationTextViewedTask,
    ) -> TranslationTextContent:
        text = await self.session.get(TranslationText, payload.text_id)
        if text is None:
            raise LookupError('Translation text not found')
        content = TranslationTextContent(text=text.text, hints=text.hints)
        values: dict[str, object] = {'user_id': payload.user_id, 'text_id': payload.text_id}
        if payload.shown_at is not None:
            values['created_at'] = payload.shown_at
        await self.session.execute(
            psql.insert(TranslationTextView)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=[
                    TranslationTextView.user_id,
                    TranslationTextView.text_id,
                ],
            ),
        )
        return content

    async def add_hint(
        self,
        *,
        hint: TranslationHint,
        payload: TranslationTextViewedTask,
    ) -> int | None:
        # Serializes creation even when part_of_speech is initially NULL, for which
        # the dictionary's unique constraint alone does not prevent duplicates.
        await self.session.execute(
            sa.select(sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(hint.word, 0),
            )),
        )
        word = await self.session.scalar(
            sa.select(WordEn)
            .where(sa.func.lower(WordEn.word) == hint.word)
            .order_by(WordEn.id)
            .limit(1)
            .with_for_update(),
        )
        if word is None:
            text = await self.session.get(TranslationText, payload.text_id)
            if text is None:
                raise LookupError('Translation text not found')
            word = WordEn(
                word=hint.word,
                pronunciation=hint.pronunciation,
                level_id=text.level_id,
                translations=[WordRu(word=hint.translation)],
                source=WordSource.GPT,
                status=WordStatus.CHECKING,
                is_reviewed=False,
            )
            self.session.add(word)
            await self.session.flush()
        if word.status in (WordStatus.FORBIDDEN, WordStatus.MANUAL_REVIEW):
            return None

        await VocabularyLearningService(self.session).record_learned_word(
            user_id=payload.user_id,
            word_id=word.id,
            session_id=payload.session_id,
        )
        return word.id

    async def review_hint(self, word_id: int, session_id: str) -> None:
        word = await self.session.scalar(
            sa.select(WordEn).where(WordEn.id == word_id).with_for_update(),
        )
        if word is None:
            raise LookupError('Hint word not found')
        if word.status in (WordStatus.FORBIDDEN, WordStatus.MANUAL_REVIEW):
            return
        if not word.is_reviewed:
            await VocabularyReviewService(
                self.session,
                TextModel.GPT_6_LUNA,
                session_id=session_id,
            ).review(word_id)

    async def save_hint_audio(self, word_id: int) -> None:
        word = await self.session.scalar(
            sa.select(WordEn).where(WordEn.id == word_id).with_for_update(),
        )
        if word is None:
            raise LookupError('Hint word not found')
        if word.status == WordStatus.ALLOWED:
            await ensure_hint_audio(word)
