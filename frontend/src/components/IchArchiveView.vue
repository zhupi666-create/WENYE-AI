<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import SourceUploadZone from './SourceUploadZone.vue'

const props = defineProps({
  apiBase: { type: String, required: true },
  projectId: { type: String, default: '' },
  projects: { type: Array, default: () => [] },
})
const emit = defineEmits(['select-project'])

const loading = ref(false)
const saving = ref(false)
const extracting = ref(false)
const message = ref('')
const error = ref('')
const configReport = ref(null)
const showAttachmentDetail = ref(false)
const categories = ref({ l1: [], l2: [] })
const fieldSchema = ref({ fields: [], enums: {} })
const sources = ref([])
const archives = ref([])
const selected = ref(null)
const entryMode = ref('ai')
const detailTab = ref('fields')
const aiResult = ref(null)

const aiForm = ref({ source_id: '', title: '', case_id: '', permissions: { allow_cloud: true, allow_llm: true, allow_display: false } })
const createForm = ref({ title: '', project_name: '', category_l1: '', category_l2: '', case_id: '', source_ids: [], permissions: { allow_cloud: false, allow_llm: false, allow_display: false } })
const editFields = ref({})
const editCategory = ref({ category_l1: '', category_l2: '' })
const editPermissions = ref({ allow_cloud: false, allow_llm: false, allow_display: false })
const filter = ref('')
const filterL1 = ref('')
const filterL2 = ref('')
const filterStatus = ref('')

const sourceCandidates = ref([])
const candidateLoading = ref(false)
const sourceForm = ref({ source_id: '', title: '', category_l1: '' })
const sourceResult = ref(null)
const candidateSummary = computed(() => ({
  with_media: sourceCandidates.value.filter((item) => item.media_kinds?.length).length,
  with_transcript: sourceCandidates.value.filter((item) => item.transcript).length,
}))

function csrfToken() {
  return document.cookie.split('; ').find((item) => item.startsWith('wenye_csrf='))?.split('=')[1] || ''
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {})
  const csrf = csrfToken()
  if (csrf) headers.set('X-CSRF-Token', decodeURIComponent(csrf))
  const response = await fetch(props.apiBase + path, { ...options, headers, credentials: 'include' })
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(body.detail?.message || body.detail || response.statusText)
  return body
}

function setNotice(text) {
  error.value = ''
  message.value = text
  window.setTimeout(() => { if (message.value === text) message.value = '' }, 5000)
}

function setError(reason) {
  message.value = ''
  error.value = reason?.message || String(reason)
}

async function load() {
  loading.value = true
  try {
    const [report, categoryPayload, schema, archivePayload] = await Promise.all([
      request('/ich-archives/config/report'),
      request('/ich-archives/categories'),
      request('/ich-archives/field-schema'),
      request('/ich-archives' + (props.projectId ? `?project_id=${encodeURIComponent(props.projectId)}` : '')),
    ])
    configReport.value = report
    categories.value = categoryPayload
    fieldSchema.value = schema
    archives.value = archivePayload.archives || []
  } catch (reason) {
    setError(reason)
  } finally {
    loading.value = false
  }
  await loadSources()
}

async function loadSources() {
  if (!props.projectId) { sources.value = []; return }
  try {
    const payload = await request(`/projects/${encodeURIComponent(props.projectId)}/sources`)
    sources.value = Array.isArray(payload) ? payload : (payload.sources || [])
    if (aiForm.value.source_id && !sources.value.some((item) => item.source_id === aiForm.value.source_id)) aiForm.value.source_id = ''
  } catch (reason) {
    sources.value = []
    setError(reason)
  }
}

async function onUploaded(source) {
  await loadSources()
  if (source?.source_id && sources.value.some((item) => item.source_id === source.source_id)) {
    aiForm.value.source_id = source.source_id
    setNotice('新资料已上传并解析，已为你选中，可开始 AI 识别。')
  }
}

function changeProject(event) {
  const projectId = event.target.value
  aiForm.value.source_id = ''
  aiResult.value = null
  sourceForm.value = { source_id: '', title: '', category_l1: '' }
  sourceCandidates.value = []
  sourceResult.value = null
  emit('select-project', projectId)
}

async function loadSourceCandidates() {
  if (!props.projectId) { sourceCandidates.value = []; return }
  candidateLoading.value = true
  try {
    const payload = await request(`/ich-archives/source-candidates?project_id=${encodeURIComponent(props.projectId)}`)
    sourceCandidates.value = payload.candidates || []
    if (!sourceCandidates.value.some((item) => item.source_id === sourceForm.value.source_id)) {
      sourceForm.value.source_id = ''
    }
  } catch (reason) {
    sourceCandidates.value = []
    setError(reason)
  } finally {
    candidateLoading.value = false
  }
}

function pickCandidate(candidate) {
  sourceForm.value.source_id = candidate.source_id
  if (!sourceForm.value.title.trim()) sourceForm.value.title = `${candidate.title || '项目资料'}（建档）`
}

async function createFromSource() {
  if (!props.projectId || !sourceForm.value.source_id) return
  saving.value = true
  sourceResult.value = null
  try {
    const payload = await request('/ich-archives/from-source', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: props.projectId,
        source_id: sourceForm.value.source_id,
        title: sourceForm.value.title.trim(),
        category_l1: sourceForm.value.category_l1 || null,
        fields: {},
      }),
    })
    const archive = payload.archive || {}
    const permissions = archive.permissions || {}
    const mediaCount = (payload.media_context?.sources || []).length
    const allowed = [
      permissions.allow_cloud ? '云端处理' : '',
      permissions.allow_llm ? '模型处理' : '',
      permissions.allow_display ? '公开展示' : '',
    ].filter(Boolean)
    const blocked = [
      !permissions.allow_cloud ? '云端处理' : '',
      !permissions.allow_llm ? '模型处理' : '',
      !permissions.allow_display ? '公开展示' : '',
    ].filter(Boolean)
    sourceResult.value = {
      warn: blocked.length > 0,
      text: `已生成草稿（${archive.uid || archive.archive_id}），分类 ${archive.category_l1 || '待确认'}，正式编码待人工核验后生成。`
        + `权限继承自该资料：允许 ${allowed.join('、') || '无'}；不允许 ${blocked.join('、') || '无'}。`
        + `可预览的媒体 ${mediaCount} 份。`,
    }
    setNotice('已从资料建档，草稿已出现在下方档案列表。')
    await load()
    await loadSourceCandidates()
    if (archive.archive_id) await loadDetail(archive.archive_id)
  } catch (reason) {
    setError(reason)
  } finally {
    saving.value = false
  }
}

async function loadDetail(archiveId) {
  try {
    selected.value = await request('/ich-archives/' + encodeURIComponent(archiveId))
    editFields.value = Object.fromEntries(Object.entries(selected.value.fields || {}).filter(([key]) => !key.startsWith('_')))
    editCategory.value = { category_l1: selected.value.category_l1 || '', category_l2: selected.value.category_l2 || '' }
    editPermissions.value = { allow_cloud: false, allow_llm: false, allow_display: false, ...(selected.value.permissions || {}) }
    const schema = await request('/ich-archives/field-schema' + (selected.value.category_l1 ? `?category_l1=${encodeURIComponent(selected.value.category_l1)}` : ''))
    fieldSchema.value = schema
    detailTab.value = 'fields'
  } catch (reason) {
    setError(reason)
  }
}

const currentProjectName = computed(() => props.projects.find((item) => item.project_id === props.projectId)?.name || '')
const l2Options = computed(() => categories.value.l2?.filter((item) => !createForm.value.category_l1 || String(item['一级编码']) === String(createForm.value.category_l1)) || [])
const detailL2Options = computed(() => categories.value.l2?.filter((item) => !editCategory.value.category_l1 || String(item['一级编码']) === String(editCategory.value.category_l1)) || [])
const filterL2Options = computed(() => categories.value.l2?.filter((item) => !filterL1.value || String(item['一级编码']) === String(filterL1.value)) || [])
const editableFields = computed(() => (fieldSchema.value.fields || []).filter((item) => !['uid', 'resource_code', 'source_ids', 'evidence', 'created_by', 'created_date', 'reviewed_by', 'review_date', 'second_reviewer', 'second_review_date', 'category_l1', 'category_l2', 'project_name'].includes(String(item['字段标识']))))
const visibleArchives = computed(() => {
  const needle = filter.value.trim().toLowerCase()
  return archives.value.filter((item) => {
    const matchesText = !needle || `${item.project_name} ${item.resource_code || ''} ${item.category_l1 || ''} ${item.category_l2 || ''}`.toLowerCase().includes(needle)
    return matchesText && (!filterL1.value || item.category_l1 === filterL1.value) && (!filterL2.value || item.category_l2 === filterL2.value) && (!filterStatus.value || item.status === filterStatus.value)
  })
})
const archiveStats = computed(() => ({ total: archives.value.length, pending: archives.value.filter((item) => item.status !== 'finalized' && item.status !== 'archived').length, finalized: archives.value.filter((item) => item.status === 'finalized').length }))
const pendingCandidates = computed(() => (selected.value?.candidates || []).filter((item) => item.candidate_status === '待定'))
const classificationBasis = computed(() => selected.value?.classification_basis || null)
const aiResourceName = computed(() => selected.value?.ai_resource_name || null)
const evidenceRows = computed(() => selected.value?.evidence || [])
const attachmentTotal = computed(() => configReport.value?.attachment_resolution?.length || 0)
const officialRecords = computed(() => (selected.value?.official_records || []).filter((item) => item.verification_status === '已核验'))
const missingRequired = computed(() => {
  if (!selected.value) return []
  return (fieldSchema.value.fields || [])
    .filter((row) => String(row['是否必填'] || '') === '是')
    .filter((row) => {
      const key = String(row['字段标识'])
      if (['uid', 'resource_code', 'category_l1', 'category_l2', 'created_by', 'created_date', 'rights', 'review_status', 'allow_cloud', 'allow_llm', 'allow_display'].includes(key)) return false
      const value = key === 'project_name' ? selected.value.project_name : editFields.value[key]
      return value === undefined || value === null || value === ''
    })
    .map((row) => row['字段名称'] || row['字段标识'])
})
const filledFieldCount = computed(() => editableFields.value.filter((row) => {
  const value = editFields.value[String(row['字段标识'])]
  return value !== undefined && value !== null && value !== '' && !(Array.isArray(value) && !value.length)
}).length)

function labelFor(row) { return row['字段名称'] || row['字段标识'] }
function enumValues(row) {
  const key = String(row['字段标识'] || '')
  return fieldSchema.value.enums?.[key] || []
}
function isBoolean(row) { return String(row['数据类型'] || '').includes('布尔') }
function isLongText(row) { return String(row['数据类型'] || '').includes('文本') && (String(row['字段标识'] || '').includes('description') || String(row['字段标识'] || '').includes('content') || String(row['字段标识'] || '').includes('note')) }
function displayValue(value) { return Array.isArray(value) || (value && typeof value === 'object') ? JSON.stringify(value, null, 2) : (value ?? '') }
function updateField(name, value) { editFields.value = { ...editFields.value, [name]: value } }

function aiMessageText(result = aiResult.value) {
  if (!result) return ''
  const labels = {
    completed: 'AI 识别完成',
    blocked_by_permission: '未开启模型处理许可',
    blocked_no_source: '缺少授权资料',
    blocked_multiple_sources: '仅支持单份资料',
    not_configured: '未配置模型服务',
    failed: '模型调用未完成',
  }
  const head = labels[result.model_status] || 'AI 处理结束'
  if (result.model_status === 'completed') {
    const fieldCount = Object.keys(result.fields || {}).length
    const candidateCount = (result.candidates || []).length
    const evidenceCount = (result.evidence || []).length
    if (!fieldCount && !candidateCount && !evidenceCount) {
      return 'AI 未从该资料中识别出可著录字段：资料可能不是非遗资源描述，或可用信息不足。系统未生成任何虚构字段。'
    }
    return `${head}：直接写入 ${fieldCount} 个字段，候选值 ${candidateCount} 条，原文证据 ${evidenceCount} 条。${result.message || ''}`
  }
  return `${head}${result.message ? ' ' + result.message : ''}`
}

async function runAiDraft() {
  if (!props.projectId) { setError('请先选择研究项目，AI 辅助建档需要绑定项目资料。'); return }
  if (!aiForm.value.source_id) { setError('请选择一份已授权资料，或先上传新资料。'); return }
  extracting.value = true
  aiResult.value = null
  try {
    const payload = {
      project_id: props.projectId,
      source_ids: [aiForm.value.source_id],
      title: aiForm.value.title.trim(),
      case_id: aiForm.value.case_id || null,
      permissions: aiForm.value.permissions,
    }
    const result = await request('/ich-archives/ai-draft', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
    aiResult.value = result.extraction
    await load()
    await loadDetail(result.archive.archive_id)
    if (result.extraction?.model_status === 'completed') setNotice('AI 识别完成，草稿已保存。请逐项核验后生成正式编码。')
    else setNotice('草稿已保存，但 AI 提取未完成；可查看分类建议并在字段核验中手工补录。')
  } catch (reason) { setError(reason) } finally { extracting.value = false }
}

async function createArchive() {
  if (!createForm.value.title.trim()) { setError('请填写资源名称'); return }
  saving.value = true
  try {
    const payload = { ...createForm.value, project_id: props.projectId || null }
    const result = await request('/ich-archives', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
    createForm.value = { title: '', project_name: '', category_l1: '', category_l2: '', case_id: '', source_ids: [], permissions: { allow_cloud: false, allow_llm: false, allow_display: false } }
    await load()
    await loadDetail(result.archive_id)
    setNotice('已创建草稿，请补充字段并完成核验。')
  } catch (reason) { setError(reason) } finally { saving.value = false }
}

async function saveArchive() {
  if (!selected.value) return
  saving.value = true
  try {
    const fields = Object.fromEntries(Object.entries(editFields.value).filter(([key]) => !key.startsWith('_')))
    if (selected.value.project_name) fields.project_name = selected.value.project_name
    selected.value = await request('/ich-archives/' + encodeURIComponent(selected.value.archive_id), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ fields, category_l1: editCategory.value.category_l1 || null, category_l2: editCategory.value.category_l2 || null, permissions: editPermissions.value }),
    })
    await load()
    setNotice('档案草稿已保存。')
  } catch (reason) { setError(reason) } finally { saving.value = false }
}

async function runExtraction() {
  if (!selected.value) return
  extracting.value = true
  try {
    const result = await request('/ich-archives/' + encodeURIComponent(selected.value.archive_id) + '/extract', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: selected.value.project_name }) })
    selected.value = result.archive
    aiResult.value = result.result
    editFields.value = Object.fromEntries(Object.entries(selected.value.fields || {}).filter(([key]) => !key.startsWith('_')))
    setNotice(aiMessageText(result.result) || '已完成分类与字段提取，请逐项核验。')
    await load()
  } catch (reason) { setError(reason) } finally { extracting.value = false }
}

async function decideCandidate(candidate, action) {
  if (!selected.value) return
  try {
    selected.value = await request(`/ich-archives/${encodeURIComponent(selected.value.archive_id)}/candidates/${encodeURIComponent(candidate.candidate_id)}/decision`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, selected_value: candidate.candidate_value }),
    })
    editFields.value = Object.fromEntries(Object.entries(selected.value.fields || {}).filter(([key]) => !key.startsWith('_')))
    setNotice(action === 'accept' ? `已采用 ${candidate.field_name} 的候选值。` : '已弃用该候选值。')
    await load()
  } catch (reason) { setError(reason) }
}

async function validateArchive() {
  if (!selected.value) return
  try {
    const result = await request('/ich-archives/' + encodeURIComponent(selected.value.archive_id) + '/validate', { method: 'POST' })
    if (result.valid && !(result.warnings || []).length) setNotice('校验通过。')
    else setError([...(result.errors || []), ...(result.warnings || [])].join('；') || '请继续核验字段。')
  } catch (reason) { setError(reason) }
}

async function finalizeArchive() {
  if (!selected.value) return
  saving.value = true
  try {
    selected.value = await request('/ich-archives/' + encodeURIComponent(selected.value.archive_id) + '/finalize', { method: 'POST' })
    await load()
    setNotice(`已确认建档，正式内部编码：${selected.value.resource_code}`)
  } catch (reason) { setError(reason) } finally { saving.value = false }
}

async function archiveRecord() {
  if (!selected.value) return
  try {
    selected.value = await request('/ich-archives/' + encodeURIComponent(selected.value.archive_id) + '/archive', { method: 'POST' })
    await load()
    setNotice('档案已归档，编码不会再次分配。')
  } catch (reason) { setError(reason) }
}

async function exportArchive(format) {
  if (!selected.value) return
  try {
    const response = await fetch(props.apiBase + `/ich-archives/${encodeURIComponent(selected.value.archive_id)}/export?format=${format}`, { credentials: 'include', headers: csrfToken() ? { 'X-CSRF-Token': decodeURIComponent(csrfToken()) } : {} })
    if (!response.ok) throw new Error('导出失败')
    const blob = await response.blob()
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `${selected.value.resource_code || selected.value.uid}.${format === 'markdown' ? 'md' : format}`
    link.click()
    URL.revokeObjectURL(link.href)
  } catch (reason) { setError(reason) }
}

watch(() => props.projectId, () => {
  aiResult.value = null
  sourceCandidates.value = []
  sourceResult.value = null
  load()
  if (entryMode.value === 'source') loadSourceCandidates()
})
watch(entryMode, (mode) => {
  if (mode === 'source') loadSourceCandidates()
})
defineExpose({ refresh: load })
onMounted(load)
</script>

<template>
  <slot />
  <div class="ich-archive-view">

    <div v-if="message" class="ich-message success-message">{{ message }}</div>
    <div v-if="error" class="ich-message error-message">{{ error }}</div>

    <div v-if="configReport" class="ich-config-summary">
      <span>一级门类 {{ configReport.counts?.['一级门类'] || 0 }}</span>
      <span>二级分类 {{ configReport.counts?.['二级分类'] || 0 }}</span>
      <span>字段 {{ (configReport.counts?.['通用字段'] || 0) + (configReport.counts?.['门类专用字段'] || 0) }}</span>
      <span>证据登记 {{ configReport.counts?.['证据清单'] || 0 }}</span>
      <span v-if="attachmentTotal">登记附件 {{ attachmentTotal }}</span>
      <span v-if="configReport.resolved_attachments?.length">已定位附件 {{ configReport.resolved_attachments.length }}</span>
      <span v-if="configReport.missing_attachments?.length" class="warning-text">未找到附件 {{ configReport.missing_attachments.length }}</span>
      <span v-if="Object.keys(configReport.near_match_attachments || {}).length" class="warning-text">名称待核对 {{ Object.keys(configReport.near_match_attachments).length }}</span>
      <button class="ich-summary-link" type="button" @click="showAttachmentDetail = !showAttachmentDetail">{{ showAttachmentDetail ? '收起附件核对' : '查看附件核对' }}</button>
    </div>

    <div v-if="showAttachmentDetail && configReport" class="ich-config-detail">
      <p class="muted-note">证据附件的登记路径会依次在以下目录中解析：{{ (configReport.attachment_dirs || []).join('、') }}。文件名与登记不一致的材料只做提示，不计为已取证。</p>
      <div v-if="configReport.resolved_attachments?.length" class="ich-attachment-block">
        <strong>已定位（{{ configReport.resolved_attachments.length }}）</strong>
        <ul><li v-for="path in configReport.resolved_attachments" :key="path">{{ path }}</li></ul>
      </div>
      <div v-if="Object.keys(configReport.near_match_attachments || {}).length" class="ich-attachment-block">
        <strong>文件名待核对（{{ Object.keys(configReport.near_match_attachments).length }}）</strong>
        <ul><li v-for="(matches, name) in configReport.near_match_attachments" :key="name">登记 {{ name }} → 实际 {{ matches.join('、') }}</li></ul>
      </div>
      <div class="ich-attachment-block">
        <strong>仍未找到（{{ configReport.missing_attachments?.length || 0 }}）</strong>
        <p class="muted-note">这些材料尚未放入登记目录，档案中对应字段不会被视为已有证据。</p>
        <ul class="ich-attachment-missing"><li v-for="name in configReport.missing_attachments" :key="name">{{ name }}</li></ul>
      </div>
    </div>

    <div class="ich-entry-modes">
      <button type="button" class="ich-mode-card" :class="{ active: entryMode === 'ai' }" @click="entryMode = 'ai'">
        <span class="ich-mode-badge">推荐</span>
        <strong>AI 辅助建档</strong>
        <small>选择已授权资料，AI 仅提供分类和字段建议并标注原文证据。人工核验确认后才生成正式编码。</small>
      </button>
      <button type="button" class="ich-mode-card" :class="{ active: entryMode === 'source' }" @click="entryMode = 'source'">
        <strong>从资料库建档</strong>
        <small>不调用模型：从项目已有资料里挑一份，直接生成草稿，权限继承该资料的授权（客户端不能自行放宽）。</small>
      </button>
      <button type="button" class="ich-mode-card" :class="{ active: entryMode === 'manual' }" @click="entryMode = 'manual'">
        <strong>手动建档</strong>
        <small>不调用模型，直接填写资源名称与分类，创建空白草稿后逐项录入，适合已有完整著录信息的资源。</small>
      </button>
    </div>

    <div v-if="entryMode === 'ai'" class="ich-create-card ich-ai-card">
      <div class="ich-ai-head"><div><h3>AI 辅助建档</h3><p class="muted-note">AI 仅依据所选资料提取，不补写资料之外的官方认定、级别或编号信息。</p></div><span v-if="currentProjectName" class="ich-project-chip">当前项目：{{ currentProjectName }}</span></div>
      <div class="ich-form-grid">
        <label>研究项目
          <select :value="projectId" @change="changeProject">
            <option value="">请选择项目</option>
            <option v-for="item in projects" :key="item.project_id" :value="item.project_id">{{ item.name }}</option>
          </select>
        </label>
        <label>资源名称（可选）
          <input v-model="aiForm.title" placeholder="留空则由 AI 从资料中识别" />
        </label>
        <label>引用公共案例（可选）
          <select v-model="aiForm.case_id"><option value="">不引用</option><option v-for="item in categories.case_mappings" :key="item['案例ID']" :value="item['案例ID']">{{ item['案例ID'] }} · {{ item['案例库名称'] || item['官方名称'] }}</option></select>
        </label>
      </div>
      <div class="ich-source-block">
        <span class="ich-source-title">选择一份已授权资料（AI 提取的证据边界）</span>
        <div v-if="!projectId" class="muted-note">请先选择研究项目，再选择项目内已授权资料。</div>
        <div v-else-if="!sources.length" class="muted-note">当前项目还没有资料，可在下方直接上传。</div>
        <div v-else class="ich-source-list">
          <label v-for="source in sources" :key="source.source_id" class="ich-source-item" :class="{ selected: aiForm.source_id === source.source_id }">
            <input v-model="aiForm.source_id" type="radio" :value="source.source_id" />
            <span><strong>{{ source.title || source.source_id }}</strong><small>{{ source.source_type }} · {{ source.process_status || '已上传' }}</small></span>
          </label>
        </div>
      </div>
      <SourceUploadZone v-if="projectId" compact :api="apiBase" :project-id="projectId" :show-type-select="false" hint="上传新资料后自动解析，并自动选中用于 AI 建档" @uploaded="onUploaded" />
      <div class="ich-permissions">
        <label><input v-model="aiForm.permissions.allow_cloud" type="checkbox" /> 允许云端处理</label>
        <label><input v-model="aiForm.permissions.allow_llm" type="checkbox" /> 允许外部模型处理（AI 识别必需）</label>
        <label><input v-model="aiForm.permissions.allow_display" type="checkbox" /> 允许公开展示</label>
      </div>
      <div class="ich-actions">
        <button class="primary-button" type="button" :disabled="extracting || !projectId || !aiForm.source_id" @click="runAiDraft">{{ extracting ? 'AI 正在识别…' : '开始 AI 识别' }}</button>
        <span class="muted-note">结果先保存为草稿，不会自动建档或生成编码。</span>
      </div>
      <div v-if="aiResult" class="ich-ai-result" :class="aiResult.model_status === 'completed' ? 'ok' : 'warn'">{{ aiMessageText() }}</div>
    </div>

    <div v-else-if="entryMode === 'manual'" class="ich-create-card">
      <h3>手动建档</h3><p class="muted-note">新档案默认仅归当前用户所有；模型处理和公开展示均需单独确认。</p>
      <div class="ich-form-grid">
        <label>资源名称<input v-model="createForm.title" placeholder="例如：汉绣" /></label>
        <label>项目名称<input v-model="createForm.project_name" placeholder="可选" /></label>
        <label>一级门类<select v-model="createForm.category_l1"><option value="">自动分类 / 待确认</option><option v-for="item in categories.l1" :key="item['一级编码']" :value="item['一级编码']">{{ item['一级编码'] }} · {{ item['一级分类名称'] }}</option></select></label>
        <label>二级分类<select v-model="createForm.category_l2"><option value="">自动分类 / 待确认</option><option v-for="item in l2Options" :key="item['二级编码']" :value="item['二级编码']">{{ item['二级编码'] }} · {{ item['二级类别'] }}</option></select></label>
        <label>引用案例<select v-model="createForm.case_id"><option value="">不引用公共案例</option><option v-for="item in categories.case_mappings" :key="item['案例ID']" :value="item['案例ID']">{{ item['案例ID'] }} · {{ item['案例库名称'] || item['官方名称'] }}</option></select></label>
      </div>
      <div v-if="sources.length" class="ich-source-picker"><span>关联授权资料（可选；AI 提取时需单份资料）</span><label v-for="source in sources" :key="source.source_id"><input v-model="createForm.source_ids" type="checkbox" :value="source.source_id" /> {{ source.title || source.source_id }}</label></div>
      <div class="ich-permissions">
        <label><input v-model="createForm.permissions.allow_cloud" type="checkbox" /> 允许云端处理</label>
        <label><input v-model="createForm.permissions.allow_llm" type="checkbox" /> 允许外部模型处理</label>
        <label><input v-model="createForm.permissions.allow_display" type="checkbox" /> 允许公开展示</label>
      </div>
      <div class="ich-actions"><button class="primary-button" type="button" :disabled="saving" @click="createArchive">创建草稿</button></div>
    </div>

    <div v-else class="ich-create-card ich-source-mode">
      <h3>从资料库建档</h3>
      <p class="muted-note">复用统一资料管理：这里列出的就是项目里已经上传、已经解析的资料。建档会继承这份资料的授权，音视频仍走原来的媒体预览与转写，不复制第二份文件。</p>
      <div v-if="!projectId" class="muted-note">请先选择研究项目。</div>
      <template v-else>
        <div class="ich-actions">
          <button class="secondary-button" type="button" :disabled="candidateLoading" @click="loadSourceCandidates">
            {{ candidateLoading ? '读取中…' : '刷新资料候选' }}
          </button>
          <span class="muted-note">已有 {{ sourceCandidates.length }} 份资料可建档<template v-if="candidateSummary.with_media">，其中 {{ candidateSummary.with_media }} 份带音视频</template>。</span>
        </div>
        <div v-if="!sourceCandidates.length" class="muted-note">当前项目还没有可建档的资料，先到「资料库」上传一份。</div>
        <div v-else class="ich-source-list">
          <label
            v-for="candidate in sourceCandidates"
            :key="candidate.source_id"
            class="ich-source-item ich-candidate"
            :class="{ selected: sourceForm.source_id === candidate.source_id }"
          >
            <input v-model="sourceForm.source_id" type="radio" :value="candidate.source_id" @change="pickCandidate(candidate)" />
            <span>
              <strong>{{ candidate.title || candidate.source_id }}</strong>
              <small>
                {{ candidate.source_type || '未标注类型' }}
                · {{ candidate.policy?.consent_status === 'granted' ? '已授权' : (candidate.policy?.consent_status || '未设置授权') }}
                · 第 {{ candidate.version_number || 1 }} 版
                <template v-if="candidate.media_kinds?.length"> · 媒体 {{ candidate.media_kinds.join('/') }}</template>
                <template v-if="candidate.transcript"> · 已有转写</template>
                <template v-if="candidate.already_archived"> · 已建档</template>
              </small>
            </span>
          </label>
        </div>
        <div class="ich-form-grid">
          <label>资源名称<input v-model="sourceForm.title" placeholder="例如：麒麟舞传承人口述（2026-06）" /></label>
          <label>一级门类
            <select v-model="sourceForm.category_l1">
              <option value="">待确认</option>
              <option v-for="item in categories.l1" :key="item['一级编码']" :value="item['一级编码']">{{ item['一级编码'] }} · {{ item['一级分类名称'] }}</option>
            </select>
          </label>
        </div>
        <div class="ich-actions">
          <button class="primary-button" type="button" :disabled="saving || !sourceForm.source_id || !sourceForm.title.trim()" @click="createFromSource">
            {{ saving ? '建档中…' : '从这份资料建档' }}
          </button>
          <span class="muted-note">建档只生成草稿，正式编码仍需人工核验后生成。</span>
        </div>
        <div v-if="sourceResult" class="ich-ai-result" :class="sourceResult.warn ? 'warn' : 'ok'">
          {{ sourceResult.text }}
        </div>
      </template>
    </div>

    <div class="ich-layout">
      <section class="ich-list-card">
        <div class="ich-list-head"><h3>我的档案</h3><input v-model="filter" placeholder="搜索名称、编码或分类" /></div>
        <div class="ich-stat-row"><span>总数 <strong>{{ archiveStats.total }}</strong></span><span>待核验 <strong>{{ archiveStats.pending }}</strong></span><span>已建档 <strong>{{ archiveStats.finalized }}</strong></span></div>
        <div class="ich-filter-row">
          <select v-model="filterL1"><option value="">全部一级门类</option><option v-for="item in categories.l1" :key="item['一级编码']" :value="item['一级编码']">{{ item['一级分类名称'] }}</option></select>
          <select v-model="filterL2"><option value="">全部二级分类</option><option v-for="item in filterL2Options" :key="item['二级编码']" :value="item['二级编码']">{{ item['二级类别'] }}</option></select>
          <select v-model="filterStatus"><option value="">全部状态</option><option value="draft">草稿</option><option value="finalized">已建档</option><option value="archived">已归档</option></select>
        </div>
        <div v-if="loading" class="empty-state compact">正在加载…</div>
        <div v-else-if="!visibleArchives.length" class="empty-state compact"><span>▧</span><h3>暂无档案</h3><p>使用 AI 辅助建档或手动建档创建第一条草稿。</p></div>
        <button v-for="item in visibleArchives" :key="item.archive_id" type="button" class="ich-list-item" :class="{ selected: selected?.archive_id === item.archive_id }" @click="loadDetail(item.archive_id)">
          <span class="ich-list-icon">{{ item.resource_code ? '✓' : '＋' }}</span>
          <span><strong>{{ item.project_name || '未命名资源' }}</strong><small>{{ item.resource_code || '编码待生成' }} · {{ item.category_l1 || '待分类' }} · {{ item.status === 'finalized' ? '已建档' : item.status === 'archived' ? '已归档' : '草稿' }}</small></span>
          <em>{{ item.permissions?.rights || '受限' }}</em>
        </button>
      </section>

      <section v-if="selected" class="ich-detail-card">
        <div class="ich-detail-head">
          <div><span class="header-eyebrow">{{ selected.resource_code || selected.uid }}</span><h3>{{ selected.project_name || '未命名资源' }}</h3><p>{{ selected.category_l1 || '待确认' }} / {{ selected.category_l2 || '待确认' }} · {{ selected.review_status }} · 字段 {{ filledFieldCount }}/{{ editableFields.length }}</p></div>
          <span class="status-pill" :class="selected.status === 'finalized' ? 'success' : 'pending'">{{ selected.status === 'finalized' ? '已建档' : selected.status === 'archived' ? '已归档' : '草稿' }}</span>
        </div>

        <div class="ich-detail-tabs">
          <button type="button" :class="{ active: detailTab === 'fields' }" @click="detailTab = 'fields'">字段核验</button>
          <button type="button" :class="{ active: detailTab === 'basis' }" @click="detailTab = 'basis'">分类与证据 <span v-if="pendingCandidates.length">{{ pendingCandidates.length }}</span></button>
          <button type="button" :class="{ active: detailTab === 'candidates' }" @click="detailTab = 'candidates'">候选值 {{ pendingCandidates.length ? '(' + pendingCandidates.length + ')' : '' }}</button>
        </div>

        <template v-if="detailTab === 'fields'">
          <div v-if="aiResourceName?.value" class="ich-ai-name">
            <span>AI 识别的资源名称：<strong>{{ aiResourceName.value }}</strong><small v-if="aiResourceName.verified">已定位原文</small><small v-else>未定位原文，需人工确认</small></span>
            <button v-if="selected.project_name !== aiResourceName.value" class="plan-tool" type="button" @click="updateField('project_name', aiResourceName.value); selected.project_name = aiResourceName.value">采用为档案名称</button>
          </div>
          <div class="ich-name-row">
            <label>资源名称<input :value="selected.project_name" @input="selected.project_name = $event.target.value" /></label>
            <label>一级门类<select v-model="editCategory.category_l1" @change="editCategory.category_l2 = ''"><option value="">待确认</option><option v-for="item in categories.l1" :key="item['一级编码']" :value="item['一级编码']">{{ item['一级编码'] }} · {{ item['一级分类名称'] }}</option></select></label>
            <label>二级分类<select v-model="editCategory.category_l2"><option value="">待确认</option><option v-for="item in detailL2Options" :key="item['二级编码']" :value="item['二级编码']">{{ item['二级编码'] }} · {{ item['二级类别'] }}</option></select></label>
          </div>
          <div v-if="missingRequired.length" class="ich-missing-note">尚未填写的必填字段：{{ missingRequired.join('、') }}。缺失项不会被自动补写。</div>
          <div class="ich-permissions">
            <label><input v-model="editPermissions.allow_cloud" type="checkbox" /> 云端处理</label>
            <label><input v-model="editPermissions.allow_llm" type="checkbox" /> 外部模型</label>
            <label><input v-model="editPermissions.allow_display" type="checkbox" /> 公开展示</label>
            <span>权限等级：{{ editPermissions.allow_cloud && editPermissions.allow_llm && editPermissions.allow_display ? '公开' : editPermissions.allow_cloud && editPermissions.allow_llm ? '内部' : '受限' }}</span>
          </div>
          <div class="ich-field-grid">
            <label v-for="row in editableFields" :key="row['字段标识']">
              <span>{{ labelFor(row) }} <small>{{ row['字段标识'] }}</small></span>
              <select v-if="enumValues(row).length" :value="editFields[row['字段标识']] || ''" @change="updateField(row['字段标识'], $event.target.value)"><option value="">请选择</option><option v-for="option in enumValues(row)" :key="option['取值']" :value="option['取值']">{{ option['取值'] }}</option></select>
              <input v-else-if="isBoolean(row)" :checked="Boolean(editFields[row['字段标识']])" type="checkbox" @change="updateField(row['字段标识'], $event.target.checked)" />
              <textarea v-else-if="isLongText(row)" :value="displayValue(editFields[row['字段标识']])" rows="3" @input="updateField(row['字段标识'], $event.target.value)" />
              <input v-else :value="displayValue(editFields[row['字段标识']])" @input="updateField(row['字段标识'], $event.target.value)" />
            </label>
          </div>
        </template>

        <template v-else-if="detailTab === 'basis'">
          <div v-if="classificationBasis" class="ich-basis">
            <div class="ich-basis-head"><span class="ich-basis-label">{{ classificationBasis.label }}</span><span v-if="classificationBasis.needs_manual_review" class="status-pill pending">需人工确认</span></div>
            <p><strong>推荐门类：</strong>{{ classificationBasis.category_l1 || '待确认' }} {{ classificationBasis.category_l1_name }} / {{ classificationBasis.category_l2 || '待确认' }} {{ classificationBasis.category_l2_name }}</p>
            <p v-if="classificationBasis.basis"><strong>分类依据：</strong>{{ classificationBasis.basis }}</p>
            <p v-if="classificationBasis.matched_keywords?.length"><strong>命中关键词：</strong>{{ classificationBasis.matched_keywords.join('、') }}</p>
            <div v-if="classificationBasis.alternatives?.length" class="ich-basis-alt">
              <strong>其他字典候选</strong>
              <div v-for="alt in classificationBasis.alternatives" :key="alt.category_l2"><span>{{ alt.category_l2 }} · {{ alt.category_l2_name }}</span><small>{{ alt.basis }}<template v-if="alt.matched_keywords?.length">（命中：{{ alt.matched_keywords.join('、') }}）</template></small></div>
            </div>
            <p v-if="classificationBasis.review_flags?.length" class="muted-note">核验标记：{{ classificationBasis.review_flags.join('、') }}</p>
          </div>
          <div v-else class="muted-note">该档案暂无 AI 分类建议；分类由创建时的选择或人工确认决定。</div>

          <div class="ich-evidence-block">
            <strong>原文证据（{{ evidenceRows.length }}）</strong>
            <p v-if="!evidenceRows.length" class="muted-note">暂无原文证据。AI 未在资料中定位到可引用片段时不会生成证据。</p>
            <div v-for="row in evidenceRows" :key="row.field_evidence_id" class="ich-evidence-row">
              <span>{{ row.field_name }}</span>
              <span>{{ row.quote }}</span>
              <small>{{ row.locatable ? '已定位' : '待核验' }} · {{ row.field_status }}</small>
            </div>
          </div>

          <div v-if="officialRecords.length" class="ich-evidence-block">
            <strong>字典登记的官方认定信息（{{ officialRecords.length }}）</strong>
            <p class="muted-note">以下内容来自分类字典的已核验登记，不由 AI 生成。</p>
            <div v-for="row in officialRecords" :key="row.recognition_id" class="ich-evidence-row">
              <span>{{ row.recognition_id }}</span>
              <span>{{ row['项目名称'] || row['官方名称'] || row['名录名称'] || '认定记录' }}</span>
              <small>{{ row.verification_status }}</small>
            </div>
          </div>
        </template>

        <template v-else>
          <div v-if="!pendingCandidates.length" class="muted-note">没有待处理的候选值。AI 提取中需要人工判断的字段会出现在这里。</div>
          <div v-for="candidate in pendingCandidates" :key="candidate.candidate_id" class="ich-candidate">
            <div class="ich-candidate-head"><strong>{{ candidate.field_name }}</strong><small>{{ candidate.reason }}</small></div>
            <p>{{ displayValue(candidate.candidate_value) }}</p>
            <blockquote v-if="candidate.quote">{{ candidate.quote }}</blockquote>
            <div class="ich-candidate-actions"><button class="plan-tool primary" type="button" @click="decideCandidate(candidate, 'accept')">采用</button><button class="plan-tool" type="button" @click="decideCandidate(candidate, 'reject')">弃用</button></div>
          </div>
        </template>

        <div v-if="selected.review_flags?.length" class="ich-flags"><strong>核验标记</strong><span v-for="flag in selected.review_flags" :key="flag">{{ flag }}</span></div>

        <div class="ich-actions">
          <button class="primary-button" type="button" :disabled="saving" @click="saveArchive">保存字段</button>
          <button class="secondary-button" type="button" :disabled="extracting || !selected.source_ids?.length" @click="runExtraction">{{ extracting ? '识别中…' : '重新 AI 识别' }}</button>
          <button class="secondary-button" type="button" @click="validateArchive">校验</button>
          <button class="secondary-button" type="button" :disabled="saving || selected.status === 'finalized' || selected.status === 'archived'" @click="finalizeArchive">确认建档并生成编码</button>
          <button class="secondary-button" type="button" :disabled="selected.status === 'archived'" @click="archiveRecord">归档</button>
          <button class="secondary-button" type="button" @click="exportArchive('markdown')">导出 MD</button>
          <button class="secondary-button" type="button" @click="exportArchive('xlsx')">导出 XLSX</button>
        </div>
        <div v-if="selected.resource_code" class="ich-code-note">正式内部编码：<strong>{{ selected.resource_code }}</strong>（编码生成后不会重新分配；重新分类会记录变更历史）</div>
      </section>

      <section v-else class="ich-detail-card empty-state"><span>▧</span><h3>选择或新建一条档案</h3><p>右侧将显示分类依据、原文证据、候选值和正式编码操作。</p></section>
    </div>
  </div>
</template>
