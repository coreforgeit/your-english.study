<script setup lang="ts">
import { BookOpen, Languages, MessageCircle, RotateCcw } from '@lucide/vue';
</script>

<template>
  <section class="home-layout" aria-label="Главная">
    <div class="home-menu">
      <RouterLink class="home-menu-button home-menu-learn" :to="{ name: 'learn' }">
        <BookOpen :size="28" />
        <span>Учить</span>
      </RouterLink>

      <RouterLink class="home-menu-button home-menu-repeat" :to="{ name: 'repeat' }">
        <RotateCcw :size="28" />
        <span>Повторять</span>
      </RouterLink>

      <RouterLink class="home-menu-button home-menu-translate" :to="{ name: 'translation' }">
        <Languages :size="28" />
        <span>Перевод</span>
      </RouterLink>

      <RouterLink class="home-menu-button home-menu-conversation" :to="{ name: 'conversation' }">
        <MessageCircle :size="28" />
        <span>Разговор</span>
      </RouterLink>
    </div>
  </section>
</template>
