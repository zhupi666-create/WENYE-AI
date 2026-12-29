<script setup>
/**
 * 项目资料选择器（可复用组件）
 *
 * 一个组件承担「选已有资料 / 上传新资料 / 粘贴文本登记 / 确认模型处理授权」四件事，
 * 四类设计页面与后续质性、定量、综合分析共用同一实现，避免各页面各写一套口径。
 *
 * 关键约束：只有「已解析 + 已授权模型处理」的资料才可选。这只是界面上的前置提示，
 * 真正的拦截在服务端——生成时按资料 id 与版本重新校验一遍，前端申报不算数。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import SourceUploadZone from './SourceUploadZone.vue'

const props = defineProps({
  api: { type: String, required: true },
  projectId: { type: String, default: '' },
  modelValue: { type: Array, default: () => [] },
  // 限定可选资料类型；留空表示全部
  types: { type: Array, default: () => [] },
  purpose: { type: String, default: 'llm' },
  multiple: { type: Boolean, default: true },
  title: { type: String, default: '参考资料' },
  hint: { type: String, default: '仅可选择已解析且已授权模型处理的资料；未授权的资料不会被送入模型。' },
})
const emit = defineEmits(['update:modelValue', 'changed', 'auth-expired'])

const items = ref([])
const loading = ref(false)
const busyId = ref('')
const uploadOpen = ref(false)
const pasteOpen = ref(false)
const pasteSaving = ref(false)
const pasteForm = ref({ title: '', text: '', allow_llm: true })

const TYPE_LABEL = {
  interview: '访谈资料',
  questionnaire: '问卷资料',
  dataset: '数据表',
  literature: '文献资料',
  survey_instrument: '问卷/量表',
  reference_text: '参考文本',
  other: '其他资料',
}

const PROCESS_LABEL = {
  UPLOADED: '待解析',
  PROCESSING: '解析中',
  READY: '已解析',
  FAILED: '解析失败',
  DELETED: '已删除',
}

const selected = computed({
  get: () => Array.isArray(props.modelValue) ? props.modelValue : [],
  set: (value) => emit('update:modelValue', value),
})

const visibleItems = computed(() => {
  if (!props.types.length) return items.value
  return items.value.filter((item) => props.types.includes(item.source_type))
})

const usableItems = computed(() => visibleItems.value.filter((item) => item.usable))
const blockedItems = computed(() => visibleItems.value.filter((item) => !item.usable))
const selectedItems = computed(() =>
  visibleItems.value.filter((item) => selected.value.includes(item.source_id)),
)
const missingSelected = computed(() =>
  selected.value.filter((id) => !usableItems.value.some((item) => item.source_id === id)),
)

function csrfToken() {
  return document.cookie.split('; ').find((item) => item.startsWith('wenye_csrf='))?.split('=')[1] || ''
}

function errorText(body, fallback) {
  const detail = body?.detail
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object') return detail.message || detail.error_code || fallback
  return fallback
}

async function request(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase()
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) }
  if (method !== 'GET') headers['X-CSRF-Token'] = decodeURIComponent(csrfToken())
  const response = await fetch(props.api + path, { credentials: 'include', ...options, method, headers })
  const body = await response.json().catch(() => ({}))
  if (response.status === 401) {
    emit('auth-expired')
    throw new Error('登录已过期，请重新登录')
  }
  if (!response.ok) throw new Error(errorText(body, `请求失败（${response.status}）`))
  return body
}

async function load() {
  if (!props.projectId) { items.value = []; return }
  loading.value = true
  try {
    const data = await request(`/projects/${props.projectId}/materials?purpose=${props.purpose}`)
    items.value = data.items || []
    // 资料被删除或撤权后，把它从已选列表中移出，避免提交一个已失效的 id。
    const stillUsable = selected.value.filter((id) =>
      items.value.some((item) => item.source_id === id && item.usable),
    )
    if (stillUsable.length !== selected.value.length) {
      selected.value = stillUsable
      ElMessage.warning('有资料已不可用（被删除或撤权），已从选择中移除')
    }
  } catch (error) {
    ElMessage.error('资料列表加载失败：' + error.message)
  } finally {
    loading.value = false
  }
}

function typeLabel(type) {
  return TYPE_LABEL[type] || type || '资料'
}

function processLabel(status) {
  return PROCESS_LABEL[status] || status || '未知'
}

function suffixLabel(item) {
  return (item.file_suffix || '').replace('.', '').toUpperCase() || typeLabel(item.source_type)
}

function toggle(item) {
  if (!item.usable) return
  const current = selected.value
  if (props.multiple) {
    selected.value = current.includes(item.source_id)
      ? current.filter((id) => id !== item.source_id)
      : [...current, item.source_id]
  } else {
    selected.value = current.includes(item.source_id) ? [] : [item.source_id]
  }
  emitChange()
}

function emitChange() {
  emit('changed', selectedItems.value.map((item) => ({
    source_id: item.source_id,
    source_version_id: item.source_version_id,
    title: item.title,
    source_type: item.source_type,
    process_status: item.process_status,
    allow_llm: item.allow_llm,
  })))
}

async function setAuthorization(item, allowLlm) {
  if (busyId.value) return
  busyId.value = item.source_id
  try {
    await request(`/projects/${props.projectId}/sources/${item.source_id}/policy`, {
      method: 'PUT',
      body: JSON.stringify({
        consent_status: allowLlm ? 'granted' : 'revoked',
        allow_llm: allowLlm,
        allow_cloud: Boolean(item.allow_cloud),
        allow_display: true,
        sensitivity: 'normal',
        note: allowLlm ? '在资料选择器中确认可用于模型处理' : '在资料选择器中撤销模型处理授权',
      }),
    })
    ElMessage.success(allowLlm ? '已授权该资料用于模型处理' : '已撤销该资料的模型处理授权')
    if (!allowLlm) {
      selected.value = selected.value.filter((id) => id !== item.source_id)
    }
    await load()
    emitChange()
  } catch (error) {
    ElMessage.error('授权变更失败：' + error.message)
  } finally {
    busyId.value = ''
  }
}

function onUploaded() {
  load()
}

async function submitPaste() {
  if (!pasteForm.value.text.trim()) {
    ElMessage.warning('请粘贴需要作为参考的内容')
    return
  }
  pasteSaving.value = true
  try {
    const created = await request(`/projects/${props.projectId}/sources/text`, {
      method: 'POST',
      body: JSON.stringify({
        title: pasteForm.value.title || '粘贴参考资料',
        text: pasteForm.value.text,
        source_type: 'reference_text',
        allow_llm: pasteForm.value.allow_llm,
      }),
    })
    pasteOpen.value = false
    pasteForm.value = { title: '', text: '', allow_llm: true }
    await load()
    if (created?.source_id) {
      selected.value = props.multiple ? [...selected.value, created.source_id] : [created.source_id]
      emitChange()
    }
    ElMessage.success(created?.allow_llm ? '已登记并授权，可直接用于生成' : '已登记，但未授权模型处理，需先授权才能参与生成')
  } catch (error) {
    ElMessage.error('登记失败：' + error.message)
  } finally {
    pasteSaving.value = false
  }
}

watch(() => [props.projectId, props.purpose], load, { immediate: true })
</script>

<template>
  <div class="material-picker">
    <div class="mp-head">
      <div>
        <strong>{{ title }}</strong>
        <small>{{ hint }}</small>
      </div>
      <span class="mp-count">已选 {{ selected.length }} / 可选 {{ usableItems.length }}</span>
    </div>

    <div class="mp-actions">
      <button type="button" class="mp-btn" :disabled="!projectId" @click="uploadOpen = !uploadOpen">
        {{ uploadOpen ? '收起上传' : '＋ 上传新资料' }}
      </button>
      <button type="button" class="mp-btn" :disabled="!projectId" @click="pasteOpen = true">＋ 粘贴文本</button>
      <button type="button" class="mp-btn ghost" :disabled="loading" @click="load">{{ loading ? '刷新中…' : '刷新' }}</button>
    </div>

    <SourceUploadZone
      v-if="uploadOpen"
      class="mp-upload"
      compact
      :api="api"
      :project-id="projectId"
      default-type="auto"
      :show-type-select="false"
      @uploaded="onUploaded"
      @auth-expired="$emit('auth-expired')"
    />

    <div v-if="loading" class="mp-empty">正在读取项目资料…</div>
    <div v-else-if="!visibleItems.length" class="mp-empty">
      当前项目还没有可用资料。可以上传文件，或把已有提纲/问卷粘贴进来登记。
    </div>
    <ul v-else class="mp-list">
      <li
        v-for="item in visibleItems"
        :key="item.source_id"
        class="mp-item"
        :class="{ selected: selected.includes(item.source_id), blocked: !item.usable }"
      >
        <button
          type="button"
          class="mp-check"
          :disabled="!item.usable"
          :title="item.usable ? '选择该资料' : '未解析或未授权，暂不可选择'"
          @click="toggle(item)"
        >
          {{ selected.includes(item.source_id) ? '✓' : '' }}
        </button>
        <div class="mp-copy">
          <span class="mp-title" :title="item.title">{{ item.title || item.file_name || '未命名资料' }}</span>
          <span class="mp-meta">
            <em>{{ suffixLabel(item) }}</em>
            <em>{{ typeLabel(item.source_type) }}</em>
            <em class="mp-status" :class="item.process_status?.toLowerCase()">{{ processLabel(item.process_status) }}</em>
            <em class="mp-policy" :class="item.allow_llm ? 'ok' : 'deny'">
              {{ item.allow_llm ? '已授权模型处理' : '未授权模型处理' }}
            </em>
          </span>
        </div>
        <button
          type="button"
          class="mp-auth"
          :class="item.allow_llm ? 'revoke' : 'grant'"
          :disabled="busyId === item.source_id"
          @click="setAuthorization(item, !item.allow_llm)"
        >
          {{ busyId === item.source_id ? '处理中…' : item.allow_llm ? '撤销授权' : '授权处理' }}
        </button>
      </li>
    </ul>

    <p v-if="blockedItems.length" class="mp-note">
      {{ blockedItems.length }} 份资料暂不可选：未解析的先在「项目资料」完成解析，未授权的点右侧「授权处理」。
    </p>
    <p v-if="missingSelected.length" class="mp-warn">
      已选中有 {{ missingSelected.length }} 份资料不可用，请撤销或重新授权后再生成。
    </p>

    <el-dialog v-model="pasteOpen" title="粘贴文本登记为项目资料" width="640px">
      <p class="mp-dialog-hint">
        粘贴的提纲、问卷、量表原文会作为一份项目资料存档（保留版本与授权记录），
        生成时按资料 id 取原文。不登记就直接提交文本的通道已经关闭。
      </p>
      <label class="mp-field">
        <span>资料名称</span>
        <el-input v-model="pasteForm.title" placeholder="例如：2024 年非遗传承人访谈提纲（旧版）" />
      </label>
      <label class="mp-field">
        <span>正文</span>
        <el-input v-model="pasteForm.text" type="textarea" :autosize="{ minRows: 8, maxRows: 18 }" resize="none" placeholder="粘贴提纲/问卷/量表原文" />
      </label>
      <label class="mp-consent">
        <el-checkbox v-model="pasteForm.allow_llm" />
        <span>我确认这份内容可以用于模型处理（不勾选则登记后不可参与生成）</span>
      </label>
      <template #footer>
        <button type="button" class="mp-btn ghost" @click="pasteOpen = false">取消</button>
        <button type="button" class="mp-btn primary" :disabled="pasteSaving" @click="submitPaste">
          {{ pasteSaving ? '登记中…' : '登记为项目资料' }}
        </button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.material-picker { display: flex; flex-direction: column; gap: 9px; padding: 11px 12px; background: #fff; border: 1px solid var(--border); border-radius: 9px; }
.mp-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.mp-head strong { display: block; color: var(--brand-deep); font-size: 12.5px; font-weight: 650; }
.mp-head small { display: block; margin-top: 3px; max-width: 44ch; color: var(--muted); font-size: 10.5px; line-height: 1.55; }
.mp-count { flex: none; padding: 2px 8px; color: var(--brand); background: var(--brand-soft); border-radius: 999px; font-size: 10.5px; font-weight: 600; white-space: nowrap; }
.mp-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.mp-btn { padding: 5px 10px; color: #334155; background: #fff; border: 1px solid var(--border); border-radius: 6px; font-size: 11.5px; cursor: pointer; }
.mp-btn:hover:not(:disabled) { border-color: var(--border-strong); background: #f8fafc; }
.mp-btn:disabled { color: var(--muted-light); cursor: not-allowed; }
.mp-btn.primary { color: #fff; background: var(--brand); border-color: var(--brand); font-weight: 600; }
.mp-btn.ghost { color: var(--muted); }
.mp-upload { margin-top: 2px; }
.mp-empty { padding: 14px 10px; color: var(--muted); background: var(--panel); border: 1px dashed var(--border); border-radius: 7px; font-size: 11.5px; line-height: 1.6; text-align: center; }
.mp-list { display: flex; flex-direction: column; gap: 5px; margin: 0; padding: 0; list-style: none; max-height: 240px; overflow-y: auto; }
.mp-item { display: grid; grid-template-columns: 22px minmax(0, 1fr) auto; gap: 8px; align-items: center; padding: 7px 8px; background: #fff; border: 1px solid var(--border); border-radius: 7px; }
.mp-item.selected { border-color: var(--brand); background: var(--brand-soft); }
.mp-item.blocked { background: #fafafa; }
.mp-check { width: 20px; height: 20px; padding: 0; color: var(--brand); background: #fff; border: 1px solid var(--border-strong); border-radius: 4px; font-size: 12px; line-height: 1; cursor: pointer; }
.mp-check:disabled { background: #f1f5f9; border-color: var(--border); cursor: not-allowed; }
.mp-copy { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.mp-title { overflow: hidden; color: #334155; font-size: 11.5px; font-weight: 600; text-overflow: ellipsis; white-space: nowrap; }
.mp-meta { display: flex; flex-wrap: wrap; gap: 5px; font-size: 10px; font-style: normal; }
.mp-meta em { padding: 1px 6px; color: var(--muted); background: #f1f5f9; border-radius: 4px; font-style: normal; }
.mp-status.ready { color: #166534; background: #dcfce7; }
.mp-status.failed, .mp-status.deleted { color: #9f1239; background: #ffe4e6; }
.mp-status.processing, .mp-status.uploaded { color: #92400e; background: #fef3c7; }
.mp-policy.ok { color: #166534; background: #dcfce7; }
.mp-policy.deny { color: #92400e; background: #fef3c7; }
.mp-auth { padding: 4px 8px; border-radius: 6px; font-size: 10.5px; cursor: pointer; white-space: nowrap; }
.mp-auth.grant { color: #fff; background: var(--brand); border: 1px solid var(--brand); }
.mp-auth.revoke { color: #9f1239; background: #fff; border: 1px solid #fecdd3; }
.mp-auth:disabled { opacity: .6; cursor: not-allowed; }
.mp-note { margin: 0; color: var(--muted); font-size: 10px; line-height: 1.6; }
.mp-warn { margin: 0; color: #92400e; font-size: 10.5px; line-height: 1.6; }
.mp-dialog-hint { margin: 0 0 12px; color: var(--muted); font-size: 11.5px; line-height: 1.7; }
.mp-field { display: flex; flex-direction: column; gap: 5px; margin-bottom: 11px; }
.mp-field span { color: #334155; font-size: 11.5px; font-weight: 600; }
.mp-consent { display: flex; align-items: center; gap: 7px; color: #334155; font-size: 11.5px; }
</style>
