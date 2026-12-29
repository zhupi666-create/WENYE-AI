<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import ProfessionalConversation from './ProfessionalConversation.vue'
import StatisticalResultView from './StatisticalResultView.vue'
import assistantIcon from '../../public/images/assistants/questionnaire-assistant.png?url'

const props = defineProps({
  projectId: String,
  request: Function,
  waitForTask: Function,
  datasets: { type: Array, default: () => [] },
  reportSources: { type: Array, default: () => [] },
  run: Object,
})
const mode = defineModel('mode', { type: String, default: 'raw' })
const datasetId = defineModel('datasetId', { type: String, default: '' })
const reportId = defineModel('reportId', { type: String, default: '' })
const emit = defineEmits(['result', 'refresh', 'review', 'report', 'export', 'delete', 'upload', 'workbench'])

const base = '/projects/' + props.projectId + '/questionnaire'
const chat = ref()
const draft = ref('')
const sid = ref('')
const messages = ref([])
const sessions = ref([])
const status = ref('')
const error = ref('')
const percent = ref(null)
const intent = ref('auto')
const overview = ref(null)
const dictionaries = ref([])
const dictChoice = ref('')
const dictInput = ref()
const dictBusy = ref(false)
const advanced = ref({
  focus: 'auto', missing_policy: 'listwise', design: 'confirmatory', alpha: 0.05,
  group_variable: '', outcome_variable: '',
})

const prompts = [
  { label: '数据质量检查', text: '请检查这份问卷数据的质量，包括缺失、重复与异常编码。' },
  { label: '描述性统计', text: '请给出各主要变量的描述性统计，并说明有效样本。' },
  { label: '信效度分析', text: '请检查各量表维度的信度，并说明当前样本量是否支持效度检验。' },
  { label: '交叉分析', text: '请按分组变量做交叉分析，比较各组的构成差异。' },
  { label: '相关分析', text: '请分析态度、主观规范与参与意愿之间的相关关系。' },
]
const methodNames = {
  descriptive: '描述统计', frequency: '频数分布', crosstab: '交叉分析', ttest_ind: '独立样本 t',
  ttest_paired: '配对 t', mannwhitney: 'Mann-Whitney U', wilcoxon: 'Wilcoxon 符号秩',
  kruskal: 'Kruskal-Wallis', anova: '单因素 ANOVA', welch_anova: 'Welch ANOVA',
  correlation: '相关分析', linear_regression: '线性回归', logistic_regression: 'Logistic 回归',
  cronbach_alpha: "Cronbach's α", kmo_bartlett: 'KMO 与 Bartlett', efa: '探索性因子分析',
  sample_size: '样本量计算', adjust_pvalues: '多重比较校正', report_extract: '报告指标提取',
}
const focusNames = {
  auto: '自动判断', quality: '数据质量检查', descriptive: '描述性统计', reliability: '信效度分析',
  difference: '组间差异比较', crosstab: '交叉分析', correlation: '相关分析', regression: '回归分析',
}

const placeholder = computed(() => (props.run
  ? '继续追问，或输入「补充计算」并说明要加做的方法…'
  : '描述研究问题，例如「比较小金口麒麟舞与其他项目在传承意愿上的差异」…'))
const activeDataset = computed(() => props.datasets.find((row) => row.dataset_version_id === datasetId.value) || null)
const canAsk = computed(() => (mode.value === 'raw' ? Boolean(datasetId.value) : Boolean(reportId.value)))
const numericVariables = computed(() => {
  const variables = overview.value?.schema?.variables || {}
  return Object.entries(variables)
    .filter(([, item]) => ['likert', 'scale', 'continuous'].includes(item.kind))
    .map(([name, item]) => ({ name, label: item.label || name }))
})
const reviewText = computed(() => ({
  ACCEPTED: '已审核通过', REJECTED: '已否决', NEEDS_REVISION: '需修订', PENDING: '待人工审核',
}[props.run?.review_status] || '待人工审核'))
const resultTitle = computed(() => {
  const headline = props.run?.output?.plan?.eligibility ? '' : ''
  return '问卷统计分析' + (headline ? ' · ' + headline : '')
})
const resultMethod = computed(() => {
  const plan = props.run?.output?.plan || {}
  const steps = props.run?.output?.steps || []
  const labels = [...new Set(steps.filter((s) => s.status === 'completed').map((s) => s.label || methodNames[s.method] || s.method))]
  return labels.length ? labels.join('、') : (props.run?.method || '统计分析')
})

function post(path, body) {
  return props.request(path, { method: 'POST', body: JSON.stringify(body) })
}
function methodLabel(method) {
  return methodNames[method] || method
}
async function busy(text, fn) {
  if (status.value) return
  error.value = ''
  status.value = text
  try {
    await fn()
  } catch (e) {
    if (e?.message) error.value = e.message
    chat.value?.scroll()
  } finally {
    status.value = ''
    percent.value = null
  }
}
function fill(text) {
  draft.value = text
  chat.value?.focus()
}

async function loadSessions() {
  sessions.value = await props.request(base + '/sessions')
}
async function loadHistory(id) {
  return id ? props.request(base + '/sessions?session_id=' + encodeURIComponent(id)) : []
}
async function switchSession(id) {
  await busy('正在切换会话…', async () => {
    messages.value = await loadHistory(id)
    sid.value = id
    draft.value = ''
    intent.value = 'auto'
    const last = messages.value.at(-1)
    if (last?.run_id) emit('result', await props.request('/statistics/runs/' + last.run_id).catch(() => null))
    else emit('result', null)
  })
}
async function newSession() {
  messages.value = []
  sid.value = ''
  draft.value = ''
  intent.value = 'auto'
  emit('result', null)
}

async function loadOverview() {
  if (mode.value !== 'raw' || !datasetId.value) {
    overview.value = null
    return
  }
  try {
    overview.value = await props.request(
      base + '/overview?dataset_version_id=' + encodeURIComponent(datasetId.value))
  } catch (e) {
    overview.value = null
    if (e?.message) error.value = e.message
  }
}
async function loadDictionaries() {
  try {
    const data = await props.request('/projects/' + props.projectId + '/data-dictionaries')
    dictionaries.value = data.dictionaries || []
  } catch {
    dictionaries.value = []
  }
}
async function bindExisting() {
  if (!datasetId.value || !dictChoice.value) return
  dictBusy.value = true
  try {
    const result = await post('/projects/' + props.projectId + '/datasets/' + datasetId.value + '/dictionary/attach',
      { source_version_id: dictChoice.value })
    ElMessage.success(`已绑定数据字典：${result.dictionary_file_name}（${result.fields} 个字段）`)
    await Promise.all([loadOverview(), props.request(base + '/sessions').then((rows) => (sessions.value = rows))])
  } catch (e) {
    ElMessage.error('绑定数据字典失败：' + (e.message || '请稍后重试'))
  } finally {
    dictBusy.value = false
  }
}
async function uploadDictionary(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file || !datasetId.value) return
  const form = new FormData()
  form.append('dictionary_file', file)
  dictBusy.value = true
  try {
    const result = await props.request('/projects/' + props.projectId + '/datasets/' + datasetId.value + '/dictionary',
      { method: 'POST', body: form })
    ElMessage.success(`已绑定数据字典：${result.dictionary_file_name}（${result.fields} 个字段）`)
    await Promise.all([loadOverview(), loadDictionaries()])
  } catch (e) {
    ElMessage.error('上传数据字典失败：' + (e.message || '请稍后重试'))
  } finally {
    dictBusy.value = false
  }
}

function turnBody(message) {
  const collection = Object.fromEntries(
    ['missing_policy', 'design', 'alpha', 'group_variable', 'outcome_variable', 'focus']
      .map((key) => [key, advanced.value[key]]),
  )
  return {
    message,
    session_id: sid.value,
    run_id: props.run?.analysis_run_id || '',
    dataset_version_id: mode.value === 'raw' ? datasetId.value : '',
    report_version_id: mode.value === 'report' ? reportId.value : '',
    mode: mode.value,
    intent: intent.value,
    options: { ...collection, sheet_name: '', analysis_unit: '', estimand: '', multiplicity_family: '' },
  }
}
function send() {
  const message = draft.value.trim()
  if (!message) return
  if (!canAsk.value) {
    error.value = mode.value === 'raw' ? '请先选择问卷数据集。' : '请先选择一份统计报告。'
    return
  }
  busy('正在识别研究对象与适用方法…', async () => {
    const result = await post(base + '/turns', turnBody(message))
    sid.value = result.session_id
    messages.value = result.messages
    if (draft.value.trim() === message && result.messages.at(-1)?.intent !== 'clarify') draft.value = ''
    intent.value = 'auto'
    await loadSessions()
    chat.value?.scroll()
  })
}

async function runPlan(plan) {
  if (props.run) emit('result', null)
  if (mode.value === 'report' || plan.mode === 'report') {
    const created = await post('/projects/' + props.projectId + '/analysis-runs', {
      analysis_type: 'quantitative',
      source_version_ids: [plan.report_version_id || reportId.value],
      dataset_version_id: null,
      questionnaire_mode: 'report',
      research_question: plan.question,
      method: '已有统计结果分析：表格与指标提取',
      parameters: { fields: [], cross_fields: [], sheet_name: null, questionnaire_mode: 'report' },
    })
    let run = created
    if (created.task_id) {
      status.value = '正在提取报告中的表格与指标…'
      const task = await props.waitForTask(created.task_id, 1800000, (n) => {
        if (Number.isFinite(n)) percent.value = n
      })
      run = await props.request('/analysis-runs/' + task.result_id)
    }
    return run
  }
  const options = plan.options || {}
  const payload = {
    dataset_version_id: plan.dataset_version_id || datasetId.value,
    sheet_name: plan.sheet_name || '',
    alpha: options.alpha ?? advanced.value.alpha,
    design: options.design || advanced.value.design,
    missing_policy: options.missing_policy || advanced.value.missing_policy,
    analysis_unit: options.analysis_unit || '',
    estimand: options.estimand || '',
    multiplicity_family: options.multiplicity_family || '',
    steps: plan.steps,
    research_question: plan.question,
    with_interpretation: true,
    async_mode: true,
  }
  status.value = '正在提交统计任务…'
  const created = await post('/projects/' + props.projectId + '/statistics/run', payload)
  let runId = created.result_id || ''
  if (created.task_id) {
    status.value = 'Python 统计执行器正在计算…'
    const task = await props.waitForTask(created.task_id, 1800000, (n) => {
      if (Number.isFinite(n)) percent.value = n
    })
    runId = task.result_id
  }
  return props.request('/statistics/runs/' + runId)
}

function execute(message) {
  const plan = message.plan
  if (!plan?.steps?.length) return
  busy('正在执行统计分析…', async () => {
    const run = await runPlan(plan)
    emit('result', run)
    await loadSessions()
    const announced = await post(base + '/runs/' + run.analysis_run_id + '/announce', { session_id: sid.value })
    messages.value = announced.messages
    emit('refresh')
    await nextTick()
    chat.value?.scroll()
  })
}
function adjust(message) {
  const plan = message.plan
  draft.value = plan?.question || draft.value
  const options = plan?.options || {}
  advanced.value = {
    ...advanced.value,
    focus: plan?.focus || advanced.value.focus,
    missing_policy: options.missing_policy || advanced.value.missing_policy,
    design: options.design || advanced.value.design,
    alpha: options.alpha ?? advanced.value.alpha,
    group_variable: plan?.selection?.group?.name || advanced.value.group_variable,
  }
  ElMessage.info('已把计划参数填入左侧「高级分析配置」，修改后重新发送即可。')
}

async function openRun(runId) {
  await busy('正在读取分析结果…', async () => {
    const run = await props.request('/statistics/runs/' + runId).catch(() => props.request('/analysis-runs/' + runId))
    emit('result', run)
  })
}

watch(datasetId, async (value) => {
  dictChoice.value = ''
  await loadOverview()
  if (value) await loadDictionaries()
})
watch(mode, async (value) => {
  emit('result', null)
  messages.value = []
  sid.value = ''
  if (value === 'raw') {
    await loadOverview()
    await loadDictionaries()
  }
})
onMounted(async () => {
  await Promise.all([loadSessions(), loadOverview(), loadDictionaries()])
})

defineExpose({ prepare(question,dictionary) {
  draft.value=question
  if(dictionary) {dictChoice.value=dictionary;error.value='请先确认并绑定所选数据字典，再发送研究问题。'}
  else send()
}, focus: () => chat.value?.focus(), newSession })
</script>

<template>
  <ProfessionalConversation ref="chat" v-model="draft" :current="sid" :sessions="sessions" :messages="messages"
    :assistant-icon="assistantIcon" assistant-name="问卷研究助手" :placeholder="placeholder"
    :status="status" :percent="percent" :error="error"
    @send="send" @session="switchSession" @open="openRun">
    <template #title>问卷研究助手</template>

    <template #materials>
      <div class="materials">
        <h3>分析资料与配置</h3>
        <div class="mode-grid">
          <button type="button" class="mode-card" :class="{ active: mode === 'raw' }" @click="mode = 'raw'">
            <strong>原始数据分析</strong>
            <small>XLSX / CSV</small>
            <span>按数据字典自动选变量</span>
          </button>
          <button type="button" class="mode-card" :class="{ active: mode === 'report' }" @click="mode = 'report'">
            <strong>已有统计结果分析</strong>
            <small>Markdown</small>
            <span>只提取报告写明的指标</span>
          </button>
        </div>

        <template v-if="mode === 'raw'">
          <label class="field-label">问卷数据</label>
          <el-select v-model="datasetId" placeholder="选择已解析的 XLSX / CSV 数据集" class="picker">
            <el-option v-for="row in datasets" :key="row.dataset_version_id"
              :label="row.file_name + ' · ' + (row.dictionary_status || '未配置数据字典')" :value="row.dataset_version_id" />
          </el-select>
          <p v-if="!datasets.length" class="muted-note">当前项目暂无问卷数据集，请先上传 XLSX / CSV。</p>
          <div class="picker-actions">
            <button type="button" class="secondary-button" @click="emit('upload')">＋ 上传 / 更换问卷</button>
            <button type="button" class="secondary-button" :disabled="!datasetId" @click="loadOverview">刷新概况</button>
          </div>

          <label class="field-label">数据字典</label>
          <p class="muted-note dict-status">
            {{ overview?.dictionary_status || '未选择数据集' }}
            <template v-if="overview"> · {{ overview.labelled_variables }}/{{ overview.variables }} 个变量带中文标签</template>
          </p>
          <div class="dict-row">
            <select v-model="dictChoice" :disabled="!datasetId">
              <option value="">选择项目内已有字典</option>
              <option v-for="row in dictionaries" :key="row.source_version_id" :value="row.source_version_id">
                {{ row.file_name }} · {{ row.fields }} 字段
              </option>
            </select>
            <button type="button" class="secondary-button" :disabled="!datasetId || !dictChoice || dictBusy" @click="bindExisting">绑定</button>
          </div>
          <div class="picker-actions">
            <button type="button" class="secondary-button" :disabled="!datasetId || dictBusy" @click="dictInput?.click()">上传新字典</button>
            <input ref="dictInput" class="visually-hidden" type="file" accept=".csv,.xlsx,.xls,.json,.md,.txt" @change="uploadDictionary" />
          </div>

          <div v-if="overview" class="dataset-summary">
            <span>样本 {{ overview.rows }} 条</span>
            <span>变量 {{ overview.variables }} 个</span>
            <span>实际缺失 {{ overview.missing_profile?.actual_missing_cells ?? overview.quality.missing_cells }}</span>
            <span v-if="overview.missing_profile?.structural_cells">结构性空值 {{ overview.missing_profile.structural_cells }}</span>
            <span>重复 {{ overview.quality.duplicate_rows }}</span>
            <span v-if="overview.quality.constant_columns?.length">常量列 {{ overview.quality.constant_columns.length }}</span>
          </div>
          <div v-if="Object.keys(overview?.quality?.missing_code_candidates || {}).length" class="analysis-callout">
            疑似缺失编码：{{ Object.entries(overview.quality.missing_code_candidates).map(([k, v]) => k + '（' + v + '）').join('、') }}
          </div>
          <div v-if="overview?.missing_profile?.all_missing_variables?.length" class="analysis-callout">
            整列未采集（结构性空值）：{{ overview.missing_profile.all_missing_variables.join('、') }}
          </div>

          <details class="advanced">
            <summary>高级分析配置</summary>
            <p class="muted-note">默认按数据字典自动识别变量、维度与方法；这里只用于覆盖自动判断。</p>
            <label>方法偏好
              <select v-model="advanced.focus">
                <option v-for="(label, key) in focusNames" :key="key" :value="key">{{ label }}</option>
              </select>
            </label>
            <label>缺失值处理
              <select v-model="advanced.missing_policy">
                <option value="listwise">列表删除（listwise）</option>
                <option value="pairwise">成对删除（pairwise）</option>
                <option value="exclude_flagged">剔除已标记缺失码</option>
              </select>
            </label>
            <label>研究设计
              <select v-model="advanced.design">
                <option value="confirmatory">验证性</option>
                <option value="exploratory">探索性</option>
              </select>
            </label>
            <label>显著性水平 α<input v-model.number="advanced.alpha" type="number" min="0.001" max="0.2" step="0.01" /></label>
            <label>分组变量
              <select v-model="advanced.group_variable">
                <option value="">自动识别</option>
                <option v-for="row in overview?.group_candidates || []" :key="row.name" :value="row.name">
                  {{ row.short || row.label }}（{{ row.levels }} 组）
                </option>
              </select>
            </label>
            <label>因变量
              <select v-model="advanced.outcome_variable">
                <option value="">自动识别</option>
                <option v-for="row in numericVariables" :key="row.name" :value="row.name">{{ row.label }}</option>
              </select>
            </label>
            <details class="vars">
              <summary>变量与量表维度（自动识别，只读）</summary>
              <div v-for="dim in overview?.dimensions || []" :key="dim.key" class="var-group">
                <strong>{{ dim.label }}</strong><small>{{ dim.size }} 个题项</small>
                <span>{{ dim.items.join('、') }}</span>
              </div>
              <p v-if="!overview?.dimensions?.length" class="muted-note">未识别出量表维度，可绑定数据字典后重试。</p>
            </details>
            <button type="button" class="workbench-link" @click="emit('workbench')">打开数据清洗与统计工作台（清洗生成新版本，不覆盖原始数据）</button>
          </details>
        </template>

        <template v-else>
          <label class="field-label">统计结果报告</label>
          <div v-if="reportSources.length" class="material-list">
            <label v-for="item in reportSources" :key="item.id" class="material-item" :class="{ selected: reportId === item.id }">
              <input v-model="reportId" type="radio" :value="item.id" />
              <span class="material-name">{{ item.label }}</span>
              <span class="material-meta">{{ item.segmentCount }} 片段</span>
            </label>
          </div>
          <p v-else class="muted-note">当前项目没有 Markdown 统计报告，请先上传。</p>
          <div class="picker-actions">
            <button type="button" class="secondary-button" @click="emit('upload')">＋ 上传 / 更换报告</button>
          </div>
          <div class="analysis-callout">只提取报告中写明的表格与指标，生成图表与解读；未列出的数字不补算。</div>
        </template>
      </div>
    </template>

    <template #empty>
      <div class="prompts">
        <div>你想从问卷数据中了解什么？我会为你匹配合适的统计方法，并基于真实数据开展分析。</div>
        <button v-for="item in prompts" :key="item.label" @click="fill(item.text)">{{ item.label }}</button>
        <p class="muted-note hint">样本 {{ overview?.rows || '—' }} 条 · 变量 {{ overview?.variables || '—' }} 个 · {{ overview?.dictionary_status || '未选择数据集' }}</p>
      </div>
    </template>

    <template #message="{ message: m, last }">
      <div v-if="m.plan" class="plan">
        <strong>{{ m.plan.parent_id ? '补充计算步骤' : (m.plan.mode === 'report' ? '报告提取步骤' : '执行步骤') }}</strong>
        <div v-if="m.plan.steps?.length" class="plan-steps">
          <div v-for="step in m.plan.steps" :key="step.step_id" class="plan-step">
            <span class="plan-id">{{ step.step_id }}</span>
            <strong>{{ methodLabel(step.method) }}</strong>
            <small v-if="step.purpose">{{ step.purpose }}</small>
          </div>
        </div>
        <div v-if="m.plan.dropped?.length" class="plan-drop">
          <span v-for="item in m.plan.dropped" :key="item.step_id">已剔除 {{ item.label }}：{{ item.issues.join('，') }}</span>
        </div>
        <div v-if="m.plan.selection?.group || m.plan.selection?.dimensions?.length" class="plan-auto">
          <span v-if="m.plan.selection?.group">分组变量 {{ m.plan.selection.group.short || m.plan.selection.group.label }}</span>
          <span v-for="dim in m.plan.selection?.dimensions || []" :key="dim.key">维度 {{ dim.label }}（{{ dim.size }} 题）</span>
        </div>
        <div v-if="last" class="actions">
          <button class="primary-button" :disabled="!!status || !m.plan.steps?.length" @click="execute(m)">确认并执行</button>
          <button :disabled="!!status" @click="adjust(m)">调整计划</button>
        </div>
      </div>
    </template>

    <template #tools>
      <button class="composer-tool" @click="emit('upload')">＋ 上传文件</button>
      <template v-if="run">
        <select v-model="intent" aria-label="本轮操作">
          <option value="auto">自动识别</option>
          <option value="question">追问</option>
          <option value="supplement">补充计算</option>
          <option value="plan">重新分析</option>
        </select>
      </template>
      <small v-else>Enter 发送 · Shift + Enter 换行</small>
    </template>

    <template #result>
      <StatisticalResultView v-if="run" :run="run" :busy="!!status" :title="resultTitle" :method="resultMethod"
        :review="reviewText" @followup="chat?.focus()" @review="emit('review', run)" @report="emit('report', run)"
        @export="emit('export', run)" @delete="emit('delete', run)" />
    </template>
  </ProfessionalConversation>
</template>

<style scoped>
h3 { margin: 0; font-size: 16px; color: #134839 }
.materials { display: flex; flex-direction: column; gap: 10px }
.mode-grid { display: grid; grid-template-columns: 1fr; gap: 8px }
.mode-card { display: flex; flex-direction: column; gap: 2px; padding: 9px 11px; text-align: left; background: #fff; border: 1px solid #d6e6de; border-radius: 9px; color: #1d4536; cursor: pointer }
.mode-card strong { font-size: 14px }
.mode-card small { color: #6b8579; font-size: 12px }
.mode-card span { color: #5f7a6f; font-size: 12px }
.mode-card.active { border-color: #0b7a58; background: #e8f5ee; box-shadow: inset 0 0 0 1px #0b7a58 }
.picker { width: 100% }
.picker-actions, .dict-row { display: flex; gap: 8px; flex-wrap: wrap }
.picker-actions button, .dict-row button { font-size: 13px; padding: 6px 10px; color: #12634a; background: #fff; border: 1px solid #d0e3da; border-radius: 7px }
.dict-row select { flex: 1; min-width: 0; padding: 7px; background: #fff; border: 1px solid #ccded5; border-radius: 7px; color: #245344 }
.dict-status { margin: 0 }
.advanced { border-top: 1px solid #d7e6df; padding-top: 10px }
.advanced summary, .vars summary { cursor: pointer; font-size: 14px; font-weight: 600; color: #153f33 }
.advanced label { display: block; margin-top: 9px; font-size: 13px; color: #35564a }
.advanced select, .advanced input { width: 100%; margin-top: 4px; padding: 6px 7px; background: #fff; border: 1px solid #ccded5; border-radius: 7px; color: #245344; font-size: 13px }
.vars { margin-top: 12px; border-top: 1px dashed #d7e6df; padding-top: 8px }
.var-group { display: flex; flex-direction: column; gap: 1px; padding: 6px 0; border-bottom: 1px dashed #e6efea; font-size: 12px }
.var-group strong { font-size: 13px; color: #145c44 }
.var-group small { color: #6b8579 }
.var-group span { color: #557369; overflow-wrap: anywhere }
.workbench-link { margin-top: 10px; width: 100%; padding: 7px 9px; font-size: 12px; color: #12634a; background: #fff; border: 1px dashed #bfd9cd; border-radius: 7px; cursor: pointer; text-align: left }
.prompts { padding: 20px 18px; background: #f5f8f7; border-radius: 12px; font-size: 15px; color: #26463c }
.prompts button { color: #095d43; background: #e1f2e9; padding: 8px 13px; margin: 14px 8px 0 0; border-radius: 8px; font-size: 14px; border: 0; cursor: pointer }
.prompts .hint { margin: 12px 0 0; font-size: 12px }
.plan { margin-top: 10px; padding: 10px 12px; background: #f4faf7; border: 1px solid #d9ece3; border-radius: 10px }
.plan > strong { font-size: 14px; color: #145c44 }
.plan-steps { margin-top: 7px; display: flex; flex-direction: column; gap: 5px }
.plan-step { display: flex; align-items: baseline; gap: 7px; flex-wrap: wrap; font-size: 13px }
.plan-id { min-width: 22px; color: #7b8f88; font-size: 12px }
.plan-step small { color: #5b726a; font-size: 12px }
.plan-drop { margin-top: 7px; color: #8a4a33; font-size: 12px }
.plan-drop span { display: block }
.plan-auto { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 7px }
.plan-auto span { padding: 2px 8px; background: #e1f2e9; border-radius: 999px; color: #0d6047; font-size: 12px }
.plan .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px }
.plan .actions button { font-size: 13px; padding: 6px 12px; border-radius: 7px; border: 1px solid #d0e3da; background: #fff; color: #12634a }
.plan .actions .primary-button { background: #0b7a58; border-color: #0b7a58; color: #fff }
</style>
