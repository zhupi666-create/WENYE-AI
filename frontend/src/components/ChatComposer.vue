<script setup>
import { ref } from 'vue'
const text = defineModel({ type:String, required:true })
const props = defineProps({ disabled:Boolean, placeholder:String })
const emit = defineEmits(['send'])
const input = ref()
defineExpose({ focus: () => input.value?.focus() })
function keydown(e) {
  if (!e.isComposing && !e.shiftKey && e.key === 'Enter') {
    e.preventDefault()
    if (!props.disabled && text.value.trim()) emit('send')
  }
}
</script>

<template>
  <div class="composer">
    <slot name="attachments" />
    <el-input ref="input" v-model="text" type="textarea" :autosize="{minRows:2,maxRows:6}" resize="none" :placeholder="placeholder" @keydown="keydown" />
    <div class="composer-toolbar">
      <div class="composer-tools"><slot /></div>
      <button type="button" class="send-button" :disabled="disabled || !text.trim()" title="发送" aria-label="发送" @click="emit('send')"><span>↑</span></button>
    </div>
  </div>
</template>
