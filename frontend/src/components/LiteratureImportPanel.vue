<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

const props = defineProps({
  api: { type: String, required: true },
  projectId: { type: String, default: '' },
})
const emit = defineEmits(['auth-expired', 'imported'])

const ACCEPT = '.ris,.bib,.bibtex,.enw,.txt,.csv'
const FORMAT_LABEL = {
  ris: 'RIS', bibtex: 'BibTeX', enw: 'EndNote(ENW)', refer: 'EndNote(Refer)', cnki: 'CNKI 导出', csv: 'CSV',
}
const LEVEL_LABEL = {
  metadata_only: '仅题录',
  fulltext_imported: '已含全文',
  manually_verified: '人工已核验',
  unverified: '未核验',
}
const FULLTEXT_LABEL = { NOT_MATCHED: '未配对', MATCHED: '已配对', MANUAL: '人工配对' }

const uploading = ref(false)
const confirming = ref(false)
const matching = ref(false)
const loading = ref(false)
const preview = ref(null)
const selected = ref([])
const records = ref([])
const counts = ref({})
const total = ref(0)
const keyword = ref('')
const levelFilter = ref('')
const matchResult = ref(null)
const recordInput = ref(null)

const hasPreview = computed(() => Boolean(preview.value?.batch?.batch_id))
const selectedSet = computed(() => new Set(selected.value))

function csrfToken() {
  return document.cookie.split('; ').find((item) => item.startsWith('wenye_csrf='))?.split('=')[1] || ''
}

function errorText(body, fallback) {
  const detail = body?.detail
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object') return detail.message || detail.error_code || fallback
  if (Array.isArray(detail) && detail.length) return detail[0]?.msg || fallback
  return fallback
}

async function request(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase()
  const headers = { ...(options.headers || {}) }
  if (!(options.body instanceof FormData)) headers['Content-Type'] = 'application/json'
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

function toggleAll(checked) {
  if (!hasPreview.value) return
  selected.value = checked
    ? preview.value.items.filter((item) => !item.problems.length).map((item) => item.record_id)
    : []
}

function toggleOne(recordId) {
  selected.value = selectedSet.value.has(recordId)
    ? selected.value.filter((item) => item !== recordId)
    : [...selected.value, recordId]
}

async function pickFile() {
  recordInput.value?.click()
}

async function uploadFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file || !props.projectId) return
  uploading.value = true
  try {
    const data = new FormData()
    data.append('file', file)
    preview.value = await request(`/projects/${props.projectId}/literature/imports`, {
      method: 'POST',
      body: data,
    })
    selected.value = preview.value.items
      .filter((item) => !item.problems.length && !item.duplicate_of)
      .map((item) => item.record_id)
    const dup = preview.value.duplicate_count
    const bad = preview.value.rejected_count
    ElMessage.success(
      `解析到 ${preview.value.items.length} 条题录` + (dup ? `，其中 ${dup} 条疑似重复` : '') + (bad ? `，${bad} 条缺字段` : ''),
    )
  } catch (error) {
    ElMessage.error('解析失败：' + error.message)
  } finally {
    uploading.value = false
  }
}

async function confirmImport() {
  if (!hasPreview.value) return
  confirming.value = true
  try {
    const keep = selected.value
    const drop = preview.value.items.filter((item) => !selectedSet.value.has(item.record_id)).map((item) => item.record_id)
    const result = await request(
      `/projects/${props.projectId}/literature/imports/${preview.value.batch.batch_id}/confirm`,
      { method: 'POST', body: JSON.stringify({ keep_record_ids: keep, drop_record_ids: drop }) },
    )
    ElMessage.success(`已入库 ${result.imported_count} 条`)
    preview.value = null
    selected.value = []
    await loadRecords()
    emit('imported')
  } catch (error) {
    ElMessage.error('入库失败：' + error.message)
  } finally {
    confirming.value = false
  }
}

async function cancelImport() {
  if (!hasPreview.value) return
  try {
    await request(`/projects/${props.projectId}/literature/imports/${preview.value.batch.batch_id}/cancel`, { method: 'POST' })
    preview.value = null
    selected.value = []
    ElMessage.info('已取消本次导入')
  } catch (error) {
    ElMessage.error('取消失败：' + error.message)
  }
}

async function loadRecords() {
  if (!props.projectId) return
  loading.value = true
  try {
    const params = new URLSearchParams()
    if (keyword.value.trim()) params.set('keyword', keyword.value.trim())
    if (levelFilter.value) params.set('verification_level', levelFilter.value)
    const query = params.toString()
    const data = await request(`/projects/${props.projectId}/literature${query ? '?' + query : ''}`)
    records.value = data.items || []
    counts.value = data.counts || {}
    total.value = data.total || 0
  } catch (error) {
    ElMessage.error('文献列表加载失败：' + error.message)
  } finally {
    loading.value = false
  }
}

async function changeLevel(record, level) {
  if (level === record.verification_level) return
  let note = record.review_note || ''
  if (level === 'manually_verified') {
    try {
      const { value } = await ElMessageBox.prompt(
        '标记为「人工已核验」需要写明核对方式与结论。',
        '核验说明',
        {
          confirmButtonText: '保存',
          cancelButtonText: '取消',
          inputType: 'textarea',
          inputPlaceholder: '例如：已对照 PDF 首页核对题名、作者、年份与刊名',
          inputValidator: (text) => (text && text.trim() ? true : '请填写核验说明'),
        },
      )
      note = value.trim()
    } catch {
      return
    }
  }
  try {
    const updated = await request(`/projects/${props.projectId}/literature/${record.record_id}`, {
      method: 'PATCH',
      body: JSON.stringify({ verification_level: level, review_note: note }),
    })
    Object.assign(record, updated)
    await loadRecords()
  } catch (error) {
    ElMessage.error('更新失败：' + error.message)
  }
}

async function runMatch() {
  if (!props.projectId) return
  matching.value = true
  try {
    matchResult.value = await request(`/projects/${props.projectId}/literature/match-fulltext?apply_auto=true`, { method: 'POST' })
    ElMessage.success(matchResult.value.message || '配对完成')
    await loadRecords()
  } catch (error) {
    ElMessage.error('配对失败：' + error.message)
  } finally {
    matching.value = false
  }
}

async function removeRecord(record) {
  try {
    await ElMessageBox.confirm(`确定删除《${record.title}》？题录将从本项目移除，原始资料不受影响。`, '删除题录', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await request(`/projects/${props.projectId}/literature/${record.record_id}`, { method: 'DELETE' })
    await loadRecords()
    ElMessage.success('已删除')
  } catch (error) {
    ElMessage.error('删除失败：' + error.message)
  }
}

watch(() => props.projectId, loadRecords)
onMounted(loadRecords)
</script>

<template>
  <div class="lit-shell">
    <section class="lit-card">
      <header class="lit-head">
        <div>
          <h3>文献题录导入</h3>
          <p>支持 RIS、BibTeX、CSV、EndNote（ENW/Refer）与 CNKI 参考文献导出。系统只解析你上传的本地文件，不连接任何外部学术检索服务。</p>
        </div>
        <button type="button" class="primary-button" :disabled="uploading || !projectId" @click="pickFile">
          {{ uploading ? '解析中…' : '选择题录文件' }}
        </button>
        <input ref="recordInput" class="lit-file-input" type="file" :accept="ACCEPT" @change="uploadFile" />
      </header>

      <div v-if="preview?.warnings?.length" class="lit-warnings">
        <span v-for="warning in preview.warnings" :key="warning">· {{ warning }}</span>
      </div>

      <template v-if="hasPreview">
        <div class="lit-preview-bar">
          <span class="lit-chip">格式 {{ FORMAT_LABEL[preview.batch.detected_format] || preview.batch.detected_format }}</span>
          <span class="lit-chip">共 {{ preview.items.length }} 条</span>
          <span class="lit-chip warn">疑似重复 {{ preview.duplicate_count }}</span>
          <span class="lit-chip danger">缺字段 {{ preview.rejected_count }}</span>
          <span class="lit-chip">已选 {{ selected.length }}</span>
          <div class="lit-preview-actions">
            <button type="button" class="plan-tool" @click="toggleAll(true)">全选有效项</button>
            <button type="button" class="plan-tool" @click="toggleAll(false)">全不选</button>
            <button type="button" class="plan-tool" :disabled="!selected.length || confirming" @click="confirmImport">
              {{ confirming ? '入库中…' : '确认入库' }}
            </button>
            <button type="button" class="plan-tool" @click="cancelImport">取消</button>
          </div>
        </div>

        <div class="lit-table-wrap">
          <table class="lit-table">
            <thead>
              <tr>
                <th class="lit-col-check"></th>
                <th>题名</th>
                <th class="lit-col-author">作者</th>
                <th class="lit-col-year">年份</th>
                <th class="lit-col-source">来源</th>
                <th class="lit-col-flag">状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in preview.items" :key="item.record_id" :class="{ 'lit-row-muted': item.problems.length }">
                <td class="lit-col-check">
                  <input
                    type="checkbox"
                    :checked="selectedSet.has(item.record_id)"
                    :disabled="item.problems.length > 0"
                    @change="toggleOne(item.record_id)"
                  />
                </td>
                <td>
                  <strong>{{ item.title || '（缺题名）' }}</strong>
                  <small v-if="item.doi">DOI {{ item.doi }}</small>
                </td>
                <td class="lit-col-author">{{ item.authors.join('、') || '—' }}</td>
                <td class="lit-col-year">{{ item.year || '—' }}</td>
                <td class="lit-col-source">{{ item.source_title || '—' }}</td>
                <td class="lit-col-flag">
                  <span v-if="item.duplicate_of" class="lit-tag warn">疑似重复</span>
                  <span v-for="problem in item.problems" :key="problem" class="lit-tag danger">{{ problem }}</span>
                  <span v-if="!item.duplicate_of && !item.problems.length" class="lit-tag ok">可入库</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="lit-note">重复项默认不勾选；如确认是不同文献，可手动勾选后入库。</p>
      </template>
    </section>

    <section class="lit-card">
      <header class="lit-head">
        <div>
          <h3>项目文献库</h3>
          <p>共 {{ total }} 条已确认题录。核验等级只能由人工提升：有全文时系统标为「已含全文」，核对原文后才能标「人工已核验」。</p>
        </div>
        <div class="lit-tools">
          <el-input v-model="keyword" placeholder="搜索题名 / 来源 / DOI" clearable size="small" @keyup.enter="loadRecords" />
          <el-select v-model="levelFilter" placeholder="核验等级" clearable size="small" @change="loadRecords">
            <el-option v-for="(label, value) in LEVEL_LABEL" :key="value" :label="label" :value="value" />
          </el-select>
          <button type="button" class="secondary-button" :disabled="loading" @click="loadRecords">刷新</button>
          <button type="button" class="secondary-button" :disabled="matching || !total" @click="runMatch">
            {{ matching ? '配对中…' : '与全文配对' }}
          </button>
        </div>
      </header>

      <div class="lit-counts">
        <span v-for="(label, value) in LEVEL_LABEL" :key="value" class="lit-count">
          <em>{{ label }}</em>{{ counts[value] || 0 }}
        </span>
      </div>

      <div v-if="loading" class="lit-empty">正在加载…</div>
      <div v-else-if="!records.length" class="lit-empty">
        当前项目还没有已确认的题录。导入题录后可用于研究设计的文献依据。
      </div>
      <div v-else class="lit-table-wrap">
        <table class="lit-table">
          <thead>
            <tr>
              <th>题名</th>
              <th class="lit-col-author">作者</th>
              <th class="lit-col-year">年份</th>
              <th class="lit-col-source">来源</th>
              <th class="lit-col-level">核验等级</th>
              <th class="lit-col-fulltext">全文</th>
              <th class="lit-col-ops"></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in records" :key="item.record_id">
              <td>
                <strong>{{ item.title }}</strong>
                <small v-if="item.fulltext_file_name">{{ item.fulltext_file_name }} · 匹配 {{ item.fulltext_match_score }} 分</small>
              </td>
              <td class="lit-col-author">{{ item.authors.join('、') || '—' }}</td>
              <td class="lit-col-year">{{ item.year || '—' }}</td>
              <td class="lit-col-source">{{ item.source_title || '—' }}</td>
              <td class="lit-col-level">
                <el-select
                  :model-value="item.verification_level"
                  size="small"
                  @change="(value) => changeLevel(item, value)"
                >
                  <el-option v-for="(label, value) in LEVEL_LABEL" :key="value" :label="label" :value="value" />
                </el-select>
                <small v-if="item.review_note" class="lit-review-note">{{ item.review_note }}</small>
              </td>
              <td class="lit-col-fulltext">
                <span class="lit-tag" :class="item.fulltext_status === 'NOT_MATCHED' ? 'warn' : 'ok'">
                  {{ FULLTEXT_LABEL[item.fulltext_status] || item.fulltext_status }}
                </span>
              </td>
              <td class="lit-col-ops">
                <button type="button" class="lit-link" @click="removeRecord(item)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="matchResult?.candidates?.length" class="lit-match">
        <strong>配对候选（按分数排序）</strong>
        <div v-for="candidate in matchResult.candidates.slice(0, 8)" :key="candidate.record_id" class="lit-match-row">
          <span class="lit-match-score">{{ candidate.score }}</span>
          <span class="lit-match-title">{{ candidate.title }}</span>
          <span class="lit-match-file">{{ candidate.file_name }}</span>
          <span class="lit-tag" :class="candidate.auto_matched ? 'ok' : 'warn'">{{ candidate.auto_matched ? '已自动配对' : '待人工确认' }}</span>
        </div>
        <p class="lit-note">低于 85 分的候选不会自动生效，需人工核对后再确认。</p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.lit-shell { display: flex; flex-direction: column; gap: 14px; }
.lit-card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; }
.lit-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 14px 16px; background: #fff; border-bottom: 1px solid var(--border); }
.lit-head h3 { margin: 0; color: var(--brand-deep); font-size: 14px; font-weight: 650; }
.lit-head p { max-width: 66ch; margin: 5px 0 0; color: var(--muted); font-size: 11px; line-height: 1.65; }
.lit-head .primary-button { flex: 0 0 auto; }
.lit-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; }
.lit-tools :deep(.el-input) { width: 190px; }
.lit-tools :deep(.el-select) { width: 128px; }
.lit-file-input { display: none; }
.lit-warnings { display: flex; flex-direction: column; gap: 3px; padding: 9px 16px; background: #fef8e7; border-bottom: 1px solid #f3e3bd; color: #92400e; font-size: 11px; }
.lit-preview-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; padding: 10px 16px; background: #fbfdfc; border-bottom: 1px solid var(--border); }
.lit-preview-actions { display: flex; margin-left: auto; gap: 6px; }
.lit-chip { padding: 2px 8px; color: var(--brand-deep); background: var(--brand-soft); border-radius: 999px; font-size: 10.5px; font-weight: 600; }
.lit-chip.warn { color: #92400e; background: #fef3c7; }
.lit-chip.danger { color: #9f1239; background: #ffe4e6; }
.lit-table-wrap { max-height: 420px; overflow: auto; background: #fff; }
.lit-table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
.lit-table th { position: sticky; top: 0; z-index: 1; padding: 8px 10px; color: var(--muted); background: #f7faf9; border-bottom: 1px solid var(--border); text-align: left; font-weight: 600; white-space: nowrap; }
.lit-table td { padding: 9px 10px; border-bottom: 1px solid #eef2f1; vertical-align: top; }
.lit-table td strong { display: block; color: var(--text); font-weight: 600; line-height: 1.5; }
.lit-table td small { display: block; margin-top: 3px; color: var(--muted-light); font-size: 10px; }
.lit-row-muted { background: #fcfcfc; }
.lit-col-check { width: 34px; }
.lit-col-author { width: 108px; color: #475569; }
.lit-col-year { width: 56px; color: #475569; }
.lit-col-source { width: 140px; color: #475569; }
.lit-col-flag { width: 120px; }
.lit-col-level { width: 168px; }
.lit-col-fulltext { width: 84px; }
.lit-col-ops { width: 54px; text-align: right; }
.lit-tag { display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 10px; white-space: nowrap; }
.lit-tag + .lit-tag { margin-left: 4px; }
.lit-tag.ok { color: #166534; background: #dcfce7; }
.lit-tag.warn { color: #92400e; background: #fef3c7; }
.lit-tag.danger { color: #9f1239; background: #ffe4e6; }
.lit-note { margin: 0; padding: 8px 16px; color: var(--muted); background: #fbfdfc; border-top: 1px solid var(--border); font-size: 10.5px; }
.lit-empty { padding: 34px 16px; color: var(--muted); text-align: center; font-size: 12px; }
.lit-counts { display: flex; flex-wrap: wrap; gap: 14px; padding: 9px 16px; background: #fff; border-bottom: 1px solid var(--border); font-size: 11px; }
.lit-count em { margin-right: 5px; color: var(--muted); font-style: normal; }
.lit-review-note { max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lit-link { color: var(--muted); background: none; font-size: 11px; }
.lit-link:hover { color: #b91c1c; }
.lit-match { padding: 11px 16px 13px; background: #fbfdfc; border-top: 1px solid var(--border); }
.lit-match > strong { display: block; margin-bottom: 7px; color: var(--brand-deep); font-size: 12px; }
.lit-match-row { display: grid; grid-template-columns: 38px minmax(0, 1.2fr) minmax(0, 1fr) auto; gap: 8px; align-items: center; padding: 5px 0; font-size: 11px; }
.lit-match-score { color: var(--brand); font-weight: 700; }
.lit-match-title,
.lit-match-file { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.lit-match-file { color: var(--muted); }
</style>
