<script setup>
import TaskProgress from './ui/TaskProgress.vue'
defineProps({ status:String, error:String, percent:Number })
</script>
<template>
  <TaskProgress v-if="status && !error && percent != null" :title="status" :percent="percent" phase="执行中" hint="完成后可从历史任务查看结果。" />
  <div v-else-if="status || error" class="task" :class="{error}" :role="error?'alert':'status'">
    <span v-if="!error" aria-hidden="true"></span>{{ error || status }}
  </div>
</template>
<style scoped>
.task { padding:12px; color:#176249; background:#eff8f4; border-radius:8px; font-size:14px }
.task span { display:inline-block; width:10px; height:10px; border:2px solid #b9dacb; border-top-color:#176249; border-radius:50%; margin-right:8px; animation:spin 1s linear infinite }
.error { background:#fff5ec; color:#984b1b }
@keyframes spin { to { transform:rotate(360deg) } }
</style>
