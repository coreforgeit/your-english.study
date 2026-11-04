class AIModuleError(Exception):
    """Base exception for AI module failures."""


class TranslationTextGenerationError(AIModuleError):
    """Raised when AI cannot produce a valid translation exercise."""


class TranslationAnswerCheckError(AIModuleError):
    """Raised when AI cannot produce a valid translation assessment."""


class WordTranslationError(AIModuleError):
    """Raised when AI cannot produce a valid dictionary translation."""


class AudioTranscriptionError(AIModuleError):
    """Raised when audio transcription fails."""


class SpeechGenerationError(AIModuleError):
    """Raised when text-to-speech generation fails."""


class VocabularyReviewError(AIModuleError):
    """Raised when a vocabulary review cannot produce a structured result."""


class VocabularyAnswerCheckError(AIModuleError):
    """Raised when AI cannot produce a structured answer check."""
