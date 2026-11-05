import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as psql
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import TranslationTopic


DEFAULT_TRANSLATION_TOPICS = (
    'Work and everyday tasks with colleagues',
    'Travel and exploring new places',
    'Meeting friends and making plans together',
    'Shopping and choosing products',
    'Cooking and eating out',
    'Health, exercise, and sports',
    'Home, family, and household chores',
    'Hobbies, entertainment, and free time',
    'Education and learning new skills',
    'Getting around town and using public transport',
)


async def ensure_default_translation_topics(session: AsyncSession) -> None:
    # Initialize a new environment without restoring topics that an admin deleted
    # or resetting is_active on an existing catalog.
    if await session.scalar(sa.select(TranslationTopic.id).limit(1)) is not None:
        return
    await session.execute(
        psql.insert(TranslationTopic)
        .values([{'name': name} for name in DEFAULT_TRANSLATION_TOPICS])
        .on_conflict_do_nothing(index_elements=[TranslationTopic.name]),
    )
