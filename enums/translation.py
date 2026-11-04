from enum import StrEnum


class TranslationErrorType(StrEnum):
    ARTICLES = 'articles'
    WORD_CHOICE = 'word_choice'
    COMPARATIVES = 'comparatives'
    PRESENT_CONTINUOUS = 'present_continuous'
    NOUN_NUMBER = 'noun_number'
    PREPOSITIONS = 'prepositions'
    SECOND_CONDITIONAL = 'second_conditional'
    CONDITIONALS = 'conditionals'
    VERB_TENSE = 'verb_tense'
    VERB_FORM = 'verb_form'
    AGREEMENT = 'agreement'
    PRONOUNS = 'pronouns'
    WORD_ORDER = 'word_order'
    SENTENCE_STRUCTURE = 'sentence_structure'
    SPELLING = 'spelling'
    OMISSION = 'omission'
    ADDITION = 'addition'
    OTHER = 'other'
