<template>
  <div class="artifact-center">
    <div class="ac-summary">
      <span><b>{{ center.summary.artifact_count }}</b> 份成果</span>
      <span><b>{{ center.summary.version_count }}</b> 个版本</span>
      <span><b>{{ center.summary.pending_review }}</b> 待审核</span>
      <span><b>{{ center.summary.needs_verification }}</b> 待核验</span>
    </div>
    <InlineAlert
      v-if="!projectId"
      tone="warn"
      title="请先选择项目"
      message="成果按项目归属，切换右上角项目后即可查看对应成果。"
    />

    <template v-else>
      <InlineAlert v-if="error" tone="danger" :message="error" closable @close="error = ''" />
      <InlineAlert
        tone="info"
        title="核验与审核是两件事"
        message="系统核验只回答「数值、引文、双侧证据、版本能不能对上」，不判断内容对错；只有人工审核通过后才能正式导出。"
      />

      <div v-if="loading" class="ac-loading">正在读取成果与可用来源…</div>

      <div v-else class="ac-grid">
        <section v-for="kind in center.kinds" :key="kind.artifact_type" class="ac-card">
          <header class="ac-card-head">
            <div>
              <h3>{{ kind.label }}</h3>
              <small>{{ kind.artifacts.length }} 份成果 · {{ pendingSources(kind).length }} 个来源可归档</small>
            </div>
          </header>

          <div v-if="kind.artifacts.length" class="ac-artifacts">
            <article
              v-for="item in kind.artifacts"
              :key="item.artifact_id"
              class="ac-artifact"
              :class="{ active: selected && selected.artifact.artifact_id === item.artifact_id }"
              role="button"
              tabindex="0"
              @click="openArtifact(item)"
              @keydown.enter="openArtifact(item)"
            >
              <div class="ac-artifact-main">
                <strong>{{ item.title }}</strong>
                <small>v{{ item.latest?.version_number || 1 }} · {{ item.version_count }} 个版本</small>
              </div>
              <div class="ac-artifact-badges">
                <ReviewBadge :status="item.latest?.review_status" />
                <ReviewBadge :status="item.latest?.verification_status" kind="verify" />
              </div>
            </article>
          </div>
          <EmptyState
            v-else
            compact
            icon="▧"
            title="还没有成果"
            :description="`在左侧工作台完成${kind.label.replace('报告', '')}后，可在这里归档为成果。`"
          />

          <div v-if="pendingSources(kind).length" class="ac-sources">
            <p class="ac-sources-title">可直接归档的来源</p>
            <button
              v-for="source in pendingSources(kind)"
              :key="source.source_ref_id"
              type="button"
              class="ac-source"
              :disabled="busy"
              @click="createFromSource(kind.artifact_type, source)"
            >
              <span>{{ source.title }}</span>
              <ReviewBadge :status="source.review_status" />
              <em>归档 ↗</em>
            </button>
          </div>
        </section>
      </div>

      <section v-if="selected" class="ac-detail">
        <header class="ac-detail-head">
          <div>
            <span class="header-eyebrow">{{ selected.artifact.artifact_label }}</span>
            <h3>{{ selected.artifact.title }}</h3>
            <small>来源：{{ sourceLabel }} · 版本 {{ detail.version_number }}</small>
          </div>
          <div class="ac-detail-badges">
            <ReviewBadge :status="detail.review_status" />
            <ReviewBadge :status="detail.verification_status" kind="verify" />
            <button type="button" class="ac-close" aria-label="收起" @click="selected = null">×</button>
          </div>
        </header>

        <div class="ac-detail-toolbar">
          <el-select v-model="activeVersionId" class="ac-version-select" @change="loadVersion">
            <el-option
              v-for="version in selected.artifact.versions"
              :key="version.artifact_version_id"
              :label="`第 ${version.version_number} 版 · ${reviewLabel(version.review_status)}`"
              :value="version.artifact_version_id"
            />
          </el-select>
          <button type="button" class="secondary-button" :disabled="saving" @click="saveRevision">
            {{ saving ? '保存中…' : '保存为新版本' }}
          </button>
          <button type="button" class="secondary-button" :disabled="verifying" @click="runVerify">
            {{ verifying ? '核验中…' : '运行核验' }}
          </button>
          <button type="button" class="primary-button" :disabled="reviewing" @click="review('APPROVED')">审核通过</button>
          <button type="button" class="secondary-button" :disabled="reviewing" @click="review('NEEDS_REVISION')">标记需修订</button>
          <button type="button" class="secondary-button" :disabled="detail.review_status !== 'APPROVED'" @click="exportVersion('md')">导出 Markdown</button>
          <button type="button" class="secondary-button" :disabled="detail.review_status !== 'APPROVED'" @click="exportVersion('docx')">导出 Word</button>
          <button type="button" class="secondary-button" :disabled="detail.review_status !== 'APPROVED'" @click="exportVersion('xlsx')">导出 Excel</button>
        </div>

        <InlineAlert
          v-if="detail.review_status !== 'APPROVED'"
          tone="warn"
          message="未审核通过的版本只能预览，导出按钮保持禁用；这是为了避免草稿被当成正式成果引用。"
        />

        <div class="ac-detail-body">
          <div class="ac-editor">
            <button type="button" class="secondary-button" @click="editing = !editing">{{ editing ? '预览正文' : '编辑正文' }}</button>
            <el-input v-if="editing" v-model="draft" type="textarea" :rows="22" resize="vertical" />
            <AnalysisMarkdown v-else :text="draft" />
          </div>

          <aside class="ac-verify">
            <h4>核验报告</h4>
            <template v-if="report">
              <div class="ac-verify-summary" :class="report.status === 'PASSED' ? 'ok' : 'bad'">
                <strong>{{ report.status === 'PASSED' ? '核验通过' : '有待核验项' }}</strong>
                <small>{{ report.errors }} 个错误 · {{ report.warnings }} 个提醒 · {{ report.checked_at?.slice(0, 19).replace('T', ' ') }}</small>
              </div>
              <ul class="ac-verify-counts">
                <li>引文 {{ report.counts.evidence }} 条</li>
                <li>统计数值 {{ report.counts.stat_values }} 项</li>
                <li>统计结果 {{ report.counts.stat_results }} 个</li>
                <li>输入版本 {{ report.counts.versions }} 项</li>
              </ul>
              <ul v-if="report.items.length" class="ac-verify-items">
                <li v-for="(item, index) in report.items" :key="index" :class="item.severity">
                  <span>{{ item.severity === 'error' ? '✕' : '!' }}</span>
                  <AnalysisMarkdown :text="item.message" />
                </li>
              </ul>
              <p v-else class="ac-verify-empty">没有发现对不上的地方。核验通过不等于内容正确，仍需人工判断。</p>
            </template>
            <EmptyState v-else compact icon="✓" title="尚未核验" description="点上方「运行核验」，系统会逐项检查数值、引文、证据与版本。" />
          </aside>
        </div>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import EmptyState from './ui/EmptyState.vue'
import ReviewBadge from './ui/ReviewBadge.vue'
import InlineAlert from './ui/InlineAlert.vue'
import AnalysisMarkdown from './AnalysisMarkdown.vue'
const editing = ref(false)
const emit = defineEmits(['opened'])

const props = defineProps({
  request: { type: Function, required: true },
  projectId: { type: String, default: '' },
  initialArtifact: String,
})

const loading = ref(false)
const busy = ref(false)
const saving = ref(false)
const verifying = ref(false)
const reviewing = ref(false)
const error = ref('')
const center = ref({ kinds: [], summary: { artifact_count: 0, version_count: 0, pending_review: 0, needs_verification: 0 } })
const selected = ref(null)
const detail = ref({})
const draft = ref('')
const report = ref(null)
const activeVersionId = ref('')

const REVIEW_LABEL = { PENDING: '待审核', APPROVED: '已通过', NEEDS_REVISION: '需修订' }
function reviewLabel(status) {
  return REVIEW_LABEL[status] || status || '待审核'
}

const sourceLabel = computed(() => {
  if (!detail.value) return ''
  if (detail.value.source_kind === 'design_document') return '研究设计'
  if (detail.value.source_kind === 'analysis_run') return '研究分析'
  return '人工编辑'
})

function pendingSources(kind) {
  return (kind.sources || []).filter((item) => !item.already_linked)
}

async function loadCenter() {
  if (!props.projectId) return
  loading.value = true
  error.value = ''
  try {
    center.value = await props.request(`/projects/${props.projectId}/artifact-center`)
  } catch (exc) {
    error.value = `成果中心加载失败：${exc.message}`
  } finally {
    loading.value = false
  }
}

async function createFromSource(artifactType, source) {
  busy.value = true
  try {
    const path = source.source_kind === 'design_document'
      ? `/projects/${props.projectId}/artifact-center/from-design/${source.source_ref_id}`
      : `/projects/${props.projectId}/artifact-center/from-analysis/${source.source_ref_id}`
    const created = await props.request(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) })
    ElMessage.success(`已归档为${artifactType === 'interview_guide' ? '访谈提纲' : '成果'}第 ${created.version_number} 版`)
    await loadCenter()
    const kind = center.value.kinds.find((item) => item.artifact_type === artifactType)
    const artifact = kind?.artifacts.find((item) => item.artifact_id === created.artifact_id)
    if (artifact) await openArtifact(artifact)
  } catch (exc) {
    ElMessage.error(`归档失败：${exc.message}`)
  } finally {
    busy.value = false
  }
}

async function openArtifact(item) {
  selected.value = { artifact: item }
  activeVersionId.value = item.latest?.artifact_version_id || ''
  await loadVersion()
  await nextTick()
  document.querySelector('.ac-detail')?.scrollIntoView({ block: 'start' })
}

async function loadVersion() {
  if (!activeVersionId.value) return
  try {
    const payload = await props.request(`/artifact-versions/${activeVersionId.value}`)
    detail.value = payload
    draft.value = payload.content_markdown || ''
    editing.value = false
    report.value = payload.verification?.consistency || null
  } catch (exc) {
    error.value = `版本读取失败：${exc.message}`
  }
}

async function saveRevision() {
  saving.value = true
  try {
    const created = await props.request(`/artifact-versions/${activeVersionId.value}/revisions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content_markdown: draft.value, note: '人工修改' }),
    })
    ElMessage.success(`已保存为第 ${created.version_number} 版`)
    await loadCenter()
    const kind = center.value.kinds.find((item) => item.artifact_type === selected.value.artifact.artifact_type)
    const artifact = kind?.artifacts.find((item) => item.artifact_id === selected.value.artifact.artifact_id)
    if (artifact) {
      selected.value = { artifact }
      activeVersionId.value = created.artifact_version_id
      await loadVersion()
    }
  } catch (exc) {
    ElMessage.error(`保存失败：${exc.message}`)
  } finally {
    saving.value = false
  }
}

async function runVerify() {
  verifying.value = true
  try {
    report.value = await props.request(`/artifact-versions/${activeVersionId.value}/verify`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) })
    detail.value.verification_status = report.value.status
    ElMessage[report.value.status === 'PASSED' ? 'success' : 'warning'](
      report.value.status === 'PASSED' ? '核验通过：没有发现对不上的地方' : `发现 ${report.value.errors} 个错误，请查看右侧清单`,
    )
    await loadCenter()
  } catch (exc) {
    ElMessage.error(`核验失败：${exc.message}`)
  } finally {
    verifying.value = false
  }
}

async function review(decision) {
  reviewing.value = true
  try {
    const result = await props.request(`/artifact-versions/${activeVersionId.value}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, note: decision === 'APPROVED' ? '人工确认可对外' : '需要补充或修订' }),
    })
    detail.value.review_status = result.review_status
    ElMessage.success(decision === 'APPROVED' ? '已审核通过' : '已标记需修订')
    await loadCenter()
    await loadVersion()
  } catch (exc) {
    ElMessage.error(`审核失败：${exc.message}`)
  } finally {
    reviewing.value = false
  }
}

async function exportVersion(fmt) {
  try {
    const response = await fetch(
      `${window.location.origin}/api/v1/artifact-versions/${activeVersionId.value}/export?fmt=${fmt}`,
      { credentials: 'include' },
    )
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.detail?.message || body.detail || '导出失败')
    }
    const blob = await response.blob()
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `${selected.value.artifact.title}_v${detail.value.version_number}.${fmt}`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(link.href)
  } catch (exc) {
    ElMessage.error(`导出失败：${exc.message}`)
  }
}

onMounted(async () => {
  await loadCenter()
  if (!props.initialArtifact) return
  const item = center.value.kinds.flatMap(k => k.artifacts).find(a => a.artifact_id === props.initialArtifact)
  if (item) await openArtifact(item)
  emit('opened')
})
watch(() => props.projectId, () => {
  selected.value = null
  report.value = null
  loadCenter()
})
</script>

<style scoped>
.artifact-center { display: flex; flex-direction: column; gap: 14px; padding-bottom: 32px; }
.ac-summary { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }
.ac-summary span { display: flex; align-items: center; justify-content: center; min-height: 34px; white-space: nowrap; padding: 6px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--panel); color: var(--muted); font-size: 11px; }
.ac-summary b { color: var(--brand-deep); font-size: 14px; margin-right: 2px; }
.ac-loading { padding: 30px; text-align: center; color: var(--muted); font-size: 12px; }
.ac-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(340px, 100%), 1fr)); gap: 12px; }
.ac-card { display: flex; flex-direction: column; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: 12px; background: #fff; }
.ac-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.ac-card-head h3 { margin: 0; font-size: 13px; }
.ac-card-head small { color: var(--muted); font-size: 11px; }
.ac-kind-code { color: var(--muted-light); font-size: 10px; letter-spacing: .03em; }
.ac-artifacts { display: flex; flex-direction: column; gap: 6px; }
.ac-artifact { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 9px 10px; border: 1px solid var(--border); border-radius: 9px; cursor: pointer; transition: border-color .15s ease, background .15s ease; }
.ac-artifact:hover, .ac-artifact.active { border-color: #b7d0c8; background: #f4f8f6; }
.ac-artifact-main { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.ac-artifact-main strong { font-size: 12px; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ac-artifact-main small { color: var(--muted); font-size: 10px; }
.ac-artifact-badges { display: flex; flex-direction: column; gap: 3px; align-items: flex-end; }
.ac-sources { border-top: 1px dashed var(--border); padding-top: 8px; }
.ac-sources-title { margin: 0 0 6px; color: var(--muted); font-size: 11px; }
.ac-source { display: flex; align-items: center; gap: 8px; width: 100%; padding: 6px 8px; border: 1px solid transparent; border-radius: 7px; background: transparent; color: var(--text); font-size: 11px; text-align: left; }
.ac-source:hover { border-color: var(--border); background: var(--panel); }
.ac-source span { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ac-source em { color: var(--brand); font-style: normal; }
.ac-detail { display: flex; flex-direction: column; gap: 10px; padding: 16px; border: 1px solid var(--border-strong); border-radius: 12px; background: #fff; }
.ac-detail-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.ac-detail-head h3 { margin: 2px 0 4px; font-size: 15px; }
.ac-detail-head small { color: var(--muted); font-size: 11px; }
.ac-detail-badges { display: flex; align-items: center; gap: 6px; }
.ac-close { color: var(--muted); background: transparent; font-size: 20px; line-height: 1; }
.ac-detail-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ac-version-select { width: 220px; }
.ac-detail-body { display: grid; grid-template-columns: minmax(0, 1fr) 330px; gap: 14px; }
.ac-editor { min-width: 0; }
.ac-detail { container-type: inline-size; }
@container (max-width: 940px) { .ac-detail-body { grid-template-columns: minmax(0, 1fr); } }
.ac-verify { border: 1px solid var(--border); border-radius: 10px; padding: 12px; background: var(--panel); }
.ac-verify h4 { margin: 0 0 8px; font-size: 12px; }
.ac-verify-summary { display: flex; flex-direction: column; gap: 2px; padding: 8px 10px; border-radius: 8px; font-size: 12px; }
.ac-verify-summary.ok { color: #1c7a5e; background: #eaf7f1; }
.ac-verify-summary.bad { color: #b45309; background: #fdf3ea; }
.ac-verify-summary small { color: inherit; opacity: .8; font-size: 10px; }
.ac-verify-counts { display: flex; flex-wrap: wrap; gap: 4px 10px; margin: 8px 0; padding: 0; list-style: none; color: var(--muted); font-size: 10px; }
.ac-verify-items { display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 0; list-style: none; max-height: 340px; overflow: auto; }
.ac-verify-items li { display: flex; gap: 6px; padding: 6px 8px; border-radius: 7px; background: #fff; border: 1px solid var(--border); font-size: 11px; }
.ac-verify-items li.error { border-color: #f3c4c4; }
.ac-verify-items li.warning { border-color: #f0dcae; }
.ac-verify-items b { display: block; color: var(--muted); font-size: 9px; letter-spacing: .02em; }
.ac-verify-items p { margin: 2px 0 0; color: var(--text); line-height: 1.5; }
.ac-verify-empty { margin: 8px 0 0; color: var(--muted); font-size: 11px; line-height: 1.6; }
@media (max-width: 540px) {
  .ac-summary { display: grid; width: 100%; grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 1180px) {
  .ac-detail-body { grid-template-columns: minmax(0, 1fr); }
}
</style>
