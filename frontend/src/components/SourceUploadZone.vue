<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  api: { type: String, required: true },
  projectId: { type: String, default: '' },
  defaultType: { type: String, default: 'other' },
  showTypeSelect: { type: Boolean, default: true },
  compact: { type: Boolean, default: false },
  hint: { type: String, default: '' },
})
const emit = defineEmits(['uploaded', 'auth-expired'])

const ACCEPT = '.txt,.md,.csv,.xlsx,.xls,.docx,.pdf'
const ALLOWED = ['txt', 'md', 'markdown', 'csv', 'xlsx', 'xls', 'docx', 'pdf']
const TYPE_OPTIONS = [
  { label: '自动识别', value: 'auto' },
  { label: '访谈资料', value: 'interview' },
  { label: '问卷数据', value: 'questionnaire' },
  { label: '文献资料', value: 'literature' },
  { label: '其他资料', value: 'other' },
]

const inputRef = ref(null)
const dragging = ref(false)
const files = ref([])
const sourceType = ref(props.defaultType === 'auto' ? 'auto' : props.defaultType)
const uploading = computed(() => files.value.some((item) => ['queued', 'uploading', 'processing'].includes(item.status)))
let sequence = 0
let running = false

function csrfToken() {
  return document.cookie.split('; ').find((item) => item.startsWith('wenye_csrf='))?.split('=')[1] || ''
}

function detailMessage(body, fallback) {
  const detail = body?.detail
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object') return detail.message || detail.error_code || fallback
  if (Array.isArray(detail) && detail.length) return detail[0]?.msg || fallback
  return fallback
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function apiRequest(path, options = {}) {
  const headers = new Headers(options.headers || {})
  const csrf = csrfToken()
  if (csrf) headers.set('X-CSRF-Token', decodeURIComponent(csrf))
  return fetch(props.api + path, { ...options, headers, credentials: 'include' }).then(async (response) => {
    const body = await response.json().catch(() => ({}))
    if (response.status === 401) emit('auth-expired')
    if (!response.ok) throw new Error(detailMessage(body, response.statusText || `请求失败（${response.status}）`))
    return body
  })
}

function uploadRequest(form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', props.api + '/projects/' + encodeURIComponent(props.projectId) + '/sources')
    xhr.withCredentials = true
    const csrf = csrfToken()
    if (csrf) xhr.setRequestHeader('X-CSRF-Token', decodeURIComponent(csrf))
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total) onProgress(Math.min(70, Math.max(2, Math.round((event.loaded / event.total) * 70))))
    }
    xhr.onerror = () => reject(new Error('网络中断，上传未完成'))
    xhr.onabort = () => reject(new Error('上传已取消'))
    xhr.onload = () => {
      let body = {}
      try { body = JSON.parse(xhr.responseText || '{}') } catch { body = {} }
      if (xhr.status === 401) emit('auth-expired')
      if (xhr.status >= 200 && xhr.status < 300) { resolve(body); return }
      reject(new Error(detailMessage(body, `上传失败（HTTP ${xhr.status}）`)))
    }
    xhr.send(form)
  })
}

function inferType(file) {
  if (sourceType.value !== 'auto') return sourceType.value
  const name = String(file?.name || '').toLowerCase()
  if (/\.(csv|xlsx|xls)$/.test(name)) return 'questionnaire'
  if (/访谈|interview|transcript|录音|口述/.test(name)) return 'interview'
  if (/文献|literature|论文|报告|review/.test(name)) return 'literature'
  return 'other'
}

function sizeText(bytes) {
  if (!bytes) return '大小未知'
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
  return (bytes / 1024 / 1024).toFixed(1) + ' MB'
}

function statusText(item) {
  const labels = { queued: '排队中', uploading: '上传中', processing: '解析中', ready: '已就绪', failed: '失败' }
  return labels[item.status] || item.status
}

function openDialog() {
  inputRef.value?.click()
}

function handleInput(event) {
  const list = Array.from(event.target.files || [])
  event.target.value = ''
  addFiles(list)
}

function handleDrop(event) {
  dragging.value = false
  addFiles(Array.from(event.dataTransfer?.files || []))
}

function handleDragOver() {
  if (!props.projectId) return
  dragging.value = true
}

function addFiles(list) {
  if (!props.projectId) { addFailedBatch(list, '请先选择研究项目后上传资料'); return }
  if (!list.length) return
  list.forEach((file) => {
    const extension = String(file.name || '').split('.').pop()?.toLowerCase() || ''
    const item = {
      id: `upload_${Date.now()}_${sequence++}`,
      file,
      name: file.name,
      size: file.size,
      status: 'queued',
      progress: 0,
      message: '等待上传',
      sourceId: '',
    }
    if (!ALLOWED.includes(extension)) {
      item.status = 'failed'
      item.message = `不支持的文件类型：.${extension || '未知'}（支持 PDF、Word、TXT、Markdown、CSV、Excel）`
    }
    files.value.push(item)
  })
  runQueue()
}

function addFailedBatch(list, message) {
  list.forEach((file) => {
    files.value.push({ id: `upload_${Date.now()}_${sequence++}`, file, name: file.name, size: file.size, status: 'failed', progress: 0, message, sourceId: '' })
  })
}

async function runQueue() {
  if (running) return
  running = true
  try {
    for (const item of files.value.filter((entry) => entry.status === 'queued')) {
      await uploadOne(item)
    }
  } finally { running = false }
}

async function waitForTask(taskId, item) {
  for (let index = 0; index < 600; index += 1) {
    const task = await apiRequest('/tasks/' + taskId)
    const taskProgress = Number(task.progress || 0)
    if (item.status === 'processing') {
      item.progress = Math.min(98, 72 + Math.round(taskProgress * 0.26))
      item.message = `解析中${taskProgress ? ' · ' + taskProgress + '%' : ''}`
    }
    if (['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(task.status)) {
      if (task.status !== 'SUCCEEDED') {
        throw new Error(task.error_message || (task.status === 'CANCELLED' ? '解析任务已取消' : '资料解析失败'))
      }
      return task
    }
    await sleep(900)
  }
  throw new Error('解析超时，请稍后在资料列表中查看处理状态')
}

async function uploadOne(item) {
  if (!props.projectId) {
    item.status = 'failed'
    item.message = '请先选择研究项目后上传资料'
    return
  }
  const projectId = props.projectId
  item.status = 'uploading'
  item.progress = 2
  item.message = '上传中'
  try {
    const form = new FormData()
    form.append('file', item.file)
    form.append('source_type', inferType(item.file))
    form.append('title', item.name.replace(/\.[^/.]+$/, ''))
    const source = await uploadRequest(form, (percent) => {
      item.progress = percent
      item.message = `上传中 · ${percent}%`
    })
    if (projectId !== props.projectId) throw new Error('上传期间已切换项目，请在当前项目中重新上传')
    item.sourceId = source.source_id
    item.status = 'processing'
    item.progress = 74
    item.message = '解析中'
    if (source.latest_version_id) {
      const task = await apiRequest('/source-versions/' + source.latest_version_id + '/process', { method: 'POST' })
      if (task?.task_id) await waitForTask(task.task_id, item)
    }
    item.status = 'ready'
    item.progress = 100
    item.message = '已解析并建立索引'
    emit('uploaded', source)
  } catch (error) {
    item.status = 'failed'
    item.progress = 0
    item.message = error.message || '上传或解析失败'
  }
}

function retry(item) {
  if (item.status !== 'failed') return
  if (!ALLOWED.includes(String(item.name || '').split('.').pop()?.toLowerCase() || '')) return
  item.status = 'queued'
  item.progress = 0
  item.message = '等待重试'
  runQueue()
}

function remove(item) {
  if (['uploading', 'processing'].includes(item.status)) return
  files.value = files.value.filter((entry) => entry.id !== item.id)
}

function clearFinished() {
  files.value = files.value.filter((item) => ['uploading', 'processing'].includes(item.status))
}

watch(() => props.projectId, () => {
  files.value = files.value.filter((item) => ['uploading', 'processing'].includes(item.status))
})
</script>

<template>
  <div class="source-uploader" :class="{ compact }">
    <div
      class="upload-zone"
      :class="{ dragging, disabled: !projectId }"
      role="button"
      tabindex="0"
      :aria-disabled="!projectId"
      @click="openDialog"
      @keydown.enter="openDialog"
      @dragover.prevent="handleDragOver"
      @dragleave.prevent="dragging = false"
      @drop.prevent="handleDrop"
    >
      <div class="upload-icon">↑</div>
      <strong>{{ projectId ? '点击或拖拽上传资料' : '请先选择研究项目' }}</strong>
      <span v-if="compact">支持多文件 · 访谈 / 问卷 / 文献</span>
      <span v-else>支持多文件 · 访谈 / 问卷 / 文献 · PDF / Word / TXT / MD / CSV / Excel</span>
      <input ref="inputRef" class="visually-hidden" type="file" :accept="ACCEPT" multiple @change="handleInput" />
    </div>
    <div v-if="showTypeSelect" class="upload-type-row">
      <span>资料类型</span>
      <el-select v-model="sourceType" size="small" class="upload-type-select">
        <el-option v-for="option in TYPE_OPTIONS" :key="option.value" :label="option.label" :value="option.value" />
      </el-select>
      <small v-if="hint">{{ hint }}</small>
    </div>
    <div v-if="files.length" class="upload-file-list">
      <div class="upload-file-list-head"><strong>{{ uploading ? '正在上传与解析' : '本次上传' }}</strong><button type="button" :disabled="uploading" @click="clearFinished">清除已完成</button></div>
      <div v-for="item in files" :key="item.id" class="upload-file" :class="item.status">
        <div class="upload-file-top">
          <span class="upload-file-name" :title="item.name">{{ item.name }}</span>
          <span class="upload-file-status">{{ statusText(item) }}<template v-if="item.status === 'uploading' || item.status === 'processing'"> · {{ item.progress }}%</template></span>
          <span class="upload-file-size">{{ sizeText(item.size) }}</span>
        </div>
        <div v-if="['uploading', 'processing', 'ready'].includes(item.status)" class="upload-progress"><span :style="{ width: Math.max(2, item.progress) + '%' }"></span></div>
        <div class="upload-file-bottom">
          <small :class="{ 'upload-error': item.status === 'failed' }">{{ item.message }}</small>
          <button v-if="item.status === 'failed'" type="button" class="upload-file-action" @click="retry(item)">重试</button>
          <button v-if="!['uploading', 'processing'].includes(item.status)" type="button" class="upload-file-action muted" @click="remove(item)">移除</button>
        </div>
      </div>
    </div>
  </div>
</template>
