import { z } from 'zod';

import { apiRequest } from '@/shared/api/client';


const userSettingsSchema = z.object({
  selected_language_level_id: z.number().int().nullable(),
  system_language_level_id: z.number().int().nullable(),
  language_level_grade: z.number().int().min(1).max(6).nullish(),
  reminders_enabled: z.boolean(),
  timezone: z.string().min(1).max(64).nullable(),
  reminder_time: z.string(),
});

const userSettingsResponseSchema = z.object({
  data: userSettingsSchema,
});

const languageLevelSchema = z.object({
  id: z.number().int(),
  name: z.string(),
  grade: z.number().int(),
});

const languageLevelsResponseSchema = z.object({
  data: z.array(languageLevelSchema),
});

export type UserSettings = z.infer<typeof userSettingsSchema>;
export type LanguageLevel = z.infer<typeof languageLevelSchema>;

export type UserSettingsUpdate = {
  selected_language_level_id: number;
  reminders_enabled: boolean;
  timezone: string;
  reminder_time: string;
};

export const USER_SETTINGS_STORAGE_KEY = 'user_settings';

export function getStoredUserSettings(): UserSettings | null {
  try {
    const storedSettings = localStorage.getItem(USER_SETTINGS_STORAGE_KEY);
    if (!storedSettings) return null;
    const parsedSettings = userSettingsSchema.safeParse(JSON.parse(storedSettings));
    return parsedSettings.success ? parsedSettings.data : null;
  } catch {
    return null;
  }
}

export async function fetchAndStoreUserSettings(): Promise<UserSettings> {
  const response = await apiRequest(
    '/api/telegram-app/settings',
    userSettingsResponseSchema,
    { method: 'GET' },
  );
  localStorage.setItem(USER_SETTINGS_STORAGE_KEY, JSON.stringify(response.data));
  return response.data;
}

export async function fetchLanguageLevels(): Promise<LanguageLevel[]> {
  const response = await apiRequest(
    '/api/telegram-app/settings/language-levels',
    languageLevelsResponseSchema,
    { method: 'GET' },
  );
  return response.data;
}

export async function updateAndStoreUserSettings(
  settings: UserSettingsUpdate,
): Promise<UserSettings> {
  const response = await apiRequest(
    '/api/telegram-app/settings',
    userSettingsResponseSchema,
    {
      method: 'PATCH',
      json: settings,
    },
  );
  localStorage.setItem(USER_SETTINGS_STORAGE_KEY, JSON.stringify(response.data));
  return response.data;
}
