export const TRANSLATION_LANGUAGES = ['ru', 'en'] as const;
export type TranslationLanguage = typeof TRANSLATION_LANGUAGES[number];

export const TRANSLATION_ERROR_TYPES = [
  'G01', 'G02', 'G03', 'G04', 'G05', 'G06', 'G07', 'G08', 'G09', 'G10',
  'G11', 'G12', 'G13', 'G14', 'T01', 'T02', 'T03', 'T04', 'T05', 'T06',
  'S01', 'S02', 'S03', 'S04', 'S05', 'V01', 'V02', 'V03', 'V04', 'V05',
  'M01', 'M02', 'M03',
] as const;
