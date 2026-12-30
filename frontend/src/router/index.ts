import { createRouter, createWebHistory } from 'vue-router';

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      name: 'home',
      component: () => import('@/views/HomeView.vue'),
    },
    {
      path: '/learn',
      name: 'learn',
      component: () => import('@/views/PracticeView.vue'),
      // Компонент получает режим явно и не угадывает его по имени маршрута.
      props: { mode: 'learn' },
    },
    {
      path: '/repeat',
      name: 'repeat',
      component: () => import('@/views/PracticeView.vue'),
      props: { mode: 'repeat' },
    },
    {
      path: '/translation',
      name: 'translation',
      component: () => import('@/views/TranslationView.vue'),
    },
    {
      path: '/conversation',
      name: 'conversation',
      component: () => import('@/views/ConversationView.vue'),
    },
    {
      path: '/dictionary',
      name: 'dictionary',
      component: () => import('@/views/DictionaryView.vue'),
    },
    {
      path: '/progress',
      name: 'progress',
      component: () => import('@/views/ProgressView.vue'),
    },
    {
      path: '/admin',
      name: 'admin',
      component: () => import('@/views/AdminView.vue'),
    },
  ],
});
