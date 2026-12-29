<script setup>
defineProps({
  tabs: { type: Array, default: () => [] },
  modelValue: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue'])
</script>

<template>
  <div class="library-switch" role="tablist" aria-label="知识与案例库">
    <button
      v-for="tab in tabs"
      :key="tab.id"
      class="library-switch-tab"
      :class="{ active: modelValue === tab.id }"
      type="button"
      role="tab"
      :aria-selected="modelValue === tab.id"
      @click="emit('update:modelValue', tab.id)"
    >
      <span class="library-switch-icon" aria-hidden="true">{{ tab.icon }}</span>
      <span class="library-switch-copy"><strong>{{ tab.label }}</strong><small>{{ tab.description }}</small></span>
    </button>
  </div>
</template>
