<template>
  <span class="ui-badge" :class="`tone-${tone}`">
    <i class="ui-badge-dot" aria-hidden="true" />
    {{ label }}
  </span>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  status: { type: String, default: '' },
  kind: { type: String, default: 'review' },
})

const REVIEW = {
  PENDING: '待审核',
  APPROVED: '已审核',
  NEEDS_REVISION: '需修订',
  ACCEPTED: '已通过',
  NOT_CHECKED: '未核验',
  PASSED: '核验通过',
  NEEDS_REVIEW: '待核验',
}

const RUN = {
  QUEUED: '排队中',
  RUNNING: '执行中',
  SUCCEEDED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
  completed: '已完成',
  failed: '失败',
}

const TONE = {
  APPROVED: 'success',
  ACCEPTED: 'success',
  PASSED: 'success',
  SUCCEEDED: 'success',
  completed: 'success',
  PENDING: 'pending',
  NEEDS_REVISION: 'warn',
  NEEDS_REVIEW: 'warn',
  RUNNING: 'info',
  QUEUED: 'info',
  FAILED: 'danger',
  failed: 'danger',
  CANCELLED: 'muted',
  NOT_CHECKED: 'muted',
}

const label = computed(() => (props.kind === 'run' ? RUN : REVIEW)[props.status] || props.status || '未知状态')
const tone = computed(() => TONE[props.status] || 'muted')
</script>

<style scoped>
.ui-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: #fff;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.6;
  white-space: nowrap;
}
.ui-badge-dot { width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.tone-success { color: #1c7a5e; border-color: #bfe3d6; background: #f1faf6; }
.tone-pending { color: #a16207; border-color: #f0dcae; background: #fdf8ec; }
.tone-warn { color: #b45309; border-color: #f3d3b3; background: #fdf3ea; }
.tone-danger { color: #b91c1c; border-color: #f3c4c4; background: #fdf2f2; }
.tone-info { color: #1d4ed8; border-color: #c7d6f8; background: #f2f6fe; }
.tone-muted { color: var(--muted); }
</style>
