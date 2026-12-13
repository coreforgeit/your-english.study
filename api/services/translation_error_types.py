import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db.models import TranslationErrorCategory
from services.translation_error_types import TranslationErrorDefinition


async def get_active_translation_error_types(session: AsyncSession) -> list[TranslationErrorDefinition]:
    result = await session.scalars(
        sa.select(TranslationErrorCategory)
        .options(selectinload(TranslationErrorCategory.hints))
        .where(TranslationErrorCategory.is_active.is_(True))
        .order_by(TranslationErrorCategory.code),
    )
    return [TranslationErrorDefinition.model_validate(row) for row in result.all()]
