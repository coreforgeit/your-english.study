<script setup lang="ts">
defineProps<{ id: string; title: string; description: string; buttonLabel: string }>();
const emit = defineEmits<{ start: [] }>();
</script>

<template>
  <div class="practice-start-backdrop">
    <section
      class="practice-start-dialog"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="`${id}-start-title`"
      :aria-describedby="`${id}-start-description`"
    >
      <h2 :id="`${id}-start-title`">{{ title }}</h2>
      <p :id="`${id}-start-description`">{{ description }}</p>
      <button type="button" class="practice-start-button" @click="emit('start')">
        {{ buttonLabel }}
      </button>
    </section>
  </div>
</template>
