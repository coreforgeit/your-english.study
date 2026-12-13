export function formatPracticeHint(html: string): string {
  // Методические карточки поддерживают только strong, em и br без атрибутов.
  return html
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/&lt;(\/?(?:strong|em)|br\s*\/?)&gt;/gi, '<$1>');
}
