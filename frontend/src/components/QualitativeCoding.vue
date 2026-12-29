<template>
  <div class="qc-workspace">
    <!-- 顶部：会话配置 -->
    <div class="qc-config">
      <div v-if="!embedded" class="qc-config-row">
        <span class="field-label">方法取向</span>
        <button
          v-for="m in methodOptions"
          :key="m.value"
          type="button"
          class="qc-chip"
          :class="{ active: config.method_orientation === m.value }"
          @click="config.method_orientation = m.value; loadCodebook()"
        >{{ m.label }}</button>
      </div>
      <div v-if="!embedded" class="qc-config-row">
        <span class="field-label">编码策略</span>
        <button
          v-for="s in strategyOptions"
          :key="s.value"
          type="button"
          class="qc-chip"
          :class="{ active: config.coding_strategy === s.value }"
          @click="config.coding_strategy = s.value"
        >{{ s.label }}</button>
        <span class="field-label qc-gap">认识论立场</span>
        <input v-model="config.epistemological_stance" class="qc-text-input" placeholder="realist / constructivist / critical" />
        <label class="qc-check"><input v-model="config.second_coder_available" type="checkbox" /> 有独立第二编码者</label>
      </div>
      <div v-if="!embedded" class="qc-config-row">
        <span class="field-label">参与分析的转写稿</span>
        <el-select v-model="config.source_version_ids" multiple collapse-tags placeholder="选择人工校订通过的转写稿" class="qc-source-select">
          <el-option v-for="s in sourceOptions" :key="s.id" :label="s.label" :value="s.id" />
        </el-select>
        <span class="field-label qc-gap">研究问题</span>
        <input v-model="config.research_question" class="qc-text-input" placeholder="可选：本次分析聚焦的问题" />
        <span class="field-label qc-gap">每窗字符数</span>
        <input v-model.number="config.window_max_chars" type="number" min="0" step="100" class="qc-num-input" />
      </div>
      <div class="qc-config-actions">
        <button v-if="!embedded" type="button" class="primary-button" :disabled="busy" @click="startSession">{{ session ? '重新建会话' : '新建会话' }}</button>
        <button v-if="session" type="button" class="secondary-button" :disabled="busy || !config.source_version_ids.length" @click="generate()">AI 生成编码</button>
        <button v-if="session && hasFailedWindows" type="button" class="secondary-button" :disabled="busy" @click="retryFailed">重试失败窗口</button>
        <button v-if="session" type="button" class="secondary-button" @click="exportReport">导出报告</button>
      </div>
      <div v-if="session && progress" class="qc-progress">
        <span>计划 {{ progressWindowCount }} 窗 · 完成 {{ completedWindowCount }} 窗 · 失败 {{ failedWindowCount }} 窗</span>
        <span class="qc-scope">计划 {{ progress.planned_scope?.segment_ids?.length || 0 }} 段 / 实际 {{ progress.completed_scope?.segment_ids?.length || 0 }} 段</span>
        <span class="qc-status">{{ statusLabel(progress.status) }}</span>
      </div>
      <p v-if="notice" class="qc-notice">{{ notice }}</p>
    </div>

    <!-- 编码手册 -->
    <div v-if="session" class="qc-codebook">
      <div class="qc-section-head">
        <h4>编码手册 <span class="qc-badge">{{ codebook.current_version ? 'v' + codebook.current_version : '未创建' }}</span></h4>
        <button type="button" class="secondary-button" @click="saveCodebook">保存编码手册</button>
      </div>
      <div class="qc-code-list">
        <div v-for="(code, i) in codebook.codes" :key="i" class="qc-code-card">
          <input v-model="code.code_key" class="qc-code-key" placeholder="编码编号" />
          <input v-model="code.name" class="qc-code-name" placeholder="代码名称" />
          <textarea v-model="code.definition" class="qc-code-def" placeholder="定义（2-4句，说明概念范围）"></textarea>
        </div>
        <button type="button" class="qc-add-code" @click="codebook.codes.push({ code_key: '', name: '', definition: '', inclusion: '', exclusion: '' })">＋ 添加代码</button>
      </div>
    </div>

    <!-- 三栏工作台：原文 / 编码 / 主题 -->
    <div v-if="session" class="qc-columns">
      <!-- 左：原文 -->
      <div class="qc-col qc-col-text">
        <div class="qc-section-head"><h4>原文（转写稿）</h4><small>{{ textSegments.length }} 段</small></div>
        <div class="qc-segments">
          <div v-for="seg in textSegments" :key="seg.segment_id" class="qc-segment" :class="{ highlighted: hoveredSegment === seg.segment_id }" @click="selectSegment(seg)">
            <div class="qc-seg-meta"><span class="qc-speaker">{{ seg.speaker_display }}</span><span class="qc-time">{{ seg.start_ms }}-{{ seg.end_ms }}ms</span></div>
            <p class="qc-seg-text">{{ seg.text }}</p>
          </div>
        </div>
      </div>

      <!-- 中：编码 -->
      <div class="qc-col qc-col-code">
        <div class="qc-section-head"><h4>编码</h4><small>{{ entries.length }} 条</small></div>
        <div class="qc-entries">
          <div v-for="e in entries" :key="e.entry_id" class="qc-entry" :class="e.review_status.toLowerCase()">
            <div class="qc-entry-head">
              <span class="qc-code-tag">{{ e.code_key }}</span>
              <span class="qc-status">{{ statusLabel(e.review_status) }}</span>
            </div>
            <p class="qc-quote">“{{ e.quote }}”</p>
            <small class="qc-evid">{{ sourceOptions.find(s => s.id === e.source_version_id)?.label || '转写资料' }} · {{ e.start_ms == null ? '定位待核验' : (e.start_ms / 1000) + ' 秒' }}</small>
            <div class="qc-entry-actions">
              <button type="button" class="qc-action accept" @click="review(e.entry_id, 'accept')">接受</button>
              <button type="button" class="qc-action edit" @click="review(e.entry_id, 'edit')">修改</button>
              <button type="button" class="qc-action reject" @click="review(e.entry_id, 'reject')">拒绝</button>
            </div>
          </div>
          <p v-if="!entries.length" class="qc-empty">尚无编码，点击「AI 生成编码」或手动录入。</p>
        </div>
      </div>

      <!-- 右：主题 + 备忘录 -->
      <div class="qc-col qc-col-theme">
        <div class="qc-section-head"><h4>主题</h4><small>{{ themes.length }} 个</small></div>
        <div class="qc-themes">
          <div v-for="t in themes" :key="t.theme_key" class="qc-theme">
            <div class="qc-theme-head"><strong>{{ t.theme_key }} {{ t.name }}</strong><span class="qc-status">{{ statusLabel(t.review_status) }}</span></div>
            <AnalysisMarkdown :text="t.summary" />
            <details v-if="t.thick_description"><summary>厚描</summary><AnalysisMarkdown :text="t.thick_description" /></details>
            <div class="qc-entry-actions">
              <button type="button" class="qc-action accept" @click="reviewTheme(t.theme_id, 'APPROVED')">审核通过</button>
              <button type="button" class="qc-action reject" @click="reviewTheme(t.theme_id, 'NEEDS_REVISION')">需修订</button>
            </div>
          </div>
          <p v-if="!themes.length" class="qc-empty">尚无主题。</p>
        </div>
        <div class="qc-section-head"><h4>备忘录</h4></div>
        <div class="qc-memos">
          <div v-for="m in memos" :key="m.memo_key" class="qc-memo"><AnalysisMarkdown :text="m.content" /></div>
          <p v-if="!memos.length" class="qc-empty">尚无备忘录。</p>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { reactive, ref, computed, onMounted, defineProps, defineEmits } from 'vue'
import AnalysisMarkdown from './AnalysisMarkdown.vue'

const props = defineProps({
  embedded:Boolean,
  projectId: { type: String, default: '' },
  request: { type: Function, required: true },
  sources: { type: Array, default: () => [] },
})

const emit = defineEmits(['message'])

const methodOptions = [
  { value: 'thematic_analysis', label: '主题分析' },
  { value: 'constructivist_grounded_theory', label: '建构主义扎根理论' },
  { value: 'framework_analysis', label: '框架分析' },
]
const strategyOptions = [
  { value: 'inductive', label: '归纳' },
  { value: 'deductive', label: '演绎' },
  { value: 'hybrid', label: '混合' },
]

const config = reactive({
  method_orientation: 'thematic_analysis',
  coding_strategy: 'hybrid',
  epistemological_stance: 'constructivist',
  second_coder_available: false,
  source_version_ids: [],
  research_question: '',
  window_max_chars: 1200,
})

const session = ref(null)
const progress = ref(null)
const storageKey = computed(() => 'wenye_qc_session_' + (props.projectId || 'none'))
const progressWindows = computed(() => progress.value?.windows || [])
const progressWindowCount = computed(() => progressWindows.value.length)
const completedWindowCount = computed(() => progressWindows.value.filter((w) => w.status === 'SUCCEEDED').length)
const failedWindowCount = computed(() => progressWindows.value.filter((w) => w.status !== 'SUCCEEDED').length)
const hasFailedWindows = computed(() => progressWindowCount.value > 0 && failedWindowCount.value > 0)
const codebook = reactive({ codebook_id: '', current_version: 0, codes: [] })
const entries = ref([])
const themes = ref([])
const memos = ref([])
const textSegments = ref([])
const hoveredSegment = ref('')
const busy = ref(false)
const notice = ref('')
const sourceOptions = ref([])

function statusLabel(s) {
  return { PENDING: '待裁决', ACCEPTED: '已接受', EDITED: '已修改', REJECTED: '已拒绝', APPROVED: '已审核', NEEDS_REVISION: '需修订' }[s] || s
}

function postJson(path, body) {
  // request() 直接把 options 交给 fetch，必须显式声明 JSON，否则 FastAPI 收到的是文本，返回 422。
  return props.request(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

async function loadCodebook() {
  if (!props.projectId) return
  try {
    const r = await props.request('/projects/' + props.projectId + '/codebooks/' + config.method_orientation)
    codebook.codebook_id = r.codebook_id
    codebook.current_version = r.current_version
    codebook.codes = r.codes.map((c) => ({ ...c }))
  } catch (e) { notice.value = '编码手册加载失败：' + e.message }
}

async function startSession() {
  if (!config.source_version_ids.length) { notice.value = '请先选择参与分析的转写稿'; return }
  busy.value = true
  try {
    const body = {
      method_orientation: config.method_orientation,
      coding_strategy: config.coding_strategy,
      epistemological_stance: config.epistemological_stance,
      second_coder_available: config.second_coder_available,
      source_version_ids: config.source_version_ids,
      codebook_id: codebook.codebook_id,
      window_max_chars: Number(config.window_max_chars) || 0,
      analysis_scope_note: config.research_question || '',
    }
    const r = await postJson('/projects/' + props.projectId + '/coding-sessions', body)
    session.value = r
    localStorage.setItem(storageKey.value, r.session_id)
    notice.value = '会话已就绪'
    await refreshSession()
    emit('message', '编码会话已建立')
  } catch (e) { notice.value = '会话建立失败：' + e.message } finally { busy.value = false }
}

async function refreshSession() {
  if (!session.value) return
  const sid = session.value.session_id
  try {
    const [ent, th, me, seg, detail] = await Promise.all([
      props.request('/coding-sessions/' + sid + '/entries'),
      props.request('/coding-sessions/' + sid + '/themes'),
      props.request('/coding-sessions/' + sid + '/memos'),
      props.request('/coding-sessions/' + sid + '/segments'),
      props.request('/coding-sessions/' + sid),
    ])
    entries.value = ent.items || []
    themes.value = th.items || []
    memos.value = me.items || []
    textSegments.value = seg.items || []
    session.value = detail
    progress.value = detail.generation_progress || null
  } catch (e) { notice.value = e.message }
}

async function generate(retry = false) {
  if (session.value.method_orientation !== config.method_orientation ||
      JSON.stringify(session.value.source_version_ids) !== JSON.stringify(config.source_version_ids)) {
    notice.value = '方法或资料已变化，请重新建会话后生成。'
    return
  }
  busy.value = true
  try {
    const body = {
      research_question: config.research_question,
      codebook_id: codebook.codebook_id,
      retry_failed: retry,
      max_model_calls: 30,
    }
    const url = '/coding-sessions/' + session.value.session_id + (retry ? '/generate/retry' : '/generate')
    const r = await postJson(url, body)
    // 生成结果已由服务端经契约与证据校验自动落库；页面只负责刷新显示。
    await Promise.all([refreshSession(), loadCodebook()])
    const p = r.analysis_progress || {}
    notice.value = r.idempotent_hit
      ? '本次提交与已有生成相同，未重复落库'
      : `已落库待审核 ${r.persistence?.entries_created || 0} 条编码、${p.synthesis?.themes_created_or_updated || 0} 个主题；完成 ${p.completed_scope?.segment_ids?.length || 0}/${p.planned_scope?.segment_ids?.length || 0} 段`
    emit('message', 'AI 编码已自动保存，请人工裁决')
  } catch (e) { notice.value = '生成失败：' + e.message } finally { busy.value = false }
}

async function retryFailed() {
  await generate(true)
}

async function reviewTheme(themeId, status) {
  try {
    await postJson('/themes/' + themeId + '/review', { review_status: status })
    await refreshSession()
    emit('message', '主题审核状态已保存')
  } catch (e) { notice.value = '主题审核失败：' + e.message }
}

async function review(entryId, action) {
  try {
    await postJson('/coding-entries/' + entryId + '/review', { action })
    await refreshSession()
  } catch (e) { notice.value = e.message }
}

async function saveCodebook() {
  if (!codebook.codebook_id) { await loadCodebook(); if (!codebook.codebook_id) { notice.value = '无法创建编码手册'; return } }
  try {
    const r = await postJson('/codebooks/' + codebook.codebook_id + '/versions', { codes: codebook.codes, change_summary: '编码手册更新' })
    codebook.current_version = r.current_version
    emit('message', '编码手册已保存 v' + r.current_version)
  } catch (e) { notice.value = e.message }
}

async function exportReport() {
  try {
    const r = await props.request('/coding-sessions/' + session.value.session_id + '/export?fmt=markdown')
    const blob = new Blob([r.content], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = '质性分析报告.md'
    a.click()
    URL.revokeObjectURL(url)
  } catch (e) { notice.value = e.message }
}

function selectSegment(seg) {
  hoveredSegment.value = seg.segment_id
  notice.value = '已选中第 ' + seg.ordinal + ' 段'
}

async function execute(plan) {
  session.value=null
  Object.assign(config,plan.options,{method_orientation:plan.method, research_question:plan.question,
    source_version_ids:plan.source_version_ids, coding_strategy:plan.options.coding_strategy==='auto' ?
      (plan.method==='framework_analysis'?'deductive':'inductive') : plan.options.coding_strategy})
  await loadCodebook()
  await startSession()
  if(session.value) await generate()
}
defineExpose({execute})
onMounted(async () => {
  if(props.embedded) return
  const options = await Promise.all(props.sources.map(async (s) => {
    const id = s.source_version_id || s.id
    const { items } = await props.request('/source-versions/' + id + '/transcripts')
    if (items?.some(t => t.review_status === 'APPROVED' && t.provider !== 'mock')) {
      return { id, label: (s.title || s.file_name || '访谈') + '（已审核）' }
    }
  })).catch(() => [])
  sourceOptions.value = options.filter(Boolean)
  if (!sourceOptions.value.length) notice.value = '暂无可用的已审核转写稿。文档访谈请使用上方分析方法，音视频请先转写、校订并审核。'
  await loadCodebook()
  // 刷新后恢复上次会话：编码、主题、备忘录、原文与逐窗进度都从服务端重新读取。
  const savedId = localStorage.getItem(storageKey.value)
  if (savedId) {
    try {
      const detail = await props.request('/coding-sessions/' + savedId)
      session.value = detail
      config.source_version_ids = detail.source_version_ids || []
      config.method_orientation = detail.method_orientation || config.method_orientation
      config.coding_strategy = detail.coding_strategy || config.coding_strategy
      config.window_max_chars = detail.window_max_chars || 0
      await loadCodebook()
      await refreshSession()
    } catch (e) {
      localStorage.removeItem(storageKey.value)
      notice.value = '上次会话已失效，请重新选择资料'
    }
  }
})
</script>

<style scoped>
.qc-workspace { display: flex; flex-direction: column; gap: 14px; }
.qc-config { padding: 14px; background: #fff; border: 1px solid #dce5e2; border-radius: 10px; }
.qc-config-row { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; }
.field-label { color: #64748b; font-size: 12px; white-space: nowrap; }
.qc-gap { margin-left: 12px; }
.qc-chip { padding: 5px 12px; border: 1px solid #d3e4de; border-radius: 6px; background: #fff; color: #475569; font-size: 12px; cursor: pointer; }
.qc-chip.active { background: #ddeadf; color: #246b63; border-color: #b7d0c8; font-weight: 600; }
.qc-text-input { flex: 1; min-width: 160px; padding: 6px 10px; border: 1px solid #dce5e2; border-radius: 6px; font-size: 12px; }
.qc-num-input { width: 96px; padding: 6px 8px; border: 1px solid #dce5e2; border-radius: 6px; font-size: 12px; }
.qc-progress { display: flex; gap: 16px; align-items: center; margin-top: 10px; padding: 7px 10px; background: #f4f8f6; border: 1px solid #dce5e2; border-radius: 7px; font-size: 11px; color: #475569; }
.qc-scope { color: #246b63; }
.qc-check { display: flex; align-items: center; gap: 5px; font-size: 12px; color: #475569; }
.qc-source-select { flex: 1; min-width: 240px; }
.qc-config-actions { display: flex; gap: 10px; }
.qc-notice { margin: 10px 0 0; color: #b45309; font-size: 12px; }
.qc-codebook { padding: 14px; background: #f8fafb; border: 1px solid #dce5e2; border-radius: 10px; }
.qc-section-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.qc-section-head h4 { margin: 0; font-size: 13px; color: #334155; }
.qc-badge { margin-left: 6px; padding: 2px 7px; background: #e6f1ed; color: #246b63; border-radius: 10px; font-size: 11px; }
.qc-code-list { display: flex; flex-wrap: wrap; gap: 10px; }
.qc-code-card { flex: 1 1 260px; padding: 10px; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; }
.qc-code-key { width: 100%; margin-bottom: 6px; padding: 4px 8px; border: 1px solid #dce5e2; border-radius: 5px; font-size: 12px; font-weight: 600; color: #246b63; }
.qc-code-name { width: 100%; margin-bottom: 6px; padding: 4px 8px; border: 1px solid #dce5e2; border-radius: 5px; font-size: 12px; }
.qc-code-def { width: 100%; min-height: 48px; padding: 6px 8px; border: 1px solid #dce5e2; border-radius: 5px; font-size: 12px; resize: vertical; }
.qc-add-code { margin-top: 10px; padding: 6px 12px; border: 1px dashed #b7d0c8; border-radius: 6px; background: transparent; color: #246b63; font-size: 12px; cursor: pointer; }
.qc-columns { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
.qc-col { padding: 12px; background: #fff; border: 1px solid #dce5e2; border-radius: 10px; min-height: 320px; overflow-y: auto; }
.qc-segments, .qc-entries, .qc-themes, .qc-memos { display: flex; flex-direction: column; gap: 8px; }
.qc-segment { padding: 8px; border: 1px solid #edf2f0; border-radius: 7px; cursor: pointer; }
.qc-segment.highlighted { border-color: #246b63; background: #f4f8f6; }
.qc-seg-meta { display: flex; gap: 8px; margin-bottom: 4px; }
.qc-speaker { font-size: 11px; font-weight: 600; color: #246b63; }
.qc-time { font-size: 10px; color: #94a3b8; }
.qc-seg-text { margin: 0; font-size: 12px; color: #334155; line-height: 1.6; }
.qc-entry { padding: 8px; border: 1px solid #edf2f0; border-radius: 7px; }
.qc-entry.accepted { border-left: 3px solid #246b63; }
.qc-entry.edited { border-left: 3px solid #b45309; }
.qc-entry.rejected { border-left: 3px solid #dc2626; opacity: .6; }
.qc-entry-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; }
.qc-code-tag { padding: 2px 7px; background: #e6f1ed; color: #246b63; border-radius: 5px; font-size: 11px; font-weight: 600; }
.qc-status { font-size: 10px; color: #64748b; }
.qc-quote { margin: 4px 0; font-size: 12px; color: #334155; }
.qc-evid { font-size: 10px; color: #94a3b8; }
.qc-entry-actions { display: flex; gap: 6px; margin-top: 6px; }
.qc-action { padding: 3px 8px; border: 1px solid #dce5e2; border-radius: 5px; background: #fff; font-size: 11px; cursor: pointer; }
.qc-action.accept { color: #246b63; border-color: #b7d0c8; }
.qc-action.reject { color: #dc2626; border-color: #fecaca; }
.qc-theme { padding: 8px; border: 1px solid #e2e8f0; border-radius: 7px; }
.qc-theme-head { display: flex; justify-content: space-between; margin-bottom: 4px; font-size: 12px; color: #334155; }
.qc-thick { margin: 4px 0 0; font-size: 11px; color: #64748b; font-style: italic; }
.qc-memo { padding: 8px; background: #f8fafb; border: 1px solid #edf2f0; border-radius: 7px; }
.qc-memo strong { font-size: 12px; color: #334155; }
.qc-memo p { margin: 4px 0 0; font-size: 11px; color: #64748b; }
.qc-empty { color: #94a3b8; font-size: 12px; text-align: center; padding: 20px 0; }
</style>
