<template>
  <div class="ui-empty" :class="{ compact }">
    <span class="ui-empty-icon" aria-hidden="true">{{ icon }}</span>
    <h3>{{ title }}</h3>
    <p v-if="description">{{ description }}</p>
    <slot />
  </div>
</template>

<script setup>
defineProps({
  icon: { type: String, default: '▧' },
  title: { type: String, required: true },
  description: { type: String, default: '' },
  compact: { type: Boolean, default: false },
})
</script>

<style scoped>
.ui-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 44px 20px;
  border: 1px dashed var(--border-strong);
  border-radius: 12px;
  background: var(--panel);
  text-align: center;
}
.ui-empty.compact { padding: 22px 14px; border-radius: 10px; }
.ui-empty-icon { display: grid; place-items: center; width: 34px; height: 34px; border-radius: 9px; background: var(--brand-soft); color: var(--brand); font-size: 18px; }
.ui-empty h3 { margin: 4px 0 0; font-size: 13px; font-weight: 600; color: var(--text); }
.ui-empty p { margin: 0; max-width: 420px; color: var(--muted); font-size: 12px; line-height: 1.6; }
</style>
