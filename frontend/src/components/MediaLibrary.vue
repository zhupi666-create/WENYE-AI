<script setup>
/**
 * 多媒体资料库（阶段三）
 *
 * 五类资料分区管理：文本、问卷/数据表、音频、视频、图像。一个页面承担
 * 「批量上传 / 预览 / 检索 / 编辑元数据 / 授权 / 转写 / 删除」，不把资料管理
 * 拆散到多个页面，避免「上传在这里、授权在那里」的错位。
 *
 * 三条界面上的硬约束，跟服务端一致：
 * 1. 播放走登录态 + Range 请求，界面上不存在「复制公开链接」这种入口；
 * 2. 转写前必须显式勾选「允许云端处理」，未授权时按钮直接给出原因；
 * 3. 删除是逻辑删除，原件仍保留版本记录，界面上说清楚而不是暗示「彻底消失」。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Upload } from '@element-plus/icons-vue'
import MediaResourceCard from './MediaResourceCard.vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import TranscriptEditor from './TranscriptEditor.vue'

const props = defineProps({
  api: { type: String, required: true },
  projectId: { type: String, default: '' },
})
const emit = defineEmits(['auth-expired', 'changed'])

const CATEGORY_TABS = [
  { id: '', label: '全部' },
  { id: 'document', label: '文本' },
  { id: 'table', label: '问卷 / 数据表' },
  { id: 'audio', label: '音频' },
  { id: 'video', label: '视频' },
  { id: 'image', label: '图像' },
]

const SENSITIVITY_OPTIONS = [
  { value: 'normal', label: '一般' },
  { value: 'sensitive', label: '敏感（涉个人/家族信息）' },
  { value: 'restricted', label: '受限制（不得出域）' },
]

const SOURCE_TYPES = [
  { value: 'interview', label: '访谈资料' },
  { value: 'questionnaire', label: '问卷资料' },
  { value: 'dataset', label: '数据表' },
  { value: 'literature', label: '文献资料' },
  { value: 'ich_archive', label: '非遗建档' },
  { value: 'other', label: '其他资料' },
]

const items = ref([])
const quota = ref(null)
const loading = ref(false)
const busyId = ref('')
const activeCategory = ref('')
const keyword = ref('')
const uploading = ref(false)
const uploadProgress = ref({ done: 0, total: 0, failed: [] })
const uploadType = ref('interview')
const fileInput = ref(null)
const dragActive = ref(false)

const previewOpen = ref(false)
const previewItem = ref(null)
const metaOpen = ref(false)
const metaForm = ref({ source_id: '', title: '', sensitivity: 'normal', tags: '', note: '' })
const asrOpen = ref(false)
const asrTarget = ref(null)
const asrForm = ref({ confirm_cloud: false, speaker_diarization: true, engine: '' })
const asrTask = ref(null)
const asrPolling = ref(false)
const transcriptOpen = ref(false)
const transcriptId = ref('')

const totalCount = computed(() => items.value.length)
const audioVideoCount = computed(() => countOf('audio') + countOf('video'))
const isMockAsr = computed(() => quota.value?.asr?.provider === 'mock')
const quotaPercent = computed(() => {
  if (!quota.value) return 0
  const used = Number(quota.value.total_bytes || 0)
  const limit = Number(quota.value.quota_bytes || 0)
  if (!limit) return 0
  return Math.min(100, Math.round((used / limit) * 100))
})
const quotaUsed = computed(() => formatBytes(quota.value?.total_bytes))
const quotaLimit = computed(() => formatBytes(quota.value?.quota_bytes))
const asrBudget = computed(() => quota.value?.asr_budget || null)
const asrBlockedReason = computed(() => {
  if (!asrBudget.value) return ''
  if (asrBudget.value.within_budget) return ''
  const map = {
    ASR_BUDGET_NOT_CONFIGURED: '本月识别额度尚未核定，管理员核定后才能提交',
    ASR_FREE_TIER_EXHAUSTED: '本月免费额度不足，且后付费已关闭',
    ASR_BUDGET_EXCEEDED: '本月识别额度已用尽',
  }
  return map[asrBudget.value.blocked_reason] || '本月识别额度不足'
})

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
  if (options.body && !(options.body instanceof FormData)) headers['Content-Type'] = 'application/json'
  if (method !== 'GET') headers['X-CSRF-Token'] = decodeURIComponent(csrfToken())
  const response = await fetch(props.api + path, { credentials: 'include', ...options, method, headers })
  if (response.status === 401) {
    emit('auth-expired')
    throw new Error('登录已过期，请重新登录')
  }
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(errorText(body, `请求失败（${response.status}）`))
  return body
}


const categoryCounts = computed(() => {
  const totals = {}
  for (const item of items.value) totals[item.media_category] = (totals[item.media_category] || 0) + 1
  return totals
})
const filteredItems = computed(() => {
  const needle = keyword.value.trim().toLowerCase()
  return items.value.filter(item =>
    (!activeCategory.value || item.media_category === activeCategory.value) &&
    (!needle || [item.title, item.file_name, item.note].some(text => text?.toLowerCase().includes(needle)))
  )
})
const maxBatch = computed(() => quota.value?.max_batch_files)
const fileLimit = computed(() => {
  if (!quota.value) return ''
  const { max_file_mb: media, max_document_mb: doc, max_duration_seconds: seconds } = quota.value
  const duration = seconds % 60 === 0 ? seconds / 60 + '分钟' : seconds + '秒'
  const size = media === doc ? '单份文件不超过' + media + ' MB' : '单份媒体文件不超过' + media + ' MB'
  return size + '，音视频时长不超过' + duration + '。'
})

let requestId = 0
let refreshTimer
const loadError = ref('')
async function load(pending = [], attempt = 0) {
  const project = props.projectId
  const id = ++requestId
  clearTimeout(refreshTimer)
  if (!project) return
  if (!attempt) loading.value = true
  loadError.value = ''
  try {
    const base = '/projects/' + project + '/media'
    const data = await request(base)
    if (id !== requestId) return
    items.value = data.items || []
    if (!attempt) {
      const limits = await request(base + '/quota').catch(() => null)
      if (id !== requestId) return
      quota.value = limits
    }
    // 只追踪这批新上传的媒体，避免历史缺图记录导致无限轮询。
    if (attempt < 12 && items.value.some(item => pending.includes(item.source_id) &&
        ['UPLOADED', 'PROCESSING'].includes(item.process_status))) {
      refreshTimer = setTimeout(() => load(pending, attempt + 1), Math.min(1000 * (attempt + 1), 5000))
    }
  } catch (error) {
    if (id === requestId) loadError.value = '资料加载失败：' + error.message
  } finally {
    if (id === requestId) loading.value = false
  }
}

function countOf(categoryId) {
  return categoryId ? categoryCounts.value[categoryId] || 0 : totalCount.value
}

function formatBytes(value) {
  const bytes = Number(value || 0)
  if (!bytes) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function formatDuration(ms) {
  const total = Math.round(Number(ms || 0) / 1000)
  if (!ms) return ''
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  const pad = (value) => String(value).padStart(2, '0')
  return hours ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${pad(minutes)}:${pad(seconds)}`
}

function mediaUrl(item) {
  if (!item.source_version_id) return ''
  return `${props.api}/source-versions/${item.source_version_id}/media`
}

function thumbUrl(item) {
  if (!item.thumbnail_asset_id) return ''
  return `${props.api}/media-assets/${item.thumbnail_asset_id}/stream`
}

// ------------------------------------------------------------------------ //
// 上传
// ------------------------------------------------------------------------ //

function pickFiles() {
  fileInput.value?.click()
}

function onFilePicked(event) {
  const files = Array.from(event.target.files || [])
  if (files.length) uploadFiles(files)
  event.target.value = ''
}

function onDrop(event) {
  dragActive.value = false
  const files = Array.from(event.dataTransfer?.files || [])
  if (files.length) uploadFiles(files)
}

async function uploadFiles(files) {
  if (!props.projectId) {
    ElMessage.warning('请先在「我的项目」选择一个项目')
    return
  }
  if (uploading.value) return
  if (maxBatch.value != null && files.length > maxBatch.value) {
    ElMessage.warning('单次最多上传' + maxBatch.value + '个文件，请分批上传')
    return
  }
  uploading.value = true
  uploadProgress.value = { done: 0, total: files.length, failed: [] }
  try {
    const form = new FormData()
    files.forEach((file) => form.append('files', file, file.name))
    if (uploadType.value) form.append('source_type', uploadType.value)
    const data = await request(`/projects/${props.projectId}/media/batch`, { method: 'POST', body: form })
    uploadProgress.value.failed = (data.items || []).filter((item) => !item.ok)
    const okCount = data.uploaded || 0
    const failCount = uploadProgress.value.failed.length
    if (okCount && !failCount) ElMessage.success(`已上传 ${okCount} 份资料，媒体信息将在后台更新`)
    else if (okCount && failCount) ElMessage.warning(`成功 ${okCount} 份，失败 ${failCount} 份：详见下方清单`)
    else ElMessage.error('全部文件上传失败，请检查格式与大小限制')
    const pending = (data.items || []).filter(row => row.ok && ['audio','video','image'].includes(row.media_category))
    await load(pending.map(row => row.source_id))
    emit('changed')
  } catch (error) {
    ElMessage.error('上传失败：' + error.message)
  } finally {
    uploading.value = false
  }
}

// ------------------------------------------------------------------------ //
// 预览
// ------------------------------------------------------------------------ //

function openPreview(item) {
  if (!item.allow_display || !item.source_version_id) return
  previewItem.value = item
  previewOpen.value = true
}

// ------------------------------------------------------------------------ //
// 元数据
// ------------------------------------------------------------------------ //

function openMeta(item) {
  metaForm.value = {
    source_id: item.source_id,
    title: item.title || '',
    sensitivity: item.sensitivity || 'normal',
    tags: (item.tags || []).join('、'),
    note: item.note || '',
  }
  metaOpen.value = true
}

async function saveMeta() {
  if (!metaForm.value.source_id) return
  busyId.value = metaForm.value.source_id
  try {
    await request(`/projects/${props.projectId}/sources/${metaForm.value.source_id}/metadata`, {
      method: 'PATCH',
      body: JSON.stringify({
        title: metaForm.value.title,
        sensitivity: metaForm.value.sensitivity,
        tags: metaForm.value.tags.split(/[、,，\s]+/).filter(Boolean),
        note: metaForm.value.note,
      }),
    })
    metaOpen.value = false
    ElMessage.success('元数据已保存')
    await load()
    emit('changed')
  } catch (error) {
    ElMessage.error('保存失败：' + error.message)
  } finally {
    busyId.value = ''
  }
}

async function setPolicy(item, patch, note) {
  busyId.value = item.source_id
  try {
    await request(`/projects/${props.projectId}/sources/${item.source_id}/policy`, {
      method: 'PUT',
      body: JSON.stringify({
        consent_status: patch.consent_status || item.consent_status || 'granted',
        allow_cloud: patch.allow_cloud ?? Boolean(item.allow_cloud),
        allow_llm: patch.allow_llm ?? Boolean(item.allow_llm),
        allow_display: patch.allow_display ?? Boolean(item.allow_display),
        sensitivity: item.sensitivity || 'normal',
        note: note || '在多媒体资料库中调整授权',
      }),
    })
    await load()
    emit('changed')
    return true
  } catch (error) {
    ElMessage.error('授权变更失败：' + error.message)
    return false
  } finally {
    busyId.value = ''
  }
}

async function toggleCloud(item) {
  if (!item.allow_cloud) {
    try {
      await ElMessageBox.confirm(
        '将允许「' + (item.title || item.file_name) + '」用于云端处理。请确认你已获得相应授权。授权后仍需单独提交转写。',
        '确认授权出域？',
        { confirmButtonText: '确认授权', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
  }
  const ok = await setPolicy(
    item,
    { allow_cloud: !item.allow_cloud, consent_status: item.allow_cloud ? 'revoked' : 'granted' },
    item.allow_cloud ? '撤回云端识别授权' : '确认本次识别可把音频发送至腾讯云',
  )
  if (ok) ElMessage.success(item.allow_cloud ? '已撤回云端识别授权' : '已授权云端识别')
}

async function toggleDisplay(item) {
  const ok = await setPolicy(
    item,
    { allow_display: !item.allow_display },
    item.allow_display ? '撤回展示授权：不再允许播放' : '恢复展示授权',
  )
  if (ok) {
    const action = ['audio', 'video'].includes(item.media_category) ? '播放' : '展示'
    ElMessage.success(item.allow_display ? '已关闭' + action + '（资料仍保留）' : '已恢复' + action)
  }
}

// ------------------------------------------------------------------------ //
// 转写
// ------------------------------------------------------------------------ //

function openAsr(item) {
  asrTarget.value = item
  asrForm.value = {
    confirm_cloud: Boolean(item.allow_cloud),
    speaker_diarization: true,
    engine: quota.value?.asr?.engine || '',
  }
  asrTask.value = null
  asrPolling.value = false
  asrOpen.value = true
}

async function submitAsr() {
  if (!asrTarget.value) return
  if (!asrForm.value.confirm_cloud) {
    ElMessage.warning('请先确认「本次识别会把音频发送到腾讯云」')
    return
  }
  busyId.value = asrTarget.value.source_id
  try {
    const data = await request(`/source-versions/${asrTarget.value.source_version_id}/transcriptions`, {
      method: 'POST',
      body: JSON.stringify({
        confirm_cloud: true,
        speaker_diarization: asrForm.value.speaker_diarization,
        engine: asrForm.value.engine || '',
      }),
    })
    asrTask.value = { task_id: data.task_id, status: data.status, phase: 'queued', progress: 0, asr: {} }
    ElMessage.success('已提交识别任务，正在等待云端结果')
    pollAsr()
  } catch (error) {
    ElMessage.error('提交失败：' + error.message)
  } finally {
    busyId.value = ''
  }
}

let asrTimer = null
function pollAsr() {
  if (!asrTask.value?.task_id || asrPolling.value) return
  asrPolling.value = true
  const tick = async () => {
    if (!asrTask.value?.task_id) return
    try {
      const detail = await request(`/tasks/${asrTask.value.task_id}/asr`)
      asrTask.value = detail
      if (['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(detail.status)) {
        asrPolling.value = false
        if (asrTimer) {
          clearInterval(asrTimer)
          asrTimer = null
        }
        if (detail.status === 'SUCCEEDED') {
          ElMessage.success('识别完成，可以进入转写编辑')
          await load()
          emit('changed')
        } else {
          ElMessage.error('识别失败：' + (detail.error_message || detail.error_code || '未知原因'))
        }
        return
      }
    } catch (error) {
      asrPolling.value = false
      return
    }
    asrTimer = setTimeout(tick, 4000)
  }
  tick()
}

async function cancelAsr() {
  if (!asrTask.value?.task_id) return
  try {
    await request(`/tasks/${asrTask.value.task_id}/cancel`, { method: 'POST' })
    ElMessage.success('已取消识别任务，临时访问链接同时作废')
    asrTask.value = null
  } catch (error) {
    ElMessage.error('取消失败：' + error.message)
  }
}

function openTranscript(transcriptIdValue) {
  if (!transcriptIdValue) return
  transcriptId.value = transcriptIdValue
  transcriptOpen.value = true
}

async function openLatestTranscript(item) {
  if (item.latest_transcript_id) {
    openTranscript(item.latest_transcript_id)
    return
  }
  try {
    const data = await request(`/source-versions/${item.source_version_id}/transcripts`)
    const first = (data.items || [])[0]
    if (!first) {
      ElMessage.warning('这份资料还没有转写稿，请先提交识别')
      return
    }
    openTranscript(first.transcript_id)
  } catch (error) {
    ElMessage.error('读取转写稿失败：' + error.message)
  }
}

// ------------------------------------------------------------------------ //
// 删除
// ------------------------------------------------------------------------ //

async function removeItem(item) {
  try {
    await ElMessageBox.confirm(
      `将删除「${item.title || item.file_name}」。删除后该资料不再参与识别与播放，但版本记录与已生成的转写稿仍保留在项目里，便于溯源。`,
      '确认删除这份资料？',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  busyId.value = item.source_id
  try {
    await request(`/projects/${props.projectId}/sources/${item.source_id}`, { method: 'DELETE' })
    ElMessage.success('已删除（逻辑删除，原始版本仍可追溯）')
    await load()
    emit('changed')
  } catch (error) {
    ElMessage.error('删除失败：' + error.message)
  } finally {
    busyId.value = ''
  }
}

function resetView() {
  ++requestId
  clearTimeout(refreshTimer)
  clearTimeout(asrTimer)
  previewOpen.value = metaOpen.value = asrOpen.value = transcriptOpen.value = false
  asrTask.value = null
  items.value = []
  quota.value = null
}
watch(() => props.projectId, () => {
  resetView()
  activeCategory.value = keyword.value = ''
  uploadProgress.value.failed = []
  load()
}, { immediate: true })
onBeforeUnmount(resetView)
</script>

<template>
  <div class="media-library">
    <div class="ml-head">
      <div class="ml-intro">
        <h2>多媒体资料库</h2>
        <p>统一管理文本、问卷、音频、视频与图像资料。</p>
        <p>音视频上传后自动探测时长并生成缩略图，保留原始文件。</p>
      </div>
      <div class="ml-summary">
        <span>资料总数 <b>{{ totalCount }}</b></span>
        <span>可转写 <b>{{ audioVideoCount }}</b></span>
        <span v-if="quota">已用容量 <b>{{ quotaUsed }}</b></span>
      </div>
    </div>

    <div v-if="quota" class="ml-quota">
      <div class="ml-quota-copy">
        <span>项目存储 {{ quotaPercent }}% · 共 {{ quotaLimit }}</span>
        <span v-if="asrBudget">本月转写剩余 {{ asrBudget.remaining_minutes }} / {{ asrBudget.monthly_minute_cap }} 分钟</span>
        <span v-if="asrBlockedReason" class="ml-quota-warn">{{ asrBlockedReason }}</span>
      </div>
      <div class="ml-quota-bar"><i :style="{ width: quotaPercent + '%' }" :class="{ warn: quotaPercent >= 85 }"></i></div>
      <p v-if="isMockAsr" class="ml-quota-warn">当前为模拟识别，转写文本不来自录音内容，不得作为研究证据引用。</p>
      <p v-else-if="!quota.asr?.enabled" class="ml-quota-warn">语音识别服务未开启。</p>
    </div>
    <div v-else-if="!loading && !loadError" class="ml-quota-warn">无法读取存储及上传限制。<button class="ml-btn" @click="load()">重试</button></div>

    <div class="ml-toolbar">
      <div class="ml-tabs" role="group" aria-label="资料分类筛选">
        <button v-for="tab in CATEGORY_TABS" :key="tab.id || 'all'" type="button" class="ml-tab"
          :aria-pressed="activeCategory === tab.id" @click="activeCategory = tab.id">
          {{ tab.label }} <span>{{ countOf(tab.id) }}</span>
        </button>
      </div>
      <input v-model="keyword" class="ml-search" type="search" maxlength="200"
        aria-label="搜索资料" placeholder="搜索标题、文件名或备注" />
    </div>

    <div class="ml-dropzone" :class="{ active: dragActive, busy: uploading }"
      @dragover.prevent="dragActive = true" @dragleave.prevent="dragActive = false" @drop.prevent="onDrop">
      <button type="button" class="ml-dropzone-main" :disabled="uploading" @click="pickFiles">
        <Upload aria-hidden="true" />
        <span>
          <strong>{{ uploading ? '正在上传…' : '将文件拖拽至此，或点击选择文件' }}</strong>
          <span v-if="quota">{{ fileLimit }}</span>
          <span v-if="quota">
            <template v-if="maxBatch != null">单次最多上传{{ maxBatch }}个文件；</template>文本与数据表无需转码<template v-if="quota.max_document_mb != null && quota.max_document_mb !== quota.max_file_mb">，单份上限{{ quota.max_document_mb }} MB</template>。
          </span>
          <span v-if="quota && !quota.upload_enabled" class="ml-quota-warn">当前仅开放文本及数据表上传。</span>
        </span>
      </button>
      <div class="ml-dropzone-actions">
        <input ref="fileInput" type="file" multiple hidden @change="onFilePicked" />
        <select v-model="uploadType" aria-label="上传资料分类" class="ml-select" :disabled="uploading">
          <option v-for="option in SOURCE_TYPES" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
        <button type="button" class="ml-btn primary" :disabled="uploading" @click="pickFiles">{{ uploading ? '上传中…' : '选择文件' }}</button>
      </div>
    </div>
    <ul v-if="uploadProgress.failed.length" class="ml-failures">
      <li v-for="(row, index) in uploadProgress.failed" :key="index">
        <span>{{ row.file_name }}</span><span>{{ row.message || row.error_code }}</span>
      </li>
    </ul>
    <div v-if="loading" class="ml-empty">正在读取资料…</div>
    <div v-else-if="loadError" class="ml-empty">{{ loadError }} <button class="ml-btn" @click="load()">重试</button></div>
    <div v-else-if="!filteredItems.length" class="ml-empty">
      {{ keyword ? '没有匹配的资料，请换个关键词或清空搜索框。' : '暂无资料，可在上方选择文件上传。' }}
    </div>
    <ul v-else class="ml-grid">
      <MediaResourceCard v-for="item in filteredItems" :key="item.source_version_id || item.source_id"
        :item="item" :busy="busyId === item.source_id" :media-url="mediaUrl(item)" :thumbnail-url="thumbUrl(item)"
        :size="formatBytes(item.size_bytes)" :duration="formatDuration(item.duration_ms)"
        @preview="openPreview(item)" @transcribe="openAsr(item)" @transcript="openLatestTranscript(item)"
        @metadata="openMeta(item)" @cloud="toggleCloud(item)" @display="toggleDisplay(item)" @remove="removeItem(item)" />
    </ul>

    <!-- 预览 -->
    <el-dialog v-model="previewOpen" :title="previewItem?.title || previewItem?.file_name || '预览'" width="min(760px, 94vw)" destroy-on-close>
      <div v-if="previewItem" class="ml-preview">
        <audio v-if="previewItem.media_category === 'audio'" :src="mediaUrl(previewItem)" controls autoplay preload="metadata" />
        <video v-else-if="previewItem.media_category === 'video'" :src="mediaUrl(previewItem)" controls autoplay preload="metadata" />
        <img v-else :src="mediaUrl(previewItem)" :alt="previewItem.title" />
        <p class="ml-preview-note">
          预览仅限登录后访问，链接不可转发。可在“更多”中关闭展示或播放。
        </p>
      </div>
    </el-dialog>

    <!-- 元数据 -->
    <el-dialog v-model="metaOpen" title="编辑资料元数据" width="min(560px, 94vw)">
      <div class="ml-field">
        <label>标题</label>
        <el-input v-model="metaForm.title" placeholder="例如：2024-05 张师傅访谈录音（第一场）" />
      </div>
      <div class="ml-field">
        <label>敏感级别</label>
        <el-select v-model="metaForm.sensitivity" style="width: 100%">
          <el-option v-for="option in SENSITIVITY_OPTIONS" :key="option.value" :label="option.label" :value="option.value" />
        </el-select>
      </div>
      <div class="ml-field">
        <label>标签（用顿号或逗号分隔）</label>
        <el-input v-model="metaForm.tags" placeholder="例如：竹编、师徒口述、方言" />
      </div>
      <div class="ml-field">
        <label>备注</label>
        <el-input v-model="metaForm.note" type="textarea" :autosize="{ minRows: 3, maxRows: 8 }" resize="none" />
      </div>
      <template #footer>
        <button type="button" class="ml-btn ghost" @click="metaOpen = false">取消</button>
        <button type="button" class="ml-btn primary" :disabled="Boolean(busyId)" @click="saveMeta">保存</button>
      </template>
    </el-dialog>

    <!-- 转写 -->
    <el-dialog v-model="asrOpen" title="提交语音识别" width="min(620px, 94vw)">
      <div v-if="asrTarget" class="ml-asr">
        <p class="ml-asr-file">{{ asrTarget.title || asrTarget.file_name }}</p>
        <p class="ml-asr-hint">
          识别会把<strong>从原片提取的单声道音频</strong>发送到腾讯云，只用于本次转写；原始录像不出域。
          回源用的是单次短时链接，任务一结束立即失效。
        </p>
        <label class="ml-asr-check">
          <el-checkbox v-model="asrForm.confirm_cloud" />
          <span>我确认本次识别可把音频发送到腾讯云（云端处理授权）</span>
        </label>
        <label class="ml-asr-check">
          <el-checkbox v-model="asrForm.speaker_diarization" />
          <span>区分说话人（用于多受访者访谈）</span>
        </label>
        <p v-if="asrBlockedReason" class="ml-asr-blocked">{{ asrBlockedReason }}</p>
        <p v-else-if="asrBudget" class="ml-asr-budget">
          本次预计 {{ asrBudget.estimated_minutes }} 分钟，本月剩余 {{ asrBudget.remaining_minutes }} 分钟；
          {{ asrBudget.allow_postpaid ? '允许后付费' : '不自动转后付费' }}。
        </p>

        <div v-if="asrTask" class="ml-task">
          <div class="ml-task-head">
            <strong>{{ asrTask.status === 'SUCCEEDED' ? '识别完成' : asrTask.status === 'FAILED' ? '识别失败' : '正在识别' }}</strong>
            <span>{{ asrTask.phase }}</span>
          </div>
          <div class="ml-task-bar"><i :style="{ width: (asrTask.progress || 0) + '%' }"></i></div>
          <small v-if="asrTask.asr?.poll_count">已轮询 {{ asrTask.asr.poll_count }} 次 · 供应商状态 {{ asrTask.asr.status }}</small>
          <small v-if="asrTask.error_message" class="ml-task-error">{{ asrTask.error_message }}</small>
          <div class="ml-task-actions">
            <button v-if="asrTask.status === 'SUCCEEDED'" type="button" class="ml-btn primary" @click="openTranscript(asrTask.asr?.transcript_id)">进入转写编辑</button>
            <button v-if="['QUEUED', 'RUNNING'].includes(asrTask.status)" type="button" class="ml-btn ghost" @click="cancelAsr">取消任务</button>
          </div>
        </div>
      </div>
      <template #footer>
        <button type="button" class="ml-btn ghost" @click="asrOpen = false">关闭</button>
        <button
          type="button"
          class="ml-btn primary"
          :disabled="Boolean(busyId) || Boolean(asrBlockedReason) || !asrForm.confirm_cloud"
          @click="submitAsr"
        >
          {{ busyId ? '提交中…' : '提交识别' }}
        </button>
      </template>
    </el-dialog>

    <!-- 转写编辑 -->
    <el-dialog v-model="transcriptOpen" fullscreen :title="'转写稿编辑'" destroy-on-close class="ml-transcript-dialog">
      <TranscriptEditor v-if="transcriptOpen" :api="api" :project-id="projectId" :transcript-id="transcriptId" @auth-expired="$emit('auth-expired')" @changed="load()" />
    </el-dialog>
  </div>
</template>

<style scoped>
.media-library {
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: 20px;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.6;
}
.media-library p { margin: 0; }
.ml-head, .ml-toolbar, .ml-dropzone { display: flex; align-items: center; justify-content: space-between; gap: 12px 18px; flex-wrap: wrap; }
.ml-intro h2 { color: var(--brand-deep); margin: 0 0 6px; font-size: 18px; font-weight: 600; }
.ml-intro p, .ml-dropzone-main span { text-wrap: balance; }
.ml-summary, .ml-quota-copy { display: flex; flex-wrap: wrap; gap: 6px 16px; }
.ml-summary { margin-left: auto; }
.ml-summary span { white-space: nowrap; }
.ml-summary b { color: var(--brand-deep); font-size: 16px; font-weight: 600; margin-left: 3px; }
.ml-quota { display: grid; gap: 8px; padding: 12px 16px; background: #f6f9f8; border-radius: 10px; }
.ml-quota-copy { justify-content: space-between; }
.ml-quota-warn { color: #97540e; }
.ml-quota-bar { height: 5px; background: #dfeae6; border-radius: 10px; overflow: hidden; }
.ml-quota-bar i { display: block; height: 100%; background: var(--brand); border-radius: inherit; }
.ml-quota-bar i.warn { background: #b45309; }
.ml-tabs { display: flex; flex-wrap: wrap; gap: 6px; }
.ml-tab { display: inline-flex; align-items: center; gap: 5px; padding: 6px 11px; color: var(--brand-deep); background: white; border: 1px solid #dce6e1; border-radius: 999px; font-size: 13px; white-space: nowrap; }
.ml-tab:hover { border-color: var(--brand); }
.ml-tab[aria-pressed="true"] { color: white; background: var(--brand-deep); border-color: var(--brand-deep); }
.ml-tab span { font-variant-numeric: tabular-nums; font-size: 12px; }
.ml-search, .ml-select, .ml-btn { height: 36px; padding: 0 12px; font-size: 13px; color: var(--text); background: white; border: 1px solid var(--border-strong); border-radius: 7px; }
.ml-search { width: clamp(182px, 22cqw, 270px); margin-left: auto; min-width: 0; }
.ml-dropzone { padding: 16px; border: 1px dashed #a7c8bb; border-radius: 10px; background: #f8fbfa; }
.ml-dropzone.active { background: var(--brand-soft); border-color: var(--brand); }
.ml-dropzone-main { flex: 1 1 480px; min-width: 0; padding: 0; display: flex; align-items: center; gap: 14px; background: transparent; color: inherit; font: inherit; text-align: left; }
.ml-dropzone-main svg { width: 30px; flex: none; color: var(--brand); }
.ml-dropzone-main span { display: block; }
.ml-dropzone-main strong { display: block; margin-bottom: 4px; color: var(--brand-deep); font-size: 15px; font-weight: 600; }
.ml-dropzone-actions { display: flex; gap: 8px; margin-left: auto; max-width: 100%; }
.ml-select { min-width: 0; }
.ml-dropzone-actions .ml-select { flex: 1; }
.ml-btn { white-space: nowrap; }
.ml-btn.primary { background: var(--brand); border-color: var(--brand); color: white; }
.ml-btn.primary:hover:not(:disabled) { background: var(--brand-hover); }
.ml-btn:disabled, .ml-dropzone.busy { opacity: .65; cursor: not-allowed; }
.ml-failures { list-style: none; padding: 12px; margin: 0; background: #fff7ed; color: #9a3412; border-radius: 8px; overflow-wrap: anywhere; }
.ml-failures li { display: flex; justify-content: space-between; gap: 12px; }
.ml-empty { padding: 24px 0; text-align: center; }
.ml-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); grid-auto-rows: 1fr; gap: 16px; margin: 0; padding: 0; list-style: none; }
@container (max-width: 975px) {
  .ml-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container (max-width: 727px) {
  .ml-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .ml-summary { margin-left: 0; }
  .ml-toolbar { gap: 10px; }
  .ml-search { flex: 1 1 160px; }
  .ml-tab { padding-inline: 8px; }
}
@container (max-width: 479px) {
  .ml-grid { grid-template-columns: minmax(0, 1fr); }
  .ml-dropzone { padding: 12px; }
  .ml-dropzone-main { align-items: flex-start; gap: 8px; }
  .ml-dropzone-main svg { width: 21px; }
  .ml-dropzone-actions { width: 100%; }
  .ml-select { flex: 1; padding-inline: 5px; }
}
.ml-preview { display: flex; flex-direction: column; gap: 10px; }
.ml-preview audio, .ml-preview video, .ml-preview img { display: block; width: 100%; max-height: 65vh; object-fit: contain; border-radius: 8px; background: #f0f4f2; }
.ml-preview-note { margin: 0; color: var(--muted); font-size: 14px; line-height: 1.6; }
.ml-field { display: flex; flex-direction: column; gap: 5px; margin-bottom: 12px; }
.ml-field label { color: #334155; font-size: 11.5px; font-weight: 600; }
.ml-asr { display: flex; flex-direction: column; gap: 9px; }
.ml-asr-file { margin: 0; overflow-wrap: anywhere; color: #1e293b; font-size: 12.5px; font-weight: 600; }
.ml-asr-hint { margin: 0; color: var(--muted); font-size: 11.5px; line-height: 1.7; }
.ml-asr-check { display: flex; align-items: center; gap: 8px; color: #334155; font-size: 11.5px; }
.ml-asr-budget { margin: 0; color: var(--muted); font-size: 11px; }
.ml-asr-blocked { margin: 0; color: #b45309; font-size: 11.5px; }
.ml-task { padding: 10px; background: var(--panel); border: 1px solid var(--border); border-radius: 8px; }
.ml-task-head { display: flex; align-items: center; justify-content: space-between; color: #334155; font-size: 11.5px; }
.ml-task-head span { color: var(--muted); font-size: 10.5px; }
.ml-task-bar { height: 4px; margin: 7px 0; background: #e8eeec; border-radius: 999px; overflow: hidden; }
.ml-task-bar i { display: block; height: 100%; background: var(--brand); transition: width .3s ease; }
.ml-task small { color: var(--muted); font-size: 10.5px; }
.ml-task-error { display: block; color: #b91c1c; }
.ml-task-actions { display: flex; gap: 7px; margin-top: 8px; }
.ml-transcript-dialog :deep(.el-dialog__body) { padding: 0; }
</style>
