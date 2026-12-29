<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { renderMarkdown } from '../utils/markdown'
import SourcePicker from './SourcePicker.vue'

const props = defineProps({
  api: { type: String, required: true },
  projectId: { type: String, default: '' },
  designType: { type: String, default: 'research' },
})
const emit = defineEmits(['auth-expired'])

const DESIGN_META = {
  research: {
    title: '总体研究设计',
    hint: '先写清研究问题与对象，助手会输出六要素对齐表：每一环都能指回具体章节与步骤。',
    action: '生成研究设计',
  },
  interview: {
    title: '访谈设计',
    hint: '已有提纲可在下方「参考资料」中粘贴登记并确认授权，助手在此基础上补齐追问、知情同意与预测试方案。',
    action: '生成访谈提纲',
  },
  survey: {
    title: '问卷设计',
    hint: '量表来源必须如实标注：自编、公开可用成熟量表或你合法提供的量表，缺出处不会被写成成熟量表。',
    action: '生成问卷设计',
  },
  mixed: {
    title: '混合方法设计',
    hint: '本阶段只做设计：确定两条研究链与整合点，不做多源结果的实证整合。',
    action: '生成混合方法设计',
  },
}

const FIELD_SCHEMAS = {
  research: [
    { key: 'fieldwork_context', label: '田野点与研究背景', type: 'textarea', rows: 3, placeholder: '例如：武汉广埠屯，关注城市记忆的数字化征集现状' },
    { key: 'target_population', label: '调查对象', type: 'text', placeholder: '例如：非遗传承人、社区居民、文化站工作人员' },
    { key: 'theoretical_candidates', label: '候选理论', type: 'list', rows: 3, placeholder: '每行一个，例如：实践理论（惯习—场域）' },
    { key: 'constraints', label: '现实约束', type: 'list', rows: 3, placeholder: '每行一条，例如：两人团队，四周完成' },
    { key: 'analysis_preferences', label: '分析偏好', type: 'list', rows: 2, placeholder: '每行一条，例如：以主题分析为主' },
  ],
  interview: [
    { key: 'research_question', label: '本次访谈的研究问题', type: 'textarea', rows: 2, placeholder: '例如：学员如何决定继续参加或暂停课程？留空时沿用项目主题' },
    { key: 'target_participants', label: '受访对象', type: 'list', rows: 3, placeholder: '每行一类，例如：代表性传承人' },
    { key: 'fieldwork_context', label: '访谈场景与研究边界', type: 'textarea', rows: 2, placeholder: '例如：电话单访，了解近一年的活动组织过程。请勿粘贴资料原文或个人信息' },
    { key: 'language', label: '访谈语言', type: 'text', placeholder: '中文，可注明方言或翻译安排' },
    { key: 'interview_mode', label: '访谈形式', type: 'select', options: [
      { value: 'semi_structured', label: '半结构化（推荐）' },
      { value: 'structured', label: '结构化' },
      { value: 'unstructured', label: '无结构' },
      { value: 'group', label: '小组访谈' },
    ] },
    { key: 'duration_minutes', label: '单场时长（分钟）', type: 'number', placeholder: '60' },
    { key: 'sensitive_topics', label: '敏感议题', type: 'list', rows: 2, placeholder: '每行一条，例如：收入与补贴' },
    { key: 'revision_note', label: '本次修订要求', type: 'textarea', rows: 2, placeholder: '例如：控制在 60 分钟内，补齐追问（这是研究要求，不是参考原文）' },
  ],
  survey: [
    { key: 'target_population', label: '目标总体', type: 'text', placeholder: '例如：社区常住居民' },
    { key: 'constructs', label: '拟测量构念', type: 'list', rows: 3, placeholder: '每行一个，例如：参与意愿' },
    { key: 'mode', label: '调查方式', type: 'select', options: [
      { value: 'mixed', label: '混合方式' },
      { value: 'online', label: '线上' },
      { value: 'paper', label: '纸质' },
      { value: 'face_to_face', label: '面对面' },
      { value: 'phone', label: '电话' },
    ] },
    { key: 'expected_sample_size', label: '预计样本量', type: 'number', placeholder: '150' },
    { key: 'survey_length_target', label: '题量上限', type: 'number', placeholder: '60' },
  ],
  mixed: [
    { key: 'qualitative_purpose', label: '质性链要回答什么', type: 'textarea', rows: 3, placeholder: '例如：解释低传承意愿的形成机制' },
    { key: 'quantitative_purpose', label: '定量链要回答什么', type: 'textarea', rows: 3, placeholder: '例如：识别意愿分布与影响因素' },
    { key: 'preferred_design', label: '倾向的设计类型', type: 'select', options: [
      { value: 'convergent', label: '收敛并行（QUAN + QUAL）' },
      { value: 'explanatory_sequential', label: '解释性序列（QUAN → qual）' },
      { value: 'exploratory_sequential', label: '探索性序列（qual → QUAN）' },
      { value: 'embedded', label: '嵌入式' },
      { value: 'complex', label: '复杂/多阶段' },
    ] },
    { key: 'constraints', label: '现实约束', type: 'list', rows: 3, placeholder: '每行一条，例如：只有一套人手' },
  ],
}

const doc = ref(null)
const verification = ref(null)
const literatureUsed = ref(null)
const materialsUsed = ref(null)
const materialIds = ref([])
const form = ref({})
const loading = ref(false)
const generating = ref(false)
const saving = ref(false)
const reviewing = ref(false)
const editing = ref(false)
const draft = ref('')
const historyVersion = ref(null)
const historyOpen = ref(false)

const meta = computed(() => DESIGN_META[props.designType] || DESIGN_META.research)
const fields = computed(() => FIELD_SCHEMAS[props.designType] || [])
const hasContent = computed(() => Boolean((doc.value?.markdown || '').trim()))
const renderedMarkdown = computed(() => renderMarkdown(doc.value?.markdown || ''))
const historyRendered = computed(() => renderMarkdown(historyVersion.value?.markdown || ''))

const formKey = computed(() => `wenye_design_form_${props.projectId}_${props.designType}`)

const REVIEW_META = {
  PENDING: { label: '待审核', tone: 'warn' },
  APPROVED: { label: '已通过', tone: 'success' },
  NEEDS_REVISION: { label: '需修改', tone: 'danger' },
}

const CHANGE_SOURCE_LABEL = { generated: 'AI 生成', manual_edit: '人工修改', revision: '修订' }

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
  if (method !== 'GET') headers['X-CSRF-Token'] = csrfToken()
  const response = await fetch(props.api + path, { credentials: 'include', ...options, method, headers })
  const body = await response.json().catch(() => ({}))
  if (response.status === 401) {
    emit('auth-expired')
    throw new Error('登录已过期，请重新登录')
  }
  if (!response.ok) throw new Error(errorText(body, `请求失败（${response.status}）`))
  return body
}

function initForm() {
  const blank = {}
  for (const field of fields.value) {
    blank[field.key] = field.type === 'list' ? '' : field.type === 'number' ? '' : field.options ? field.options[0].value : ''
  }
  let saved = {}
  try {
    saved = JSON.parse(localStorage.getItem(formKey.value) || '{}')
  } catch { saved = {} }
  // 旧版本存过已移除的粘贴字段，读回时丢弃，避免又把参考原文塞回请求。
  form.value = { ...blank, ...saved }
  materialIds.value = []
}

async function loadDocument() {
  if (!props.projectId) return
  loading.value = true
  try {
    doc.value = await request(`/projects/${props.projectId}/design-documents/${props.designType}`)
    // 加载历史文档时没有本次核验数据，必须清空，否则会显示上一次生成的结果。
    verification.value = null
    literatureUsed.value = null
    materialsUsed.value = null
    editing.value = false
    historyVersion.value = null
  } catch (error) {
    ElMessage.error('设计稿加载失败：' + error.message)
  } finally {
    loading.value = false
  }
}

function buildPayload() {
  const payload = {}
  for (const field of fields.value) {
    const raw = form.value[field.key]
    if (raw === undefined || raw === null || raw === '') continue
    if (field.type === 'list') {
      const items = String(raw).split('\n').map((item) => item.trim()).filter(Boolean)
      if (items.length) payload[field.key] = items
    } else if (field.type === 'number') {
      const value = Number(raw)
      if (Number.isFinite(value) && value > 0) payload[field.key] = Math.round(value)
    } else {
      payload[field.key] = String(raw).trim()
    }
  }
  // 参考资料只送 id：正文由后端按 id 与版本从库里取，前端不传任何原文。
  if (materialIds.value.length) payload.authorized_source_ids = [...materialIds.value]
  return payload
}

async function generate() {
  if (!props.projectId) return
  generating.value = true
  try {
    doc.value = await request(`/projects/${props.projectId}/design-documents/${props.designType}/generate`, {
      method: 'POST',
      body: JSON.stringify({ payload: buildPayload() }),
    })
    // 核验结果只对「本次生成」有效，切换文档时清空，避免张冠李戴。
    verification.value = doc.value?.verification || null
    literatureUsed.value = doc.value?.literature_used || null
    materialsUsed.value = doc.value?.materials_used || null
    editing.value = false
    ElMessage.success('已生成初稿，请核对后审核')
  } catch (error) {
    ElMessage.error('生成失败：' + error.message)
  } finally {
    generating.value = false
  }
}

function startEdit() {
  draft.value = doc.value?.markdown || ''
  editing.value = true
}

async function saveEdit() {
  if (!doc.value?.document_id) return
  saving.value = true
  try {
    doc.value = await request(`/design-documents/${doc.value.document_id}`, {
      method: 'PATCH',
      body: JSON.stringify({ markdown: draft.value, change_note: '人工修改正文' }),
    })
    editing.value = false
    ElMessage.success('已保存为新版本')
  } catch (error) {
    ElMessage.error('保存失败：' + error.message)
  } finally {
    saving.value = false
  }
}

async function review(status) {
  if (!doc.value?.document_id) return
  const titles = { APPROVED: '审核通过', NEEDS_REVISION: '标记需修改' }
  try {
    const { value } = await ElMessageBox.prompt(
      '审核必须写明依据：核对过哪些内容、还剩哪些问题。',
      titles[status],
      {
        confirmButtonText: '提交',
        cancelButtonText: '取消',
        inputType: 'textarea',
        inputPlaceholder: '例如：已核对量表来源与抽样依据；分析步骤 A2 仍需补充软件说明',
        inputValidator: (text) => (text && text.trim() ? true : '请填写审核说明'),
      },
    )
    reviewing.value = true
    doc.value = await request(`/design-documents/${doc.value.document_id}/review`, {
      method: 'POST',
      body: JSON.stringify({ review_status: status, note: value.trim() }),
    })
    ElMessage.success('审核结论已记录')
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error('审核失败：' + (error.message || error))
  } finally {
    reviewing.value = false
  }
}

async function openVersion(versionNumber) {
  if (!doc.value?.document_id) return
  try {
    historyVersion.value = await request(`/design-documents/${doc.value.document_id}/versions/${versionNumber}`)
    historyOpen.value = true
  } catch (error) {
    ElMessage.error('版本读取失败：' + error.message)
  }
}

async function copyMarkdown() {
  try {
    await navigator.clipboard.writeText(doc.value?.markdown || '')
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.warning('浏览器拒绝了复制请求，请手动选择文本复制')
  }
}

watch(() => props.projectId, () => { initForm(); loadDocument() })
watch(() => props.designType, () => { initForm(); loadDocument() })
watch(form, (value) => {
  try { localStorage.setItem(formKey.value, JSON.stringify(value)) } catch { /* 忽略隐私模式写入失败 */ }
}, { deep: true })

initForm()
loadDocument()
</script>

<template>
  <div class="studio-shell">
    <section class="studio-input-panel">
      <header class="studio-panel-head">
        <div>
          <h3>{{ meta.title }}</h3>
          <p>{{ meta.hint }}</p>
        </div>
        <span v-if="doc?.current_version" class="studio-version-pill">v{{ doc.current_version }}</span>
      </header>

      <div class="studio-fields">
        <p class="studio-section-label">研究要求</p>
        <label v-for="field in fields" :key="field.key" class="studio-field">
          <span class="studio-field-label">{{ field.label }}</span>
          <el-select v-if="field.type === 'select'" v-model="form[field.key]" size="default">
            <el-option v-for="option in field.options" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-input
            v-else-if="field.type === 'textarea' || field.type === 'list'"
            v-model="form[field.key]"
            type="textarea"
            :autosize="{ minRows: field.rows || 3, maxRows: 12 }"
            resize="none"
            :placeholder="field.placeholder"
          />
          <el-input
            v-else-if="field.type === 'number'"
            v-model="form[field.key]"
            type="number"
            :placeholder="field.placeholder"
          />
          <el-input v-else v-model="form[field.key]" :placeholder="field.placeholder" />
          <small v-if="field.type === 'list'" class="studio-field-hint">每行一条</small>
        </label>

        <p class="studio-section-label divided">参考资料（参与本次生成）</p>
        <SourcePicker
          :api="api"
          :project-id="projectId"
          v-model="materialIds"
          purpose="llm"
          title="项目资料"
        />
      </div>

      <div class="studio-actions">
        <button type="button" class="primary-button" :disabled="generating || !projectId" @click="generate">
          {{ generating ? '生成中…' : meta.action }}
        </button>
        <span class="studio-action-note">生成结果一律先进入「待审核」，不会自动成为正式方案。</span>
      </div>
    </section>

    <section class="studio-result-panel">
      <header class="studio-panel-head">
        <div>
          <h3>设计成果</h3>
          <small>{{ doc?.title || meta.title }}</small>
        </div>
        <div class="studio-result-actions">
          <template v-if="!editing">
            <button type="button" class="plan-tool" :disabled="!hasContent" @click="startEdit">编辑正文</button>
            <button type="button" class="plan-tool" :disabled="!hasContent" @click="copyMarkdown">复制</button>
            <button type="button" class="plan-tool" :disabled="!hasContent || reviewing" @click="review('APPROVED')">审核通过</button>
            <button type="button" class="plan-tool" :disabled="!hasContent || reviewing" @click="review('NEEDS_REVISION')">标记需修改</button>
          </template>
          <template v-else>
            <button type="button" class="plan-tool" @click="editing = false">取消</button>
            <button type="button" class="plan-tool primary" :disabled="saving" @click="saveEdit">{{ saving ? '保存中…' : '保存修改' }}</button>
          </template>
        </div>
      </header>

      <div v-if="loading" class="studio-placeholder">正在加载设计稿…</div>

      <div v-else-if="!hasContent" class="studio-empty">
        <span>◇</span>
        <h4>还没有生成{{ meta.title }}</h4>
        <p>先在左侧填写关键信息，再点击「{{ meta.action }}」。生成后可逐句修改并留痕审核。</p>
      </div>

      <template v-else>
        <div class="studio-status-strip">
          <span class="studio-review" :class="REVIEW_META[doc.review_status]?.tone || 'warn'">
            {{ REVIEW_META[doc.review_status]?.label || doc.review_status }}
          </span>
          <span
            v-if="verification"
            class="studio-verify"
            :class="verification.pending?.length ? 'warn' : 'ok'"
            :title="verification.pending?.length ? verification.pending.join('；') : '本次引用可在项目文献库中对上'"
          >
            {{ verification.pending?.length ? `待核验 ${verification.pending.length} 项` : '引用可对上题录' }}
          </span>
          <span v-if="literatureUsed?.count" class="studio-run">
            本次送入模型题录 {{ literatureUsed.count }} 条（仅元数据）
          </span>
          <span v-if="materialsUsed" class="studio-run" :title="materialsUsed.used?.map((item) => `${item.title}（${item.source_version_id}）`).join('；')">
            本次送入模型资料 {{ materialsUsed.totals?.sources || 0 }} 份
            <template v-if="materialsUsed.totals?.content_chars">／{{ materialsUsed.totals.content_chars }} 字</template>
          </span>
          <span v-if="literatureUsed?.excluded_count" class="studio-verify warn" :title="literatureUsed.excluded?.map((item) => item.title).join('；')">
            {{ literatureUsed.excluded_count }} 条题录因全文未授权未送入
          </span>
          <span v-if="doc.skill_run_id" class="studio-run">执行记录 {{ doc.skill_run_id.slice(0, 12) }}…</span>
          <span v-if="doc.review_note" class="studio-review-note">审核说明：{{ doc.review_note }}</span>
        </div>

        <div class="studio-body">
          <div v-if="editing" class="studio-editor">
            <p class="studio-editor-hint">使用 Markdown 编辑。保存后会生成新版本，原 AI 生成版本仍可在版本记录中查看。</p>
            <el-input v-model="draft" type="textarea" :autosize="{ minRows: 18, maxRows: 40 }" resize="none" />
          </div>
          <div v-else class="markdown-content studio-markdown" v-html="renderedMarkdown" />
        </div>

        <div v-if="doc.versions?.length" class="studio-versions">
          <div class="studio-versions-head">
            <strong>版本记录</strong>
            <small>共 {{ doc.versions.length }} 版</small>
          </div>
          <button
            v-for="item in doc.versions"
            :key="item.version_id"
            type="button"
            class="studio-version-row"
            @click="openVersion(item.version_number)"
          >
            <span class="studio-version-no">v{{ item.version_number }}</span>
            <span class="studio-version-source">{{ CHANGE_SOURCE_LABEL[item.change_source] || item.change_source }}</span>
            <span class="studio-version-note">{{ item.change_note || '—' }}</span>
            <span class="studio-version-time">{{ item.created_at?.slice(0, 16).replace('T', ' ') }}</span>
          </button>
        </div>
      </template>
    </section>

    <el-dialog v-model="historyOpen" title="历史版本" width="760px">
      <template v-if="historyVersion">
        <p class="studio-history-meta">
          v{{ historyVersion.version_number }} ·
          {{ CHANGE_SOURCE_LABEL[historyVersion.change_source] || historyVersion.change_source }} ·
          {{ historyVersion.created_at?.slice(0, 16).replace('T', ' ') }}
        </p>
        <div class="markdown-content studio-history-body" v-html="historyRendered" />
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 与对话式工作台的 .design-workbench 保持同一分栏比例，避免两种模式来回切换时列宽跳动 */
.studio-shell { display: grid; grid-template-columns: minmax(320px, .92fr) minmax(0, 1.08fr); gap: 14px; min-height: 420px; }
.studio-input-panel,
.studio-result-panel { display: flex; flex-direction: column; min-width: 0; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; }
.studio-panel-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 13px 16px; background: #fff; border-bottom: 1px solid var(--border); }
.studio-panel-head h3 { margin: 0; color: var(--brand-deep); font-size: 14px; font-weight: 650; }
.studio-panel-head p { margin: 5px 0 0; max-width: 46ch; color: var(--muted); font-size: 11px; line-height: 1.6; }
.studio-panel-head small { color: var(--muted); font-size: 11px; }
.studio-version-pill { padding: 3px 8px; color: var(--brand); background: var(--brand-soft); border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; }
.studio-fields { display: flex; flex-direction: column; gap: 11px; padding: 15px 16px 20px; overflow-y: auto; }
.studio-section-label { margin: 0; color: var(--brand-deep); font-size: 11.5px; font-weight: 650; letter-spacing: .02em; }
.studio-section-label.divided { margin-top: 6px; padding-top: 12px; border-top: 1px dashed var(--border); }
.studio-field { display: flex; flex-direction: column; gap: 5px; }
.studio-field-label { color: #334155; font-size: 12px; font-weight: 600; }
.studio-field-hint { color: var(--muted-light); font-size: 10px; }
.studio-actions { display: flex; flex-direction: column; gap: 7px; padding: 13px 16px 16px; margin-top: auto; border-top: 1px solid var(--border); background: #fff; }
.studio-action-note { color: var(--muted-light); font-size: 10px; line-height: 1.5; }
.studio-result-actions { display: flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end; }
.studio-placeholder,
.studio-empty { display: flex; flex: 1; flex-direction: column; align-items: center; justify-content: center; gap: 8px; padding: 40px 20px; color: var(--muted); text-align: center; }
.studio-empty span { color: var(--brand); font-size: 26px; }
.studio-empty h4 { margin: 4px 0 0; color: var(--text); font-size: 14px; }
.studio-empty p { max-width: 42ch; margin: 0; font-size: 12px; line-height: 1.7; }
.studio-status-strip { display: flex; flex-wrap: wrap; align-items: center; gap: 9px; padding: 9px 16px; background: #fff; border-bottom: 1px solid var(--border); font-size: 11px; }
.studio-review { padding: 2px 8px; border-radius: 999px; font-weight: 600; }
.studio-review.warn { color: #92400e; background: #fef3c7; }
.studio-review.success { color: #166534; background: #dcfce7; }
.studio-review.danger { color: #9f1239; background: #ffe4e6; }
.studio-run { color: var(--muted); font-family: ui-monospace, monospace; }
.studio-verify { padding: 2px 8px; border-radius: 999px; font-weight: 600; cursor: help; }
.studio-verify.warn { color: #92400e; background: #fef3c7; }
.studio-verify.ok { color: var(--brand); background: var(--brand-soft); }
.studio-review-note { color: var(--muted); }
.studio-body { flex: 1; min-height: 0; overflow-y: auto; padding: 16px 18px; background: #fff; }
.studio-markdown { font-size: 12.5px; line-height: 1.8; }
.studio-editor { display: flex; flex-direction: column; gap: 8px; }
.studio-editor-hint { margin: 0; color: var(--muted); font-size: 11px; }
.studio-versions { padding: 11px 16px 14px; background: var(--panel); border-top: 1px solid var(--border); }
.studio-versions-head { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 7px; color: var(--brand-deep); font-size: 12px; }
.studio-versions-head small { color: var(--muted-light); font-size: 10px; }
.studio-version-row { display: grid; grid-template-columns: 42px 74px minmax(0, 1fr) auto; gap: 8px; align-items: center; width: 100%; padding: 6px 8px; color: #334155; background: #fff; border: 1px solid var(--border); border-radius: 6px; text-align: left; font-size: 11px; }
.studio-version-row + .studio-version-row { margin-top: 5px; }
.studio-version-row:hover { border-color: var(--border-strong); background: #fbfdfc; }
.studio-version-no { color: var(--brand); font-weight: 650; }
.studio-version-source { color: var(--muted); }
.studio-version-note { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.studio-version-time { color: var(--muted-light); font-size: 10px; }
.studio-history-meta { margin: 0 0 10px; color: var(--muted); font-size: 11px; }
.studio-history-body { max-height: 62vh; overflow-y: auto; font-size: 12.5px; line-height: 1.8; }
@media (max-width: 1180px) { .studio-shell { grid-template-columns: 1fr; } }
</style>
