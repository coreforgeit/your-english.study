<script setup lang="ts">
defineProps<{
  id: string;
  title: string;
  description?: string;
  buttonLabel: string;
  allowNavigation?: boolean;
  disabled?: boolean;
}>();
const emit = defineEmits<{ start: [] }>();
</script>

<template>
  <div class="practice-start-backdrop" :class="{ 'practice-start-with-navigation': allowNavigation }">
    <section
      class="practice-start-dialog"
      role="dialog"
      :aria-modal="!allowNavigation"
      :aria-labelledby="`${id}-start-title`"
      :aria-describedby="description ? `${id}-start-description` : undefined"
    >
      <h2 :id="`${id}-start-title`">{{ title }}</h2>
      <p v-if="description" :id="`${id}-start-description`">{{ description }}</p>
      <button type="button" class="practice-start-button" :disabled="disabled" @click="emit('start')">
        {{ buttonLabel }}
      </button>
    </section>
  </div>
</template>
