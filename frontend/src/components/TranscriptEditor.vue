<script setup>
/**
 * 转写稿编辑（阶段三）
 *
 * 三栏布局：左侧版本与审核、中间句级编辑、右侧词级与定位信息。
 *
 * 产品语义（与服务端一致，界面上不做过度承诺）：
 * 1. **自动转写稿是原始证据**，不能直接审核通过，只能在其上做人工修订；
 * 2. 任何「保存」都生成新版本，旧版本的句子序号永远指向当时的内容；
 * 3. 方言转译是独立版本线，不覆盖原文；
 * 4. 说话人只显示「说话人 N」或人工设定的角色别名，不引导填真实姓名；
 * 5. 导出（txt/md/srt/vtt/json）不改变任何版本状态。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

const props = defineProps({
  api: { type: String, required: true },
  projectId: { type: String, default: '' },
  transcriptId: { type: String, default: '' },
})
const emit = defineEmits(['auth-expired', 'changed'])

const KIND_LABEL = { asr_raw: '自动转写', manual_revision: '人工修订', dialect_translation: '方言转译' }
const REVIEW_LABEL = {
  DRAFT: '草稿',
  PENDING_REVIEW: '待核验',
  APPROVED: '已审核',
  NEEDS_REVISION: '需返修',
}
const EXPORT_FORMATS = [
  { id: 'txt', label: '纯文本' },
  { id: 'md', label: 'Markdown' },
  { id: 'srt', label: 'SRT 字幕' },
  { id: 'vtt', label: 'WebVTT' },
  { id: 'json', label: 'JSON（含时间轴）' },
]

const currentId = ref(props.transcriptId)
const transcript = ref(null)
const loading = ref(false)
const saving = ref(false)
const editing = ref(false)
const drafts = ref({})
const activeOrdinal = ref(0)
const activeSegment = ref(null)
const currentMs = ref(0)
const audioEl = ref(null)
const playing = ref(false)
const speakerOpen = ref(false)
const speakerDraft = ref({})
const translationOpen = ref(false)
const translationText = ref('')
const translationNote = ref('')
const revisionNote = ref('')
const exporting = ref('')

const segments = computed(() => transcript.value?.segments || [])
const siblings = computed(() => transcript.value?.siblings || [])
const isRaw = computed(() => transcript.value?.transcript_kind === 'asr_raw')

// 识别来源必须写在稿件最显眼处：模拟适配器的文本不是录音里的话，
// 一旦被当成真实访谈引用，就是伪造证据。
const sourceBadge = computed(() => {
  const provider = String(transcript.value?.provider || '').toLowerCase()
  if (provider === 'tencent') return { text: '腾讯云真实识别', cls: 'real' }
  if (provider === 'mock') return { text: '模拟数据 · 不得作为研究证据', cls: 'mock' }
  return { text: provider ? `来源 ${provider}` : '来源未标注', cls: 'unknown' }
})
const reviewStatus = computed(() => transcript.value?.review_status || '')
const mediaUrl = computed(() =>
  transcript.value?.source_version_id
    ? `${props.api}/source-versions/${transcript.value.source_version_id}/media`
    : '',
)
const speakerLabels = computed(() => {
  const seen = new Set()
  for (const item of segments.value) {
    if (item.speaker_label) seen.add(item.speaker_label)
  }
  return Array.from(seen).sort()
})
const activeWords = computed(() => activeSegment.value?.words || [])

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
  const headers = { ...(options.headers || {}) }
  if (options.body) headers['Content-Type'] = 'application/json'
  if (method !== 'GET') headers['X-CSRF-Token'] = decodeURIComponent(csrfToken())
  const response = await fetch(props.api + path, { credentials: 'include', ...options, method, headers })
  if (response.status === 401) {
    emit('auth-expired')
    throw new Error('登录已过期，请重新登录')
  }
  if (options.raw) return response
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(errorText(body, `请求失败（${response.status}）`))
  return body
}

async function load() {
  if (!currentId.value) {
    transcript.value = null
    return
  }
  loading.value = true
  editing.value = false
  drafts.value = {}
  activeOrdinal.value = 0
  activeSegment.value = null
  try {
    transcript.value = await request(`/transcripts/${currentId.value}`)
    const aliases = transcript.value?.speaker_aliases || {}
    speakerDraft.value = { ...aliases }
  } catch (error) {
    ElMessage.error('转写稿加载失败：' + error.message)
    transcript.value = null
  } finally {
    loading.value = false
  }
}

function kindLabel(kind) {
  return KIND_LABEL[kind] || kind || '转写稿'
}

function reviewLabel(status) {
  return REVIEW_LABEL[status] || status || '未知'
}

function speakerName(segment) {
  const aliases = transcript.value?.speaker_aliases || {}
  const label = segment.speaker_label
  if (!label) return '未标注说话人'
  if (aliases[label]) return aliases[label]
  return `说话人 ${Number.isNaN(Number(label)) ? label : Number(label) + 1}`
}

function formatMs(ms) {
  const total = Math.max(0, Math.round(Number(ms || 0) / 1000))
  const pad = (value) => String(value).padStart(2, '0')
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  return hours ? `${pad(hours)}:${pad(minutes)}:${pad(seconds)}` : `${pad(minutes)}:${pad(seconds)}`
}

function seekTo(ms) {
  currentMs.value = Number(ms || 0)
  const player = audioEl.value
  if (!player) return
  try {
    player.currentTime = Math.max(0, Number(ms || 0) / 1000)
  } catch {
    /* 元数据未就绪时忽略，播放器会在 loadedmetadata 后重新定位 */
  }
}

function selectSegment(segment) {
  activeOrdinal.value = segment.ordinal
  activeSegment.value = segment
  seekTo(segment.start_ms)
}

function onTimeUpdate(event) {
  const ms = Number(event.target?.currentTime || 0) * 1000
  currentMs.value = ms
  const current = segments.value.find((item) => ms >= item.start_ms && ms < item.end_ms)
  if (current && current.ordinal !== activeOrdinal.value) {
    activeOrdinal.value = current.ordinal
    activeSegment.value = current
  }
}

function togglePlay() {
  const player = audioEl.value
  if (!player) return
  if (player.paused) {
    player.play().catch(() => ElMessage.warning('浏览器拦截了自动播放，请再点一次播放'))
  } else {
    player.pause()
  }
}

function onPlayState() {
  playing.value = !audioEl.value?.paused
}

function nudge(deltaMs) {
  seekTo(Math.max(0, currentMs.value + deltaMs))
}

// ------------------------------------------------------------------------ //
// 编辑与保存
// ------------------------------------------------------------------------ //

function startEdit() {
  const next = {}
  for (const item of segments.value) {
    next[item.ordinal] = { text: item.text, speaker_label: item.speaker_label || '' }
  }
  drafts.value = next
  revisionNote.value = ''
  editing.value = true
}

function cancelEdit() {
  editing.value = false
  drafts.value = {}
}

function draftChanged(segment) {
  return drafts.value[segment.ordinal]?.text !== segment.text ||
    (drafts.value[segment.ordinal]?.speaker_label || '') !== (segment.speaker_label || '')
}

async function saveRevision() {
  const edits = segments.value
    .filter((item) => draftChanged(item))
    .map((item) => ({
      ordinal: item.ordinal,
      text: drafts.value[item.ordinal].text,
      speaker_label: drafts.value[item.ordinal].speaker_label,
    }))
  if (!edits.length) {
    ElMessage.info('没有检测到修改')
    return
  }
  saving.value = true
  try {
    const created = await request(`/transcripts/${currentId.value}/revisions`, {
      method: 'POST',
      body: JSON.stringify({ edits, note: revisionNote.value }),
    })
    ElMessage.success(`已保存为人工修订 v${created.version_number}（原稿保持不变）`)
    editing.value = false
    emit('changed')
    transcript.value = await request(`/transcripts/${created.transcript_id}`)
    speakerDraft.value = { ...(transcript.value?.speaker_aliases || {}) }
  } catch (error) {
    ElMessage.error('保存失败：' + error.message)
  } finally {
    saving.value = false
  }
}

async function approve(status) {
  if (isRaw.value) {
    ElMessage.warning('自动转写稿是原始证据，不能直接审核通过；请先保存一版人工修订稿再核验')
    return
  }
  try {
    await request(`/transcripts/${currentId.value}/approve`, {
      method: 'POST',
      body: JSON.stringify({ status, note: revisionNote.value }),
    })
    ElMessage.success(status === 'APPROVED' ? '已标记为审核通过' : '已标记为需返修')
    await load()
    emit('changed')
  } catch (error) {
    ElMessage.error('审核失败：' + error.message)
  }
}

// ------------------------------------------------------------------------ //
// 说话人
// ------------------------------------------------------------------------ //

function openSpeakers() {
  speakerDraft.value = { ...(transcript.value?.speaker_aliases || {}) }
  speakerOpen.value = true
}

async function saveSpeakers() {
  saving.value = true
  try {
    const cleaned = {}
    for (const [key, value] of Object.entries(speakerDraft.value)) {
      if (String(value || '').trim()) cleaned[key] = String(value).trim()
    }
    await request(`/transcripts/${currentId.value}/speakers`, {
      method: 'PATCH',
      body: JSON.stringify({ aliases: cleaned }),
    })
    speakerOpen.value = false
    ElMessage.success('说话人别名已保存（只用于显示，不改动原始说话人编号）')
    await load()
    emit('changed')
  } catch (error) {
    ElMessage.error('保存失败：' + error.message)
  } finally {
    saving.value = false
  }
}

// ------------------------------------------------------------------------ //
// 方言转译
// ------------------------------------------------------------------------ //

function openTranslation() {
  translationText.value = segments.value.map((item) => item.text).join('\n')
  translationNote.value = ''
  translationOpen.value = true
}

async function saveTranslation() {
  const lines = translationText.value.split('\n').map((line) => line.trim())
  const payload = segments.value.map((item, index) => ({
    start_ms: item.start_ms,
    end_ms: item.end_ms,
    speaker_label: item.speaker_label,
    text: lines[index] || item.text,
  }))
  saving.value = true
  try {
    const created = await request(`/transcripts/${currentId.value}/translations`, {
      method: 'POST',
      body: JSON.stringify({ segments: payload, note: translationNote.value }),
    })
    translationOpen.value = false
    ElMessage.success(`已保存为方言转译 v${created.version_number}（独立版本，不覆盖原文）`)
    emit('changed')
    await load()
  } catch (error) {
    ElMessage.error('保存失败：' + error.message)
  } finally {
    saving.value = false
  }
}

// ------------------------------------------------------------------------ //
// 导出
// ------------------------------------------------------------------------ //

async function exportAs(format) {
  exporting.value = format
  try {
    const response = await request(`/transcripts/${currentId.value}/export?format=${format}`, { raw: true })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(errorText(body, `导出失败（${response.status}）`))
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${currentId.value}.${format}`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
    ElMessage.success('已导出，转写稿版本状态未受影响')
  } catch (error) {
    ElMessage.error(error.message)
  } finally {
    exporting.value = ''
  }
}

function switchVersion(id) {
  if (id === currentId.value) return
  currentId.value = id
  load()
}

watch(
  () => props.transcriptId,
  (value) => {
    currentId.value = value
    load()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  const player = audioEl.value
  if (player) {
    player.pause()
    player.src = ''
  }
})
</script>

<template>
  <div class="transcript-editor">
    <div v-if="loading" class="te-empty">正在读取转写稿…</div>
    <div v-else-if="!transcript" class="te-empty">
      <span>▤</span>
      <strong>没有可编辑的转写稿</strong>
      <small>先在多媒体资料库提交一次语音识别，识别完成后会自动生成自动转写稿。</small>
    </div>

    <template v-else>
      <header class="te-head">
        <div class="te-head-main">
          <div class="te-title">
            <strong>{{ kindLabel(transcript.transcript_kind) }}</strong>
            <span class="te-version">v{{ transcript.version_number }}</span>
            <span class="te-status" :class="reviewStatus.toLowerCase()">{{ reviewLabel(reviewStatus) }}</span>
            <span v-if="isRaw" class="te-lock" title="自动转写稿只读">原始证据 · 只读</span>
            <span class="te-source" :class="sourceBadge.cls">{{ sourceBadge.text }}</span>
          </div>
          <small class="te-sub">
            {{ transcript.segment_count }} 句 · {{ transcript.char_count }} 字 · 引擎 {{ transcript.engine_model || '—' }} ·
            语言 {{ transcript.language }} · {{ sourceBadge.text }}
          </small>
        </div>
        <div class="te-head-actions">
          <button type="button" class="te-btn" @click="openSpeakers">说话人别名</button>
          <button type="button" class="te-btn" @click="openTranslation">方言转译</button>
          <button v-if="!editing" type="button" class="te-btn primary" @click="startEdit">编辑正文</button>
          <template v-else>
            <button type="button" class="te-btn ghost" :disabled="saving" @click="cancelEdit">放弃修改</button>
            <button type="button" class="te-btn primary" :disabled="saving" @click="saveRevision">
              {{ saving ? '保存中…' : '保存为新版本' }}
            </button>
          </template>
        </div>
      </header>

      <div class="te-body">
        <!-- 左：版本与审核 -->
        <aside class="te-side">
          <section class="te-panel">
            <h4>播放与定位</h4>
            <audio
              ref="audioEl"
              :src="mediaUrl"
              preload="metadata"
              @timeupdate="onTimeUpdate"
              @play="onPlayState"
              @pause="onPlayState"
              @loadedmetadata="seekTo(activeSegment ? activeSegment.start_ms : 0)"
            ></audio>
            <div class="te-player">
              <button type="button" class="te-play" @click="togglePlay">{{ playing ? '❚❚' : '▶' }}</button>
              <button type="button" class="te-nudge" title="后退 3 秒" @click="nudge(-3000)">−3s</button>
              <button type="button" class="te-nudge" title="前进 3 秒" @click="nudge(3000)">+3s</button>
              <span class="te-clock">{{ formatMs(currentMs) }}</span>
            </div>
            <p class="te-hint">点任意一句即可跳到该处；播放时会自动高亮当前句。</p>
          </section>

          <section class="te-panel">
            <h4>版本线</h4>
            <ul class="te-versions">
              <li v-for="item in siblings" :key="item.transcript_id" :class="{ active: item.transcript_id === currentId }">
                <button type="button" @click="switchVersion(item.transcript_id)">
                  <strong>{{ kindLabel(item.transcript_kind) }} v{{ item.version_number }}</strong>
                  <small>{{ reviewLabel(item.review_status) }}</small>
                </button>
              </li>
            </ul>
            <p class="te-hint">
              三类稿件各自成线：自动转写 → 人工修订 → 方言转译。保存只新增版本，旧版本始终可回溯。
            </p>
          </section>

          <section class="te-panel">
            <h4>核验与导出</h4>
            <div v-if="isRaw" class="te-notice">
              这是自动转写稿，属于原始证据。核验请在人工修订稿上完成——直接修改会破坏可追溯性。
            </div>
            <template v-else>
              <textarea
                v-model="revisionNote"
                class="te-note"
                rows="2"
                placeholder="核验意见（会随审核状态一起保存）"
              ></textarea>
              <div class="te-review-actions">
                <button type="button" class="te-btn primary" :disabled="saving" @click="approve('APPROVED')">审核通过</button>
                <button type="button" class="te-btn" :disabled="saving" @click="approve('NEEDS_REVISION')">标记需返修</button>
              </div>
            </template>
            <div class="te-exports">
              <button
                v-for="format in EXPORT_FORMATS"
                :key="format.id"
                type="button"
                class="te-export"
                :disabled="Boolean(exporting)"
                @click="exportAs(format.id)"
              >
                {{ exporting === format.id ? '导出中…' : format.label }}
              </button>
            </div>
          </section>
        </aside>

        <!-- 中：句级正文 -->
        <main class="te-main">
          <div v-if="editing" class="te-editbar">
            <span>正在编辑：修改会存成新的人工修订版本，自动转写稿不会被覆盖。</span>
            <input v-model="revisionNote" placeholder="本次修改说明（可选）" />
          </div>
          <ol class="te-segments">
            <li
              v-for="segment in segments"
              :key="segment.segment_id"
              class="te-segment"
              :class="{ active: segment.ordinal === activeOrdinal }"
            >
              <button type="button" class="te-time" @click="selectSegment(segment)">
                {{ formatMs(segment.start_ms) }}
              </button>
              <div class="te-segment-body">
                <div class="te-speaker">
                  <span>{{ speakerName(segment) }}</span>
                  <em>{{ segment.end_ms - segment.start_ms }} ms</em>
                </div>
                <textarea
                  v-if="editing"
                  v-model="drafts[segment.ordinal].text"
                  class="te-text-input"
                  rows="2"
                ></textarea>
                <p v-else class="te-text" @click="selectSegment(segment)">{{ segment.text }}</p>
                <div v-if="editing" class="te-speaker-edit">
                  <label>说话人编号</label>
                  <input v-model="drafts[segment.ordinal].speaker_label" placeholder="例如 0 / 1" />
                </div>
              </div>
            </li>
          </ol>
        </main>

        <!-- 右：词级与来源 -->
        <aside class="te-side">
          <section class="te-panel">
            <h4>当前句</h4>
            <template v-if="activeSegment">
              <p class="te-active-text">{{ activeSegment.text }}</p>
              <p class="te-hint">
                {{ formatMs(activeSegment.start_ms) }} – {{ formatMs(activeSegment.end_ms) }} ·
                第 {{ activeSegment.ordinal }} 句 · {{ speakerName(activeSegment) }}
              </p>
              <div v-if="activeWords.length" class="te-words">
                <div v-for="(word, index) in activeWords" :key="index" class="te-word">
                  <span>{{ word.word }}</span>
                  <em>{{ formatMs(word.start_ms) }}</em>
                </div>
              </div>
              <p v-else class="te-hint">这句没有词级时间戳（供应商只返回了句级结果）。</p>
            </template>
            <p v-else class="te-hint">点左侧任意一句，这里会显示词级时间戳与定位信息。</p>
          </section>

          <section class="te-panel">
            <h4>来源与授权</h4>
            <ul class="te-meta">
              <li><span>来源版本</span><em>{{ transcript.source_version_id }}</em></li>
              <li><span>父版本</span><em>{{ transcript.parent_transcript_id || '—（首版）' }}</em></li>
              <li v-if="transcript.provider_task_ref"><span>供应商任务</span><em>{{ transcript.provider_task_ref }}</em></li>
              <li><span>审核人</span><em>{{ transcript.reviewed_by || '未审核' }}</em></li>
            </ul>
            <p class="te-hint">
              音频按来源资料的<strong>「云端处理授权」</strong>发送给识别服务；转写文本若要再送大模型，另需<strong>「模型处理授权」</strong>，撤权后立即失效。
            </p>
          </section>
        </aside>
      </div>

      <el-dialog v-model="speakerOpen" title="说话人别名" width="520px">
        <p class="te-dialog-hint">
          只设置<strong>角色别名</strong>（访谈者、受访者 A、传承人甲…）。系统不会自动推断真实身份，也不建议在这里填写姓名与联系方式。
        </p>
        <div v-for="label in speakerLabels" :key="label" class="te-speaker-row">
          <span>编号 {{ label }}</span>
          <input v-model="speakerDraft[label]" :placeholder="`说话人 ${Number(label) + 1}`" />
        </div>
        <template #footer>
          <button type="button" class="te-btn ghost" @click="speakerOpen = false">取消</button>
          <button type="button" class="te-btn primary" :disabled="saving" @click="saveSpeakers">保存</button>
        </template>
      </el-dialog>

      <el-dialog v-model="translationOpen" title="保存方言转译" width="720px">
        <p class="te-dialog-hint">
          逐行对应原句（共 {{ segments.length }} 行）。保存后是**独立版本**，原文与人工修订稿都不受影响。
        </p>
        <textarea v-model="translationText" class="te-translation" rows="14"></textarea>
        <input v-model="translationNote" class="te-translation-note" placeholder="转译说明（例如：方言词「细汉」写作「小时候」）" />
        <template #footer>
          <button type="button" class="te-btn ghost" @click="translationOpen = false">取消</button>
          <button type="button" class="te-btn primary" :disabled="saving" @click="saveTranslation">
            {{ saving ? '保存中…' : '保存为转译版本' }}
          </button>
        </template>
      </el-dialog>
    </template>
  </div>
</template>

<style scoped>
.transcript-editor { display: flex; flex-direction: column; height: 100%; min-height: 0; background: var(--workspace); }
.te-empty { display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 60px 20px; color: var(--muted); font-size: 12px; }
.te-empty span { font-size: 22px; color: var(--muted-light); }
.te-empty strong { color: #334155; font-size: 13px; }
.te-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 11px 16px; border-bottom: 1px solid var(--border); }
.te-title { display: flex; align-items: center; gap: 8px; }
.te-title strong { color: var(--brand-deep); font-size: 13.5px; font-weight: 650; }
.te-version { padding: 1px 7px; color: var(--brand); background: var(--brand-soft); border-radius: 999px; font-size: 10.5px; font-weight: 600; }
.te-status { padding: 1px 7px; border-radius: 999px; font-size: 10.5px; }
.te-status.draft { color: #92400e; background: #fef3c7; }
.te-status.pending_review { color: #92400e; background: #fef3c7; }
.te-status.approved { color: #166534; background: #dcfce7; }
.te-status.needs_revision { color: #9f1239; background: #ffe4e6; }
.te-lock { padding: 1px 7px; color: var(--muted); background: #f1f5f9; border-radius: 999px; font-size: 10px; }
.te-sub { display: block; margin-top: 4px; color: var(--muted); font-size: 10.5px; }
.te-head-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.te-btn { padding: 5px 11px; color: #334155; background: #fff; border: 1px solid var(--border); border-radius: 6px; font-size: 11.5px; cursor: pointer; }
.te-btn:hover:not(:disabled) { border-color: var(--border-strong); background: #f8fafc; }
.te-btn:disabled { color: var(--muted-light); cursor: not-allowed; }
.te-btn.primary { color: #fff; background: var(--brand); border-color: var(--brand); font-weight: 600; }
.te-btn.ghost { color: var(--muted); }
.te-body { display: grid; grid-template-columns: 244px minmax(0, 1fr) 264px; gap: 0; flex: 1; min-height: 0; }
.te-side { display: flex; flex-direction: column; gap: 9px; padding: 10px; overflow-y: auto; background: var(--panel); }
.te-side:first-child { border-right: 1px solid var(--border); }
.te-side:last-child { border-left: 1px solid var(--border); }
.te-panel { padding: 9px 10px; background: #fff; border: 1px solid var(--border); border-radius: 8px; }
.te-panel h4 { margin: 0 0 7px; color: var(--brand-deep); font-size: 11.5px; font-weight: 650; }
.te-panel audio { display: none; }
.te-player { display: flex; align-items: center; gap: 6px; }
.te-play { width: 30px; height: 30px; color: #fff; background: var(--brand); border-radius: 50%; font-size: 12px; }
.te-nudge { padding: 4px 7px; color: #334155; background: #fff; border: 1px solid var(--border); border-radius: 5px; font-size: 10.5px; }
.te-clock { margin-left: auto; color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.te-hint { margin: 7px 0 0; color: var(--muted); font-size: 10px; line-height: 1.65; }
.te-versions { display: flex; flex-direction: column; gap: 4px; margin: 0; padding: 0; list-style: none; }
.te-versions button { display: flex; align-items: center; justify-content: space-between; width: 100%; padding: 5px 7px; color: #334155; background: #fff; border: 1px solid var(--border); border-radius: 6px; font-size: 11px; cursor: pointer; text-align: left; }
.te-versions li.active button { border-color: var(--brand); background: var(--brand-soft); font-weight: 600; }
.te-versions small { color: var(--muted); font-size: 9.5px; }
.te-notice { padding: 7px 9px; color: #92400e; background: #fffbeb; border: 1px solid #fde68a; border-radius: 6px; font-size: 10.5px; line-height: 1.65; }
.te-note { width: 100%; padding: 6px 8px; color: #334155; border: 1px solid var(--border); border-radius: 6px; font-size: 11px; resize: vertical; }
.te-review-actions { display: flex; gap: 6px; margin-top: 6px; }
.te-exports { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
.te-export { padding: 3px 8px; color: var(--brand); background: #fff; border: 1px solid var(--border-strong); border-radius: 5px; font-size: 10.5px; cursor: pointer; }
.te-export:disabled { color: var(--muted-light); cursor: not-allowed; }
.te-main { display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.te-editbar { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 7px 14px; color: #92400e; background: #fffbeb; border-bottom: 1px solid #fde68a; font-size: 10.5px; }
.te-editbar input { flex: 1; max-width: 340px; padding: 4px 8px; border: 1px solid #fde68a; border-radius: 5px; font-size: 11px; }
.te-segments { flex: 1; margin: 0; padding: 8px 14px 24px; list-style: none; overflow-y: auto; }
.te-segment { display: grid; grid-template-columns: 58px minmax(0, 1fr); gap: 9px; padding: 7px 8px; border-radius: 7px; border: 1px solid transparent; }
.te-segment:hover { background: #fafcfb; }
.te-segment.active { background: var(--brand-soft); border-color: #cfe1da; }
.te-time { align-self: flex-start; padding: 2px 0; color: var(--brand); background: transparent; font-size: 10.5px; font-variant-numeric: tabular-nums; cursor: pointer; }
.te-segment-body { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.te-speaker { display: flex; align-items: center; gap: 8px; color: var(--brand-deep); font-size: 10.5px; font-weight: 600; }
.te-speaker em { color: var(--muted-light); font-style: normal; font-weight: 400; }
.te-text { margin: 0; color: #1e293b; font-size: 13px; line-height: 1.75; cursor: pointer; }
.te-text-input { width: 100%; padding: 6px 8px; color: #1e293b; border: 1px solid var(--border-strong); border-radius: 6px; font-size: 13px; line-height: 1.7; resize: vertical; }
.te-speaker-edit { display: flex; align-items: center; gap: 7px; }
.te-speaker-edit label { color: var(--muted); font-size: 10px; }
.te-speaker-edit input { width: 90px; padding: 3px 7px; border: 1px solid var(--border); border-radius: 5px; font-size: 11px; }
.te-active-text { margin: 0; color: #1e293b; font-size: 12.5px; line-height: 1.75; }
.te-words { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
.te-word { display: flex; flex-direction: column; padding: 3px 6px; background: var(--brand-soft); border-radius: 5px; }
.te-word span { color: var(--brand-deep); font-size: 11px; }
.te-word em { color: var(--muted); font-style: normal; font-size: 9px; }
.te-meta { display: flex; flex-direction: column; gap: 4px; margin: 0; padding: 0; list-style: none; }
.te-meta li { display: flex; justify-content: space-between; gap: 8px; font-size: 10.5px; }
.te-meta span { color: var(--muted); }
.te-meta em { max-width: 55%; overflow: hidden; color: #334155; font-style: normal; text-overflow: ellipsis; white-space: nowrap; }
.te-dialog-hint { margin: 0 0 12px; color: var(--muted); font-size: 11.5px; line-height: 1.7; }
.te-speaker-row { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.te-speaker-row span { width: 76px; color: #334155; font-size: 11.5px; }
.te-speaker-row input { flex: 1; padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px; font-size: 11.5px; }
.te-translation { width: 100%; padding: 8px 10px; color: #1e293b; border: 1px solid var(--border); border-radius: 7px; font-size: 12.5px; line-height: 1.8; resize: vertical; }
.te-translation-note { width: 100%; margin-top: 9px; padding: 6px 9px; border: 1px solid var(--border); border-radius: 6px; font-size: 11.5px; }
</style>
