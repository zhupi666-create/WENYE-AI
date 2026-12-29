<template>
  <div class="ui-task" :class="`state-${stateTone}`">
    <div class="ui-task-head">
      <strong>{{ title }}</strong>
      <span class="ui-task-phase">{{ phaseLabel }}</span>
      <span class="ui-task-percent">{{ percent }}%</span>
    </div>
    <el-progress :percentage="percent" :stroke-width="6" :show-text="false" :status="progressStatus" />
    <div class="ui-task-foot">
      <span class="ui-task-hint">{{ hint }}</span>
      <button v-if="cancellable" type="button" class="ui-task-cancel" @click="$emit('cancel')">取消任务</button>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  title: { type: String, default: '任务执行中' },
  percent: { type: Number, default: 0 },
  phase: { type: String, default: '' },
  status: { type: String, default: 'RUNNING' },
  hint: { type: String, default: '可以离开本页，任务会在后台继续执行；返回后可查看历史记录。' },
  cancellable: { type: Boolean, default: false },
})

defineEmits(['cancel'])

const PHASES = {
  queued: '排队中',
  validating_inputs: '校验输入',
  computing: '执行计算',
  interpreting: '生成解释',
  loading_sources: '读取来源',
  calling_model: '调用模型',
  verifying: '核验结果',
  completed: '已完成',
  failed: '失败',
}

const phaseLabel = computed(() => PHASES[props.phase] || props.phase || '准备中')
const stateTone = computed(() => (props.status === 'FAILED' ? 'failed' : props.status === 'CANCELLED' ? 'cancelled' : 'running'))
const progressStatus = computed(() => (props.status === 'FAILED' ? 'exception' : props.status === 'SUCCEEDED' ? 'success' : ''))
</script>

<style scoped>
.ui-task { padding: 12px 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--panel); }
.ui-task-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 8px; font-size: 12px; }
.ui-task-head strong { color: var(--text); font-weight: 600; }
.ui-task-phase { color: var(--brand); }
.ui-task-percent { margin-left: auto; color: var(--muted); font-variant-numeric: tabular-nums; }
.ui-task-foot { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-top: 8px; }
.ui-task-hint { color: var(--muted); font-size: 11px; line-height: 1.5; }
.ui-task-cancel { padding: 3px 9px; color: #b91c1c; background: #fdf2f2; border: 1px solid #f3c4c4; border-radius: 6px; font-size: 11px; }
.ui-task-cancel:hover { background: #fbe6e6; }
.state-failed .ui-task-phase { color: #b91c1c; }
.state-cancelled .ui-task-phase { color: var(--muted); }
</style>
