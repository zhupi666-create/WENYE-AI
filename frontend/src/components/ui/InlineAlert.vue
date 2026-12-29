<template>
  <div class="ui-alert" :class="`tone-${tone}`" role="alert">
    <span class="ui-alert-icon" aria-hidden="true">{{ iconFor }}</span>
    <div class="ui-alert-body">
      <strong v-if="title">{{ title }}</strong>
      <p v-if="message">{{ message }}</p>
      <slot />
    </div>
    <button v-if="closable" type="button" class="ui-alert-close" aria-label="关闭提示" @click="$emit('close')">×</button>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  tone: { type: String, default: 'info' },
  title: { type: String, default: '' },
  message: { type: String, default: '' },
  closable: { type: Boolean, default: false },
})

defineEmits(['close'])

const iconFor = computed(() => ({ info: 'ⓘ', warn: '!', danger: '✕', success: '✓' })[props.tone] || 'ⓘ')
</script>

<style scoped>
.ui-alert { display: flex; gap: 10px; padding: 10px 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--panel); font-size: 12px; line-height: 1.6; }
.ui-alert-icon { display: grid; place-items: center; flex: 0 0 18px; width: 18px; height: 18px; margin-top: 1px; border-radius: 50%; background: rgba(36, 107, 99, .12); color: var(--brand); font-size: 11px; font-weight: 700; }
.ui-alert-body { min-width: 0; }
.ui-alert-body strong { display: block; margin-bottom: 2px; color: var(--text); font-weight: 600; }
.ui-alert-body p { margin: 0; color: var(--muted); }
.ui-alert.tone-warn { border-color: #f0dcae; background: #fdf8ec; }
.ui-alert.tone-warn .ui-alert-icon { background: #f6e6c3; color: #a16207; }
.ui-alert.tone-danger { border-color: #f3c4c4; background: #fdf2f2; }
.ui-alert.tone-danger .ui-alert-icon { background: #f7d4d4; color: #b91c1c; }
.ui-alert.tone-success { border-color: #bfe3d6; background: #f1faf6; }
.ui-alert.tone-success .ui-alert-icon { background: #cdece0; color: #1c7a5e; }
.ui-alert-close { margin-left: auto; align-self: flex-start; color: var(--muted); background: transparent; font-size: 15px; line-height: 1; }
</style>
