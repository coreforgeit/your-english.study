export const TRANSLATION_LANGUAGES = ['ru', 'en'] as const;
export type TranslationLanguage = typeof TRANSLATION_LANGUAGES[number];

export const TRANSLATION_ERROR_TYPES = [
  'articles', 'word_choice', 'comparatives', 'present_continuous', 'noun_number',
  'prepositions', 'second_conditional', 'conditionals', 'verb_tense', 'verb_form',
  'agreement', 'pronouns', 'word_order', 'sentence_structure', 'spelling',
  'omission', 'addition', 'other',
] as const;
