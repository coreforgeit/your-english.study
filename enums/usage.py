from enum import StrEnum


class AIRequestInitiator(StrEnum):
    SYSTEM = 'system'
    USER = 'user'


class AIRequestScenario(StrEnum):
    WORD_TRANSLATION = 'word_translation'
    TRANSLATION_ANSWER_CHECK = 'translation_answer_check'
    TRANSLATION_TEXT_GENERATION = 'translation_text_generation'
    WORD_REVIEW = 'word_review'
    WORD_ANSWER_CHECK = 'word_answer_check'
