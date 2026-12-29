<script setup>
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import PageHeader from './components/ui/PageHeader.vue'
import BrandLogo from './components/BrandLogo.vue'
import ChatComposer from './components/ChatComposer.vue'
import AnalysisResultPanel from './components/AnalysisResultPanel.vue'
import InterviewConversation from './components/InterviewConversation.vue'
import QuestionnaireConversation from './components/QuestionnaireConversation.vue'
import LibrarySwitch from './components/LibrarySwitch.vue'
import SourceUploadZone from './components/SourceUploadZone.vue'
import { renderMarkdown } from './utils/markdown'

// 阶段六A：重组件按需加载。首屏只加载工作台骨架，进入对应页签时再取代码，
// 避免一个 1.4 MB 的 chunk 把首屏拖慢；加载期间给一个轻量占位，不跳白屏。
const AsyncPanel = { template: '<div class="detail-loading">正在加载工作区…</div>' }
const lazy = (loader) => defineAsyncComponent({ loader, loadingComponent: AsyncPanel, delay: 120 })
const IchArchiveView = lazy(() => import('./components/IchArchiveView.vue'))
const DesignStudio = lazy(() => import('./components/DesignStudio.vue'))
const MediaLibrary = lazy(() => import('./components/MediaLibrary.vue'))

import QualitativeResult from './components/QualitativeResult.vue'
import AnalysisMarkdown from './components/AnalysisMarkdown.vue'
const QuantitativeWorkbench = lazy(() => import('./components/QuantitativeWorkbench.vue'))
const MixedMethodsWorkbench = lazy(() => import('./components/MixedMethodsWorkbench.vue'))
const LiteratureImportPanel = lazy(() => import('./components/LiteratureImportPanel.vue'))
const ArtifactCenterView = lazy(() => import('./components/ArtifactCenterView.vue'))

const api = window.location.origin + '/api/v1'
const authUser = ref(null)
const authReady = ref(false)
const authMode = ref('login')
const authTab = ref('normal') // 'normal' | 'judge'
const authMessage = ref('')
const authLoading = ref(false)
const authForm = ref({ email: '', password: '', newPassword: '', displayName: '', acceptTerms: false, verificationToken: '', resetToken: '', currentPassword: '' })
const judgeCredentials = ref({ loginName: '', password: '' })
const authConfig = ref({ registration_enabled: false, terms_version: 'v1.0', privacy_policy_version: 'v1.0', judge_login_enabled: false, judge_login_name: 'judge01' })
const verificationCooldown = ref(0)
let verificationCooldownTimer = null
const pendingVerificationEmailKey = 'wenye_pending_verification_email'
const quota = ref(null)
const systemBuild = ref('')
const adminUsers = ref([])
const adminUsage = ref([])
const adminGlobalUsage = ref(null)
const adminRegistrationEnabled = ref(false)
const adminModelServiceEnabled = ref(true)
// 阶段一：Skill 运行底座在管理后台只读展示 + 启停，不提供上传入口。
const adminSkills = ref([])
const adminSkillRuns = ref([])
const adminSkillLoading = ref(false)
const inviteForm = ref({ loginName: '', displayName: '', password: '' })
const inviteLoading = ref(false)
const inviteResult = ref(null)
const judgeConfigForm = ref({ loginName: '', password: '' })
const judgeConfigLoading = ref(false)
const activeView = ref('workspace')
// 资料管理页的两个分区：文件解析 / 多媒体与转写
const sourceTab = ref('files')
const libraryTab = ref('ich')
const sidebarCollapsed = ref(localStorage.getItem('wenye_sidebar_collapsed') === '1')
watch(sidebarCollapsed, (value) => localStorage.setItem('wenye_sidebar_collapsed', value ? '1' : '0'))
const showSourcesPanel = ref(true)
const projects = ref([])
const projectTab = ref('active')
const projectDetailVisible = ref(false)
const projectDetail = ref(null)
const projectDetailLoading = ref(false)
const projectEditVisible = ref(false)
const projectEditId = ref('')
const projectEditForm = ref({ name: '', topic: '', description: '' })
const projectSaving = ref(false)
const deletingProjectId = ref('')
const cases = ref([])
const selectedCaseId = ref('')
const caseResources = ref([])
const caseResourcesPage = ref(1)
const caseResourcesPageSize = 12
const caseResourcesTotal = ref(0)
const caseResourcesLoading = ref(false)
const caseResourcesVisible = ref(false)
const caseDetailTab = ref('overview')
const caseMaterials = ref([])
const caseMaterialCategories = ref([])
const activeMaterialCategory = ref('literature')
const caseMaterialsLoading = ref(false)
const selectedMaterial = ref(null)
const materialDetailVisible = ref(false)
const knowledgeResources = ref([])
const knowledgeResults = ref([])
const knowledgeQuery = ref('')
const knowledgeKind = ref('dialect')
const knowledgeField = ref('')
const knowledgePage = ref(1)
const knowledgePageSize = ref(12)
const knowledgeTotal = ref(0)
const knowledgeFields = ref([])
const knowledgeRegions = ref([])
const knowledgeRegion = ref('')
const knowledgeLoading = ref(false)
const knowledgeDetail = ref(null)
const knowledgeDetailVisible = ref(false)
const sources = ref([])
const versionsBySource = ref({})
const selectedProjectId = ref('')
const selectedSourceIds = ref([])
const sessionId = ref('')
const messages = ref([])
const question = ref('')
const design = ref(null)
const designMessages = ref([])
const designInput = ref('')
const designSending = ref(false)
const designLoading = ref(false)
const designEditing = ref(false)
const designDraft = ref('')
const designSaving = ref(false)
const designArtifactSaving = ref(false)
const designSectionBusy = ref('')
const designChatScroll = ref(null)
const designPlanBody = ref(null)
const designStarters = [
  '我想调查本地非遗项目的传承现状，请帮我设计调查方案。',
  '我想了解社区居民的公共服务需求，请设计访谈提纲。',
  '我想评估乡村旅游对村民生计的影响，请设计问卷。',
]
// 阶段二：设计工作室入口。research 保留对话式方案，另提供结构化（六要素对齐）模式。
const designTab = ref('research')
const designMode = ref('chat')
const designTabs = [
  { id: 'research', label: '总体研究设计', icon: '◇', description: '研究问题、理论、方法、抽样、伦理与分析计划' },
  { id: 'interview', label: '访谈设计', icon: '◈', description: '提纲、追问、知情同意与预测试' },
  { id: 'survey', label: '问卷设计', icon: '▦', description: '构念、题项、量表来源与抽样' },
  { id: 'mixed', label: '混合方法设计', icon: '⬡', description: '两条研究链与整合点（仅设计）' },
  { id: 'literature', label: '文献题录', icon: '❏', description: 'RIS/BibTeX/CSV/EndNote 导入与核验' },
]
const processing = ref(false)
const analysisRuns = ref([])
const analysisType = ref('qualitative')
const analysisQuestion = ref('')
const analysisMethod = ref('auto')
const interviewChat = ref(null)
const codingPanel = ref(null)
function jumpToCode(id) {
  if (id) codingPanel.value?.jump('open',id)
  else document.querySelector('.analysis-result-card')?.scrollIntoView({block:'start'})
}
async function changeCoding(data) {
  const run = analysisResult.value
  const url = '/projects/'+run.project_id+'/interview/runs/'+run.analysis_run_id+'/changes'
  processing.value = true
  try {
    const updated = await request(url,{method:'POST',body:JSON.stringify({...data, session_id:interviewChat.value?.getSession() || ''})})
    if (analysisResult.value?.analysis_run_id !== run.analysis_run_id || selectedProjectId.value!==run.project_id) return
    analysisResult.value=updated
    await nextTick()
    if(data.action.startsWith('rename')) codingPanel.value?.jump('axial',data.group || data.value)
    else {
      const index=run.output.open_codes.findIndex(c=>c.code_id===data.target)
      codingPanel.value?.jump('open',updated.output.open_codes[index]?.code_id || updated.output.open_codes.at(-1)?.code_id)
    }
    ElMessage.success('已保存为第 '+updated.output.coding_version+' 版')
    await loadAnalysisData()
  } catch(e) { ElMessage.error(e.message) } finally { processing.value=false }
}
const targetArtifact = ref('')
const interviewMethods = { auto:'按要求匹配（默认主题分析）', procedural_grounded_theory:'程序化扎根理论三级编码', thematic_analysis:'主题分析', framework_analysis:'框架分析', constructivist_grounded_theory:'建构主义扎根理论', extract:'仅整理访谈片段' }
const analysisSelectedSourceVersions = ref([])
const analysisSelectedDataset = ref('')
const analysisSelectedReportVersion = ref('')
const analysisQuestionnaireMode = ref('raw')
const analysisSelectedDatasetIds = ref([])
const analysisSheetName = ref('')
const analysisSelectedFields = ref([])
const analysisCrossFields = ref([])
const analysisMaterialInputRef = ref(null)
const analysisMaterialTarget = ref('qualitative')
const analysisMaterialType = ref('interview')
const analysisMaterialState = ref({ file: null, status: 'idle', progress: 0, message: '' })
// 阶段四：质性编码工作台开关
const taskHistory = ref(false)
watch(activeView, view=>{ if(view==='analysis') showSourcesPanel.value=false })
const showQuantWorkbench = ref(false)
const mixedChat = ref()
const questionnaireChat = ref()
const analysisTab = r => ({statistical:'quantitative',mixed_methods:'multi_source'}[r.analysis_type] || r.analysis_type)
const historyRuns = computed(() => analysisRuns.value.filter(r => analysisTab(r) === analysisType.value))
async function supplementAnalysis({kind,id,question,dictionary}) {
  analysisResult.value=null
  if (kind==='qualitative') {
    analysisSelectedSourceVersions.value=[id]
    analysisMethod.value='thematic_analysis'
  } else {
    analysisQuestionnaireMode.value=kind==='report'?'report':'raw'
    if(kind==='report') analysisSelectedReportVersion.value=id
    else analysisSelectedDataset.value=id
  }
  analysisType.value=kind==='qualitative'?kind:'quantitative'
  await nextTick()
  if(kind==='qualitative') interviewChat.value?.prepare(question)
  else questionnaireChat.value?.prepare(question,dictionary)
}
const questionnaireUpload = ref({ file: null, dictionary: null, status: 'idle', progress: 0, message: '' })
const questionnaireFileInputRef = ref(null)
const questionnaireDictionaryInputRef = ref(null)
const analysisResult = ref(null)
const datasets = ref([])
const datasetPreviewData = ref(null)
const reports = ref([])
const reportDetail = ref(null)
const reportTitle = ref('')
const reportType = ref('fieldwork_report')
const reportSelectedAnalysisIds = ref([])
const reportGenerationRequest = ref('')
const requestedAction = ref('')
const chatAttachments = ref([])
const chatFileInputRef = ref(null)
const chatUploadSequence = ref(0)
const chatDragActive = ref(false)
const sourcePickerVisible = ref(false)
const sourcePickerSelection = ref([])
const createDialogVisible = ref(false)
const projectForm = ref({ name: '', topic: '', description: '' })
const sourceDetailVisible = ref(false)
const sourceDetailTab = ref('overview')
const sourceDetail = ref(null)
const sourceDetailSegments = ref([])
const sourceDetailTasks = ref([])
const sourceDetailTotal = ref(0)
const sourceDetailPage = ref(1)
const sourceDetailPageSize = 20
const sourceDetailQuery = ref('')
const sourceDetailLoading = ref(false)
const sourceRawText = ref('')
const sourceRawMeta = ref(null)
const sourceRawLoading = ref(false)
const deletingSourceId = ref('')
const focusedEvidence = ref(null)
const composerRef = ref(null)

const navItems = [
  { id: 'projects', label: '我的项目', icon: '▱', enabled: true },
  { id: 'workspace', label: 'AI 工作台', icon: '✧', enabled: true },
  { id: 'design', label: '研究设计', icon: '◇', enabled: true },
  { id: 'sources', label: '资料管理', icon: '▤', enabled: true },
  { id: 'analysis', label: '研究分析', icon: '▥', enabled: true },
  { id: 'artifacts', label: '成果中心', icon: '▧', enabled: true },
  { id: 'library', label: '知识与案例库', icon: '❖', enabled: true },
  { id: 'account', label: '账号设置', icon: '◎', enabled: true },
  { id: 'admin', label: '管理员后台', icon: '⚙', enabled: true, adminOnly: true },
]
const libraryTabs = [
  { id: 'ich', label: '非遗资源建档', icon: '▨', description: '分类字典、字段规范与人工核验' },
  { id: 'cases', label: '田野调查案例库', icon: '▦', description: '真实案例参考与公开资料' },
  { id: 'knowledge', label: '专业知识库', icon: '⌘', description: '方言知识、术语与研究规范' },
]
const promptExamples = ['如何设计一份社区治理的半结构化访谈提纲？', '请根据当前项目资料分析受访者的主要观点。']
const capabilityCards = [
  { id: 'design', icon: '◇', title: '调查方法与研究设计', description: '制定方案、设计访谈提纲' },
  { id: 'sources', icon: '▤', title: '调查资料处理', description: '方言释义、文本整理与标准化' },
  { id: 'analysis', icon: '▥', title: '研究分析与成果生成', description: '主题编码、统计分析与报告' },
  { id: 'library', icon: '❖', title: '知识与案例库', description: '非遗建档、案例参考、专业知识' },
]

const currentProject = computed(() => projects.value.find((item) => item.project_id === selectedProjectId.value))
const activeProjects = computed(() => projects.value.filter((item) => item.status !== 'archived'))
const archivedProjects = computed(() => projects.value.filter((item) => item.status === 'archived'))
const visibleProjects = computed(() => (projectTab.value === 'archived' ? archivedProjects.value : activeProjects.value))
const currentProjectLabel = computed(() => currentProject.value?.name || '未选择项目')
const selectedCase = computed(() => cases.value.find((item) => item.case_id === selectedCaseId.value))
const ichArchive = ref(null)
const pageHeaders = {
  workspace: { title: 'AI 工作台' },
  projects: { title: '我的项目', description: '创建与管理研究项目，统一维护项目资料与研究进度。' },
  design: { title: '研究设计', description: '围绕研究问题，开展研究方案、访谈提纲及问卷设计。' },
  sources: { title: '项目资料', description: '管理研究资料，支持文件解析、内容审核与证据索引。' },
  analysis: { title: '研究分析', description: '开展访谈质性分析、问卷定量分析与混合方法分析。' },
  artifacts: { title: '成果中心', description: '统一管理研究成果，支持编辑、核验、审核与导出。' },
  ich: { title: '非遗资源分类与建档', description: '依据分类标准与著录规范，建立可核验的非遗资源档案。' },
  cases: { title: '田野调查案例库', description: '浏览真实案例与调查工具，为研究设计提供参考。' },
  knowledge: { title: '专业知识库', description: '查阅地域方言、专业术语与研究规范。' },
  account: { title: '个人账号设置', description: '管理个人信息、登录密码及账号安全。' },
  admin: { title: '管理员后台', description: '管理用户账号、服务额度及平台运营配置。' },
}
const currentPage = computed(() => {
  if (activeView.value === 'case-detail') {
    const item = selectedCase.value
    const meta = item?.metadata
    return {
      title: item?.title || '案例详情',
      description: item && [meta?.province || '地区待核验', meta?.category || '类别待核验', meta?.level || '级别待核验'].join(' · ')
    }
  }
  const key = activeView.value === 'library' ? libraryTab.value : activeView.value
  return pageHeaders[key] || pageHeaders.workspace
})
const sourceRows = computed(() => sources.value.map((source) => {
  const version = (versionsBySource.value[source.source_id] || [])[0]
  return {
    ...source,
    fileName: version?.file_name || source.title,
    processStatus: version?.process_status || 'UPLOADED',
    reviewStatus: version?.review_status || 'NOT_REQUIRED',
    indexStatus: version?.index_status || 'NOT_INDEXED',
    segmentCount: version?.segment_count || 0,
    versionId: version?.source_version_id || source.latest_version_id,
    fileSize: version?.file_size ?? null,
    metadata: version?.metadata || {},
    uploadedAt: version?.created_at || source.created_at,
  }
}))
const evidenceItems = computed(() => {
  const activeSourceIds = new Set(sourceRows.value.map((source) => source.source_id))
  return messages.value.flatMap((message) => message.result?.evidence || []).slice(-6).reverse().map((evidence) => {
    if (evidence.resource_scope === 'project' && evidence.source_id && !activeSourceIds.has(evidence.source_id)) {
      return { ...evidence, source_deleted: true, source_title: '来源资料已删除', quote: '' }
    }
    return evidence
  })
})
const hasMessages = computed(() => messages.value.length > 0)
const designPlan = computed(() => design.value?.plan_markdown || '')
const designSections = computed(() => design.value?.sections || [])
const designMissingLabels = computed(() => design.value?.missing_labels || [])
const designBriefFields = computed(() => design.value?.brief_fields || [])
const designPlanTitle = computed(() => design.value?.title || currentProject.value?.topic || currentProject.value?.name || '研究方案')
const designBody = computed(() => String(designPlan.value || '').replace(/^#\s+.*(?:\n|$)/, '').trimStart())
const selectedSourceCount = computed(() => selectedSourceIds.value.length)
const detailVersion = computed(() => sourceDetail.value?.version || null)
const detailPageCount = computed(() => Math.max(1, Math.ceil(sourceDetailTotal.value / sourceDetailPageSize)))
const readyAnalysisRows = computed(() => sourceRows.value.filter((item) => item.versionId && item.processStatus === 'READY'))
const interviewSourceOptions = computed(() => readyAnalysisRows.value
  .filter((item) => ['interview', 'observation'].includes(String(item.source_type || 'interview')))
  .filter(item => /\.(txt|md|markdown|docx?|pdf)$/i.test(item.fileName) && !/访谈提纲|采访提纲|访谈大纲|观点摘要|研究者摘要|整理说明/.test(item.fileName))
  .map((item) => ({ id: item.versionId, label: item.fileName, sourceId: item.source_id, segmentCount: item.segmentCount, indexStatus: item.indexStatus })))
const reportSourceOptions = computed(() => {
  const statisticsHint = /(统计|汇总|结果|报告|频数|均值|问卷|量表|summary|statistic|report)/i
  return readyAnalysisRows.value
    .filter((item) => /\.(md|markdown|txt)$/i.test(String(item.fileName || '')))
    .filter((item) => {
      const type = String(item.source_type || '')
      if (type === 'questionnaire' || type === 'dataset') return true
      return statisticsHint.test(String(item.fileName || '')) || statisticsHint.test(String(item.title || ''))
    })
    .map((item) => ({ id: item.versionId, label: item.fileName, sourceId: item.source_id, segmentCount: item.segmentCount }))
})
const multiSourceGroups = computed(() => {
  const labels = { interview: '访谈资料', literature: '文献资料', questionnaire: '问卷与统计数据', observation: '观察记录' }
  const groups = [
    { key: 'interview', label: labels.interview, items: [] },
    { key: 'literature', label: labels.literature, items: [] },
    { key: 'questionnaire', label: labels.questionnaire, items: [] },
    { key: 'observation', label: labels.observation, items: [] },
  ]
  const index = Object.fromEntries(groups.map((group) => [group.key, group]))
  for (const item of readyAnalysisRows.value) {
    const type = String(item.source_type || 'interview')
    // Spreadsheets are offered through the dataset list instead, so a raw file
    // is not listed twice in the multi-source picker.
    if (/\.(csv|xlsx|xls)$/i.test(String(item.fileName || ''))) continue
    const group = index[type] || index.interview
    group.items.push({ id: item.versionId, label: item.fileName, sourceId: item.source_id, segmentCount: item.segmentCount, indexStatus: item.indexStatus })
  }
  return groups.filter((group) => group.items.length)
})
const selectedAnalysisRuns = computed(() => analysisRuns.value.filter((item) => reportSelectedAnalysisIds.value.includes(item.analysis_run_id)))
const analysisFindings = computed(() => analysisResult.value?.output?.core_findings || [])
const analysisCharts = computed(() => analysisResult.value?.output?.charts || [])
const analysisTables = computed(() => analysisResult.value?.output?.tables || [])
const analysisEvidenceList = computed(() => {
  const output = analysisResult.value?.output || {}
  if (Array.isArray(output.views) && output.views.length) {
    return output.views.map((item) => ({ quote: item.quote, source: item.source_title || '访谈资料', locator: item.locator, id: item.evidence_id, speaker: item.speaker }))
  }
  if (Array.isArray(output.evidence) && output.evidence.length) {
    return output.evidence.map((item) => ({ quote: item.quote, source: item.source_title || item.file_name || '来源资料', locator: item.locator, id: item.evidence_id, speaker: '' }))
  }
  return []
})
const analysisScopeSummary = computed(() => {
  const output = analysisResult.value?.output || {}
  const chips = []
  if (output.scope?.source_count) chips.push(`资料 ${output.scope.source_count} 份`)
  if (output.scope?.segment_count) chips.push(`片段 ${output.scope.segment_count} 个`)
  if (output.scope?.speaker_counts?.respondent) chips.push(`受访者 ${output.scope.speaker_counts.respondent} 段`)
  if (output.report_scope) chips.push(`统计表 ${output.report_scope.table_count} 张`, `指标 ${output.report_scope.metric_count} 项`)
  if (output.effective_n) chips.push(`有效记录 ${output.effective_n} 条`)
  if (output.scope?.group_count) chips.push(`资料组 ${output.scope.group_count} 组`)
  if (output.data_basis === 'aggregated_report') chips.push('已有汇总结果 · 非原始数据')
  return chips
})
function evidenceLocator(locator) {
  if (!locator) return '来源位置待定'
  if (locator.page && locator.row_id) return `${locator.page} · ${locator.row_id}`
  if (locator.page) return String(locator.page)
  if (locator.row_id) return String(locator.row_id)
  if (locator.line) return `第 ${locator.line} 行${locator.section ? ' · ' + locator.section : ''}`
  if (locator.paragraph) return `第 ${locator.paragraph} 段`
  return '来源位置待定'
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {})
  const csrf = document.cookie.split('; ').find((item) => item.startsWith('wenye_csrf='))?.split('=')[1]
  if (csrf) headers.set('X-CSRF-Token', decodeURIComponent(csrf))
  // 字符串 body 默认就是 JSON：漏写这个头会让 FastAPI 收到 text/plain，直接 422，
  // 而前端只看到「请求失败」，很难查。FormData 上传不受影响。
  if (typeof options.body === 'string' && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(api + path, { ...options, headers, credentials: 'include' })
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    if (response.status === 401 && authReady.value && authUser.value) {
      clearPrivateWorkspace()
      authMessage.value = '登录状态已失效，请重新登录。'
    }
    if (response.status===404 && body.detail==='Not Found' && path.includes('/interview/')) {
      throw new Error('访谈接口未注册（HTTP 404），请检查当前后端版本并重启服务。')
    }
    const error = new Error(body.detail?.message || body.detail || response.statusText)
    error.status = response.status
    error.code = response.headers.get('X-Email-Error') || body.detail?.code || ''
    throw error
  }
  return body
}
function rememberVerificationEmail(email) {
  const normalized = String(email || '').trim()
  authForm.value.email = normalized
  if (normalized) localStorage.setItem(pendingVerificationEmailKey, normalized)
}
function forgetVerificationEmail() {
  localStorage.removeItem(pendingVerificationEmailKey)
}
function stopVerificationCooldown() {
  if (verificationCooldownTimer) {
    window.clearInterval(verificationCooldownTimer)
    verificationCooldownTimer = null
  }
}
function startVerificationCooldown(seconds = 60) {
  stopVerificationCooldown()
  verificationCooldown.value = seconds
  verificationCooldownTimer = window.setInterval(() => {
    verificationCooldown.value = Math.max(0, verificationCooldown.value - 1)
    if (!verificationCooldown.value) stopVerificationCooldown()
  }, 1000)
}
function openVerification(email = authForm.value.email, message = '') {
  rememberVerificationEmail(email)
  authForm.value.password = ''
  authForm.value.verificationToken = ''
  authMode.value = 'verify'
  authMessage.value = message
}
async function resendVerification() {
  const email = String(authForm.value.email || '').trim()
  if (!email) {
    authMessage.value = '请先填写注册邮箱。'
    return
  }
  if (verificationCooldown.value > 0) return
  authLoading.value = true
  authMessage.value = ''
  try {
    const result = await request('/auth/resend-verification', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email }) })
    rememberVerificationEmail(email)
    if (result.test_token) authForm.value.verificationToken = result.test_token
    authMessage.value = result.test_token ? '验证邮件已处理，请输入测试环境验证凭证。' : (result.message || '验证邮件已发送，请查收邮箱。')
    startVerificationCooldown(60)
  } catch (error) {
    authMessage.value = error.message || '验证邮件发送失败，请稍后重试。'
  } finally { authLoading.value = false }
}
function clearPrivateWorkspace() {
  authUser.value = null
  quota.value = null
  resetConversation()
  projects.value = []
  sources.value = []
  versionsBySource.value = {}
  analysisRuns.value = []
  datasets.value = []
  reports.value = []
  analysisResult.value = null
  analysisSelectedSourceVersions.value = []
  analysisSelectedReportVersion.value = ''
  analysisSelectedDatasetIds.value = []
  analysisSelectedDataset.value = ''
  datasetPreviewData.value = null
  analysisMaterialState.value = { file: null, status: 'idle', progress: 0, message: '' }
  selectedProjectId.value = ''
  selectedSourceIds.value = []
  caseResources.value = []
  caseResourcesPage.value = 1
  caseResourcesTotal.value = 0
  caseResourcesVisible.value = false
  chatAttachments.value = []
  questionnaireUpload.value = { file: null, dictionary: null, status: 'idle', progress: 0, message: '' }
  knowledgeDetail.value = null
  knowledgeDetailVisible.value = false
  sourceDetail.value = null
  sourceDetailVisible.value = false
  sourceDetailSegments.value = []
  sourceDetailTasks.value = []
  design.value = null
  designMessages.value = []
  designInput.value = ''
  designEditing.value = false
  designDraft.value = ''
}
async function loadAuth() {
  try { authConfig.value = await request('/auth/config'); judgeCredentials.value = { loginName: authConfig.value.judge_login_name || 'judge01', password: '' }; const result = await request('/auth/me'); authUser.value = result.user; quota.value = result.quota }
  catch { authUser.value = null }
  finally { authReady.value = true }
}
async function submitAuth() {
  authMessage.value = ''; authLoading.value = true
  try {
    if (authTab.value === 'judge') {
      // 评委体验登录：复用现有登录接口，用登录名（非邮箱）匹配。
      const result = await request('/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: judgeCredentials.value.loginName, password: judgeCredentials.value.password }) }); authUser.value = result.user; quota.value = result.quota; forgetVerificationEmail(); await bootstrapWorkspace()
    } else if (authMode.value === 'login') {
      const result = await request('/auth/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: authForm.value.email, password: authForm.value.password }) }); authUser.value = result.user; quota.value = result.quota; forgetVerificationEmail(); await bootstrapWorkspace()
    } else if (authMode.value === 'register') {
      const email = authForm.value.email
      const result = await request('/auth/register', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: authForm.value.password, display_name: authForm.value.displayName || '研究者', accept_terms: authForm.value.acceptTerms, privacy_policy_version: authConfig.value.privacy_policy_version }) }); rememberVerificationEmail(email); authForm.value.password = ''; authForm.value.verificationToken = result.test_token || ''; authMessage.value = result.test_token ? '注册成功，请输入测试环境验证凭证。' : '注册成功，请查收验证邮件后输入验证凭证。'; authMode.value = 'verify'; startVerificationCooldown(60)
    } else if (authMode.value === 'verify') {
      await request('/auth/verify-email', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: authForm.value.verificationToken }) }); authForm.value.verificationToken = ''; authForm.value.password = ''; authMessage.value = '邮箱验证成功，请登录。'; authMode.value = 'login'; stopVerificationCooldown(); forgetVerificationEmail()
    } else if (authMode.value === 'reset-confirm') {
      await request('/auth/reset-password', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: authForm.value.resetToken, new_password: authForm.value.newPassword }) }); authMessage.value = '密码已重置，请登录。'; authMode.value = 'login'
    } else {
      const result = await request('/auth/request-password-reset', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: authForm.value.email }) }); authForm.value.resetToken = result.test_token || ''; authMessage.value = result.test_token ? '请输入测试环境重置凭证和新密码。' : result.message; authMode.value = result.test_token ? 'reset-confirm' : 'reset'
    }
  } catch (error) {
    if (authTab.value === 'judge') {
      authMessage.value = error.message
    } else if (authMode.value === 'login' && error.status === 403 && error.message.includes('邮箱验证')) {
      openVerification(authForm.value.email, '该账号尚未完成邮箱验证，请输入验证凭证或重新发送验证邮件。')
    } else if (authMode.value === 'register' && error.status === 409) {
      openVerification(authForm.value.email, '该邮箱已注册。若尚未验证，请输入已有凭证或重新发送验证邮件；已验证账号请返回登录。')
    } else if (authMode.value === 'register' && error.status === 503) {
      openVerification(authForm.value.email, '账号已创建，但验证邮件发送失败。请检查邮箱后点击“重新发送验证邮件”。')
    } else {
      authMessage.value = error.message
    }
  } finally {
    judgeCredentials.value.password = ''
    authLoading.value = false
  }
}
async function loadAdmin() {
  if (authUser.value?.role !== 'admin') return
  try {
    const [users, usage, config] = await Promise.all([request('/auth/admin/users'), request('/auth/admin/usage'), request('/auth/config')])
    adminUsers.value = users.users || []; adminUsage.value = usage.usage || []; adminGlobalUsage.value = usage.global || null; adminRegistrationEnabled.value = Boolean(config.registration_enabled); adminModelServiceEnabled.value = config.model_service_enabled !== false
  } catch (error) { ElMessage.error('管理员数据加载失败：' + error.message) }
  loadAdminSkills()
}
async function loadAdminSkills() {
  if (authUser.value?.role !== 'admin') return
  adminSkillLoading.value = true
  try {
    const [skills, runs] = await Promise.all([request('/skills'), request('/admin/skill-runs?limit=15')])
    adminSkills.value = skills || []
    adminSkillRuns.value = runs || []
  } catch (error) { ElMessage.error('Skill 数据加载失败：' + error.message) }
  finally { adminSkillLoading.value = false }
}
async function syncSkillRegistry() {
  try {
    const result = await request('/admin/skills/sync', { method: 'POST' })
    ElMessage.success(`已登记 ${result.registered.length} 个新版本，冲突 ${result.conflicts.length} 个`)
    await loadAdminSkills()
  } catch (error) { ElMessage.error('Skill 目录同步失败：' + error.message) }
}
async function toggleSkillStatus(item) {
  const next = item.status === 'enabled' ? 'disabled' : 'enabled'
  try {
    await request('/admin/skills/' + encodeURIComponent(item.skill_version_id) + '/status', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: next, note: '管理后台操作' }) })
    ElMessage.success(next === 'enabled' ? '已启用该版本' : '已停用该版本')
    await loadAdminSkills()
  } catch (error) { ElMessage.error('Skill 状态更新失败：' + error.message) }
}
async function toggleRegistration() {
  try { const result = await request('/auth/admin/registration', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: !adminRegistrationEnabled.value }) }); adminRegistrationEnabled.value = result.registration_enabled; ElMessage.success(result.registration_enabled ? '公开注册已开启' : '公开注册已关闭') } catch (error) { ElMessage.error('注册开关更新失败：' + error.message) }
}
async function toggleModelService() {
  try { const result = await request('/auth/admin/model-service', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: !adminModelServiceEnabled.value }) }); adminModelServiceEnabled.value = result.model_service_enabled; ElMessage.success(result.model_service_enabled ? '模型服务已恢复' : '模型服务已暂停') } catch (error) { ElMessage.error('模型服务开关更新失败：' + error.message) }
}
async function createInvite() {
  if (!inviteForm.value.loginName || !inviteForm.value.password) { ElMessage.warning('请填写登录名和初始密码'); return }
  inviteLoading.value = true; inviteResult.value = null
  try {
    const result = await request('/auth/admin/invite', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ login_name: inviteForm.value.loginName, display_name: inviteForm.value.displayName, password: inviteForm.value.password }) })
    inviteResult.value = result
    inviteForm.value = { loginName: '', displayName: '', password: '' }
    ElMessage.success('评委账号已创建')
    await loadAdmin()
  } catch (error) { ElMessage.error('账号创建失败：' + error.message) } finally { inviteLoading.value = false }
}
function switchAuthTab(tab) {
  judgeCredentials.value.password = ''
  authTab.value = tab
  authMessage.value = ''
  if (tab === 'normal') authMode.value = 'login'
}
async function toggleJudgeLogin() {
  try { const result = await request('/auth/admin/judge-config', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled: !authConfig.value.judge_login_enabled }) }); authConfig.value.judge_login_enabled = result.judge_login_enabled; authConfig.value.judge_login_name = result.judge_login_name; judgeCredentials.value.loginName = result.judge_login_name; ElMessage.success(result.judge_login_enabled ? '体验入口已开启' : '体验入口已关闭') } catch (error) { ElMessage.error('体验入口更新失败：' + error.message) }
}
async function saveJudgeConfig() {
  if (!judgeConfigForm.value.loginName && !judgeConfigForm.value.password) { ElMessage.warning('请填写要修改的登录名或密码'); return }
  judgeConfigLoading.value = true
  try {
    const body = {}
    if (judgeConfigForm.value.loginName) body.login_name = judgeConfigForm.value.loginName
    if (judgeConfigForm.value.password) body.password = judgeConfigForm.value.password
    const result = await request('/auth/admin/judge-config', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    authConfig.value.judge_login_name = result.judge_login_name
    judgeCredentials.value.loginName = result.judge_login_name
    judgeConfigForm.value = { loginName: '', password: '' }
    ElMessage.success('体验账号已更新')
  } catch (error) { ElMessage.error('体验账号更新失败：' + error.message) } finally { judgeConfigLoading.value = false }
}
async function updateAdminUserStatus(item) {
  const nextStatus = item.status === 'active' ? 'disabled' : 'active'
  try { const result = await request('/auth/admin/users/' + encodeURIComponent(item.user_id) + '/status', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: nextStatus }) }); item.status = result.user.status; ElMessage.success('账号状态已更新') } catch (error) { ElMessage.error('账号状态更新失败：' + error.message) }
}
async function saveProfile() {
  try { const result = await request('/auth/profile', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ display_name: authForm.value.displayName || authUser.value.display_name }) }); authUser.value = result.user; ElMessage.success('账号信息已保存') } catch (error) { ElMessage.error('账号信息保存失败：' + error.message) }
}
async function changePassword() {
  try { await request('/auth/change-password', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ current_password: authForm.value.currentPassword, new_password: authForm.value.newPassword }) }); authForm.value.currentPassword = ''; authForm.value.newPassword = ''; await logout(); authMode.value = 'login'; ElMessage.success('密码已修改，请重新登录') } catch (error) { ElMessage.error('密码修改失败：' + error.message) }
}
async function logout() {
  try { await request('/auth/logout', { method: 'POST' }) } catch { /* session may already be expired */ }
  clearPrivateWorkspace()
}
async function bootstrapWorkspace() {
  await Promise.all([loadProjects(), loadCases(), loadKnowledge()])
  if (selectedProjectId.value) { await loadSources(selectedProjectId.value); await loadAnalysisData(selectedProjectId.value) }
}
async function loadProjects() {
  try {
    projects.value = await request('/projects')
    if (!projects.value.some((item) => item.project_id === selectedProjectId.value)) {
      selectedProjectId.value = (projects.value.find((item) => item.status !== 'archived') || projects.value[0])?.project_id || ''
    }
  } catch (error) { ElMessage.error('项目加载失败：' + error.message) }
}
async function loadCases() {
  try { cases.value = await request('/cases') } catch (error) { ElMessage.error('案例库加载失败：' + error.message) }
}
async function loadCaseMaterials(caseId = selectedCaseId.value) {
  if (!caseId) return
  caseMaterialsLoading.value = true
  try {
    const response = await request('/cases/' + encodeURIComponent(caseId) + '/public-materials')
    caseMaterialCategories.value = response.categories || []
    caseMaterials.value = response.materials || []
    caseResourcesTotal.value = Number(response.total || 0)
    caseResourcesVisible.value = true
    // 默认选中第一个有资料的分类
    const firstNonEmpty = (response.categories || []).find((c) => c.count > 0)
    if (firstNonEmpty) activeMaterialCategory.value = firstNonEmpty.category
  } catch (error) {
    caseMaterials.value = []
    caseMaterialCategories.value = []
    caseResourcesTotal.value = 0
    ElMessage.error('公开案例资料加载失败：' + error.message)
  } finally { caseMaterialsLoading.value = false }
}
function loadCaseResources(caseId = selectedCaseId.value) {
  // 兼容旧调用：统一走新的聚合资料接口
  return loadCaseMaterials(caseId)
}
function filteredCaseMaterials() {
  return caseMaterials.value.filter((m) => m.category === activeMaterialCategory.value)
}
async function openMaterialDetail(item) {
  if (!item || !item.material_id) return
  try {
    selectedMaterial.value = await request('/cases/' + encodeURIComponent(item.case_id || selectedCaseId.value) + '/materials/' + encodeURIComponent(item.material_id))
  } catch {
    selectedMaterial.value = item
  }
  materialDetailVisible.value = true
}
function selectMaterialCategory(category) {
  activeMaterialCategory.value = category
}
function categoryIcon(category) {
  return { literature: '📄', interview: '🎙', report: '📋', questionnaire: '📊' }[category] || '▤'
}
function categoryLabel(category) {
  return { literature: '文献资料', interview: '访谈资料', report: '调查报告', questionnaire: '问卷统计' }[category] || '资料'
}
function openCaseDetail(item, tab = 'overview') {
  if (!item) return
  selectedCaseId.value = item.case_id
  caseDetailTab.value = tab
  activeView.value = 'case-detail'
  caseResourcesPage.value = 1
  if (tab === 'resources') loadCaseMaterials(item.case_id)
}
function backToCases() {
  libraryTab.value = 'cases'
  activeView.value = 'library'
  caseResourcesVisible.value = false
  materialDetailVisible.value = false
  selectedMaterial.value = null
}
function switchCaseDetailTab(tab) {
  caseDetailTab.value = tab
  if (tab === 'resources' && !caseMaterials.value.length) loadCaseMaterials(selectedCaseId.value)
}
function openCaseResources(item) {
  selectedCaseId.value = item.case_id
  caseResourcesPage.value = 1
  loadCaseMaterials(item.case_id)
  caseDetailTab.value = 'resources'
  activeView.value = 'case-detail'
}
function changeCaseResourcesPage(page) {
  caseResourcesPage.value = page
  loadCaseResources()
}
async function loadKnowledge() {
  try {
    const response = await request('/knowledge/resources')
    knowledgeResources.value = response.resources || []
    await searchKnowledge()
  } catch (error) { ElMessage.error('知识库加载失败：' + error.message) }
}
async function searchKnowledge() {
  if (knowledgeKind.value === 'rules') return
  knowledgeLoading.value = true
  try {
    const params = new URLSearchParams({ kind: knowledgeKind.value, query: knowledgeQuery.value, page: String(knowledgePage.value), limit: String(knowledgePageSize.value) })
    if (knowledgeField.value) params.set('field', knowledgeField.value)
    if (knowledgeRegion.value) params.set('region', knowledgeRegion.value)
    const response = await request('/knowledge/search?' + params.toString())
    knowledgeResults.value = response.results || []
    knowledgeTotal.value = Number(response.total || knowledgeResults.value.length)
    knowledgeFields.value = response.fields || knowledgeFields.value
    knowledgeRegions.value = response.regions || []
  } catch (error) { knowledgeResults.value = []; knowledgeTotal.value = 0; ElMessage.error('知识检索失败：' + error.message) } finally { knowledgeLoading.value = false }
}
function selectKnowledgeKind(kind) {
  knowledgeKind.value = kind
  knowledgePage.value = 1
  knowledgeField.value = ''
  knowledgeRegion.value = ''
  knowledgeFields.value = []
  knowledgeRegions.value = []
  knowledgeDetail.value = null
  searchKnowledge()
}
function clearKnowledgeFilters() {
  knowledgeQuery.value = ''
  knowledgeField.value = ''
  knowledgeRegion.value = ''
  knowledgePage.value = 1
  searchKnowledge()
}
function knowledgePageChanged(page) {
  knowledgePage.value = page
  searchKnowledge()
}
async function openKnowledgeDetail(item) {
  try { knowledgeDetail.value = await request('/knowledge/entries/' + encodeURIComponent(item.entry_id)) } catch { knowledgeDetail.value = item }
  knowledgeDetailVisible.value = true
}
async function loadSources(projectId = selectedProjectId.value) {
  if (!projectId) { sources.value = []; versionsBySource.value = {}; return }
  try {
    const list = await request('/projects/' + projectId + '/sources')
    const entries = await Promise.all(list.map(async (source) => {
      try { return [source.source_id, await request('/sources/' + source.source_id + '/versions')] } catch { return [source.source_id, []] }
    }))
    sources.value = list
    versionsBySource.value = Object.fromEntries(entries)
  } catch (error) {
    sources.value = []; versionsBySource.value = {}
    ElMessage.error('资料加载失败：' + error.message)
  }
}
async function loadAnalysisData(projectId = selectedProjectId.value) {
  if (!projectId) { analysisRuns.value = []; datasets.value = []; reports.value = []; return }
  try {
    const [runs, datasetResponse, reportResponse] = await Promise.all([
      request('/projects/' + projectId + '/analysis-runs'),
      request('/projects/' + projectId + '/datasets'),
      request('/projects/' + projectId + '/reports'),
    ])
    analysisRuns.value = runs || []
    datasets.value = datasetResponse.datasets || []
    reports.value = reportResponse.reports || []
  } catch (error) { ElMessage.error('研究分析数据加载失败：' + error.message) }
}
async function previewDataset() {
  if (!selectedProjectId.value || !analysisSelectedDataset.value) return
  try {
    const query = analysisSheetName.value ? '?sheet_name=' + encodeURIComponent(analysisSheetName.value) : ''
    datasetPreviewData.value = await request('/projects/' + selectedProjectId.value + '/datasets/' + analysisSelectedDataset.value + '/preview' + query)
    analysisSheetName.value = datasetPreviewData.value.sheet_name || ''
    if (!analysisSelectedFields.value.length) analysisSelectedFields.value = (datasetPreviewData.value.columns || []).map((item) => item.name).slice(0, 8)
  } catch (error) { datasetPreviewData.value = null; ElMessage.error('问卷预览失败：' + error.message) }
}
async function selectDataset() {
  analysisSheetName.value = ''
  analysisSelectedFields.value = []
  analysisCrossFields.value = []
  datasetPreviewData.value = null
  await previewDataset()
}
function openQuestionnaireUpload() {
  if (!selectedProjectId.value) { ElMessage.warning('请先选择或创建研究项目'); return }
  questionnaireFileInputRef.value?.click()
}
function chooseQuestionnaireFile(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  questionnaireUpload.value = { ...questionnaireUpload.value, file, status: 'ready', progress: 0, message: '' }
}
function openQuestionnaireDictionary() {
  if (!questionnaireUpload.value.file) { ElMessage.warning('请先选择问卷数据文件'); return }
  questionnaireDictionaryInputRef.value?.click()
}
function chooseQuestionnaireDictionary(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  questionnaireUpload.value = { ...questionnaireUpload.value, dictionary: file, status: 'ready', message: '' }
}
async function uploadQuestionnaireDataset() {
  const state = questionnaireUpload.value
  if (!selectedProjectId.value || !state.file) { ElMessage.warning('请选择问卷数据文件'); return }
  questionnaireUpload.value = { ...state, status: 'uploading', progress: 15, message: '正在上传问卷数据…' }
  try {
    const form = new FormData()
    form.append('file', state.file)
    form.append('source_type', 'questionnaire')
    form.append('title', state.file.name.replace(/\.[^/.]+$/, ''))
    if (state.dictionary) form.append('dictionary_file', state.dictionary)
    const source = await request('/projects/' + selectedProjectId.value + '/sources', { method: 'POST', body: form })
    questionnaireUpload.value = { ...questionnaireUpload.value, status: 'processing', progress: 45, message: '文件已上传，正在解析并建立数据集…' }
    const task = source.latest_version_id ? await request('/source-versions/' + source.latest_version_id + '/process', { method: 'POST' }) : null
    const completed = task?.task_id ? await waitForTask(task.task_id, 120000) : null
    const datasetId = completed?.result_id || ''
    await loadSources(selectedProjectId.value)
    await loadAnalysisData(selectedProjectId.value)
    const matched = datasets.value.find((item) => item.dataset_version_id === datasetId) || datasets.value.find((item) => item.source_id === source.source_id) || datasets.value.find((item) => item.file_name === state.file.name)
    if (!matched) throw new Error('解析完成但未生成可用问卷数据集')
    analysisSelectedDataset.value = matched.dataset_version_id
    analysisSheetName.value = ''
    analysisSelectedFields.value = []
    analysisCrossFields.value = []
    await previewDataset()
    questionnaireUpload.value = { file: null, dictionary: null, status: 'success', progress: 100, message: '上传并解析成功，已自动选中新数据集。' }
    ElMessage.success('问卷数据已上传并自动选中')
  } catch (error) {
    questionnaireUpload.value = { ...questionnaireUpload.value, status: 'failed', progress: 0, message: error.message || '上传或解析失败' }
    ElMessage.error('问卷数据处理失败：' + (error.message || '请重试'))
  }
}
function resetQuestionnaireUpload() {
  questionnaireUpload.value = { file: null, dictionary: null, status: 'idle', progress: 0, message: '' }
}
function openAnalysisMaterial(target) {
  if (!selectedProjectId.value) { ElMessage.warning('请先选择研究项目'); return }
  analysisMaterialTarget.value = target
  analysisMaterialInputRef.value?.click()
}
function analysisMaterialAccept(target) {
  if (target === 'raw') return '.csv,.xlsx,.xls'
  if (target === 'report') return '.md,.markdown,.txt'
  if (target === 'multi') return '.csv,.xlsx,.xls,.md,.markdown,.txt,.docx,.pdf'
  return '.txt,.md,.docx,.pdf'
}
async function uploadAnalysisMaterial(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file || !selectedProjectId.value) return
  const target = analysisMaterialTarget.value
  const spreadsheet = /\.(csv|xlsx|xls)$/i.test(file.name)
  let sourceType = 'interview'
  if (target === 'raw' || target === 'report') sourceType = 'questionnaire'
  else if (spreadsheet) sourceType = 'questionnaire'
  else if (target === 'multi') sourceType = analysisMaterialType.value || 'interview'
  analysisMaterialState.value = { file, status: 'uploading', progress: 15, message: '正在上传资料…' }
  try {
    const form = new FormData()
    form.append('file', file)
    form.append('source_type', sourceType)
    form.append('title', file.name.replace(/\.[^/.]+$/, ''))
    const source = await request('/projects/' + selectedProjectId.value + '/sources', { method: 'POST', body: form })
    analysisMaterialState.value = { file, status: 'processing', progress: 45, message: '文件已上传，正在解析并建立索引…' }
    if (source.latest_version_id) {
      const task = await request('/source-versions/' + source.latest_version_id + '/process', { method: 'POST' })
      if (task?.task_id) await waitForTask(task.task_id, 240000)
    }
    analysisMaterialState.value = { file, status: 'success', progress: 100, message: '资料已解析完成，可开始分析。' }
    await loadSources(selectedProjectId.value)
    await loadAnalysisData(selectedProjectId.value)
    const versionId = source.latest_version_id
    if (target === 'multi') {
      mixedChat.value?.selectFile(versionId)
    } else if (target === 'qualitative') {
      if (versionId && !analysisSelectedSourceVersions.value.includes(versionId)) analysisSelectedSourceVersions.value.push(versionId)
    } else if (target === 'report') {
      analysisSelectedReportVersion.value = versionId || ''
    } else if (target === 'raw') {
      const matched = datasets.value.find((item) => item.source_id === source.source_id)
      if (matched) { analysisSelectedDataset.value = matched.dataset_version_id; await previewDataset() }
    }
    ElMessage.success('资料已上传并选中')
  } catch (error) {
    analysisMaterialState.value = { file, status: 'failed', progress: 0, message: error.message || '上传或解析失败' }
    ElMessage.error('资料上传失败：' + (error.message || '请重试'))
  }
}
function clearAnalysisMaterialState() {
  analysisMaterialState.value = { file: null, status: 'idle', progress: 0, message: '' }
}
function runTitle(run) {
  return run.output?.name || ({mixed_methods:'混合方法综合分析',statistical:'问卷统计分析'}[run.analysis_type]) || analysisModeLabel(run.output)
}
function reviewText(run) {
  return ({ ACCEPTED:'已审核', APPROVED:'已审核', NEEDS_REVISION:'需修订', REJECTED:'已退回' })[run.review_status] || '待核验'
}
async function reviewAnalysis(run) {
  try {
    if (run.output?.needs_integration) return ElMessage.warning('请先补充编码并重新整合，再审核该版本。')
    const endpoint = {mixed_methods:'mixed-methods',statistical:'statistics/runs'}[run.analysis_type]
    const approved = ['APPROVED','ACCEPTED'].includes(run.review_status)
    await ElMessageBox.confirm(approved ? '将本次分析退回待核验状态？' : endpoint ? '请核对样本口径、来源、计算结果和解释边界。报告仍需单独审核。' : '请确认已逐项核对引文、编码与结论。通过后将一并确认本版待审编码，报告仍需单独审核。', '人工审核', { confirmButtonText:approved ? '退回核验' : '审核通过', cancelButtonText:'取消' })
    const updated = endpoint ? await request('/'+endpoint+'/'+run.analysis_run_id+'/review', {
      method:'POST', body:JSON.stringify({decision:approved?'NEEDS_REVISION':'ACCEPTED'})
    }) : await request('/analysis-runs/' + run.analysis_run_id, { method:'PATCH', body:JSON.stringify({ review_status:approved ? 'PENDING' : 'APPROVED' }) })
    if (analysisResult.value?.analysis_run_id === run.analysis_run_id) analysisResult.value = updated
    await loadAnalysisData()
  } catch (e) { if (e.message) ElMessage.error(e.message) }
}
async function analysisReport(run, forExport=false) {
  if (run.output?.needs_integration) return ElMessage.warning('请先补充编码并重新整合，再生成报告。')
  processing.value = true
  try {
    const base = '/projects/' + run.project_id + '/artifact-center'
    const center = await request(base)
    const existing = center.kinds.flatMap(k => k.artifacts).find(a => a.latest?.source_ref_id === run.analysis_run_id)
    const artifact = forExport && existing ? existing : await request(base + '/from-analysis/' + run.analysis_run_id, {
      method:'POST', body:JSON.stringify({ title:runTitle(run) + ' · 报告' })
    })
    taskHistory.value=false
    targetArtifact.value = artifact.artifact_id
    activeView.value = 'artifacts'
    if (forExport) ElMessage.info('请在成果中心核验并审核报告，再选择导出格式。')
  } catch (e) { ElMessage.error(e.message) } finally { processing.value = false }
}
async function locateAnalysisEvidence(e) {
  const row = sourceRows.value.find(s => s.source_id === e.source_id || (versionsBySource.value[s.source_id]||[]).some(v=>v.source_version_id===e.source_version_id))
  if (!row) return ElMessage.info('来源已删除或不可访问')
  focusedEvidence.value = e
  await openSourceDetail({ ...row, versionId:e.source_version_id || row.versionId }, 'evidence',
    e.locator?.row_id || e.quote?.slice(0,20) || '')
}
async function confirmInterviewAccess() {
  const base = '/projects/' + selectedProjectId.value
  const policies = await request(base + '/source-policies')
  const selected = sourceRows.value.filter(s => analysisSelectedSourceVersions.value.includes(s.versionId))
    .map(s=>({sourceId:s.source_id,label:s.fileName}))
  const missing = selected.filter(s => !policies.some(p => p.source_id === s.sourceId && p.allow_llm && p.consent_status === 'granted'))
  if (!missing.length) return
  await ElMessageBox.confirm('以下资料尚未授权模型处理。请确认已取得受访者许可、完成脱敏，并允许将这些资料用于模型分析。\n' + missing.map(s => s.label).join('、'), '确认资料授权', {confirmButtonText:'授权并分析', cancelButtonText:'取消'})
  for (const item of missing) {
    const p = policies.find(p => p.source_id === item.sourceId)
    if (!p) throw new Error('资料状态已变化，请刷新后重试。')
    await request(base + '/sources/' + item.sourceId + '/policy', {method:'PUT', body:JSON.stringify({
      allow_llm:true, consent_status:'granted', allow_cloud:p.allow_cloud, allow_display:p.allow_display, sensitivity:p.sensitivity, note:p.note || '在访谈分析中确认模型处理授权'
    })})
  }
}
async function runAnalysis() {
  if (!selectedProjectId.value) { ElMessage.warning('请先选择研究项目'); return }
  if (!analysisQuestion.value.trim()) { ElMessage.warning('请填写研究问题或分析要求'); return }

  if (analysisType.value === 'quantitative' && analysisQuestionnaireMode.value === 'raw' && !analysisSelectedDataset.value) { ElMessage.warning('请选择 XLSX / CSV 问卷数据集'); return }
  if (analysisType.value === 'quantitative' && analysisQuestionnaireMode.value === 'report' && !analysisSelectedReportVersion.value) { ElMessage.warning('请选择一份 Markdown 统计报告'); return }
  if (analysisType.value === 'multi_source' && !analysisSelectedSourceVersions.value.length && !analysisSelectedDatasetIds.value.length && !reportSelectedAnalysisIds.value.length) { ElMessage.warning('请选择资料或已有分析结果'); return }
  const isRaw = analysisType.value === 'quantitative' && analysisQuestionnaireMode.value === 'raw'
  const isReport = analysisType.value === 'quantitative' && analysisQuestionnaireMode.value === 'report'
  const body = {
    analysis_type: analysisType.value,
    source_version_ids: analysisType.value === 'multi_source' ? analysisSelectedSourceVersions.value : (isReport ? [analysisSelectedReportVersion.value] : []),
    dataset_version_id: isRaw ? analysisSelectedDataset.value : null,
    questionnaire_mode: analysisType.value === 'quantitative' ? analysisQuestionnaireMode.value : 'raw',
    research_question: analysisQuestion.value.trim(),
    method: isReport ? '已有统计结果分析：表格与指标提取' : analysisType.value === 'quantitative' ? 'Python 描述性统计与交叉分析' : '文献、访谈与问卷分组归纳',
    parameters: {
      fields: isRaw ? analysisSelectedFields.value : [],
      cross_fields: isRaw ? analysisCrossFields.value : [],
      sheet_name: isRaw ? analysisSheetName.value || null : null,
      analysis_run_ids: analysisType.value === 'multi_source' ? reportSelectedAnalysisIds.value : [],
      dataset_version_ids: analysisType.value === 'multi_source' ? analysisSelectedDatasetIds.value : [],
      questionnaire_mode: analysisType.value === 'quantitative' ? analysisQuestionnaireMode.value : 'raw',
    },
  }
  processing.value = true
  try {
    const projectId = selectedProjectId.value

    if (projectId !== selectedProjectId.value) return
    const result = await request('/projects/' + selectedProjectId.value + '/analysis-runs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    if (result.task_id) {
      ElMessage.info('分析任务已提交，正在执行…')
      const task = await waitForTask(result.task_id)
      if (projectId !== selectedProjectId.value) return
      analysisResult.value = task.result_id ? await request('/analysis-runs/' + task.result_id) : null
    } else {
      analysisResult.value = result
    }
    await loadAnalysisData(selectedProjectId.value)
    ElMessage.success('分析已完成，结果已保存')
    await nextTick()
    document.querySelector('.analysis-result-card')?.scrollIntoView({block:'start'})
  } catch (error) { if (error?.message) ElMessage.error('分析执行失败：' + (error.message || '请稍后重试')) } finally { processing.value = false }
}
async function openAnalysis(run) {
  taskHistory.value=false
  try { analysisType.value=analysisTab(run); analysisResult.value = await request('/analysis-runs/' + run.analysis_run_id); activeView.value = 'analysis'; await nextTick(); document.querySelector('.analysis-result-card')?.scrollIntoView({block:'start'}) } catch (error) { ElMessage.error('分析详情加载失败：' + error.message) }
}
async function deleteAnalysis(run) {
  try {
    await ElMessageBox.confirm('删除该分析任务及其历史结果？', '确认删除', { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' })
    await request('/analysis-runs/' + run.analysis_run_id, { method: 'DELETE' }); await loadAnalysisData(); if (analysisResult.value?.analysis_run_id === run.analysis_run_id) analysisResult.value = null
  } catch (error) { if (error !== 'cancel' && error !== 'close') ElMessage.error('删除分析失败：' + error.message) }
}
async function createReport() {
  if (!selectedProjectId.value) { ElMessage.warning('请先选择研究项目'); return }
  if (!reportTitle.value.trim()) { ElMessage.warning('请填写成果名称'); return }
  if (!reportSelectedAnalysisIds.value.length) { ElMessage.warning('请选择至少一个已完成的分析任务'); return }
  processing.value = true
  try {
    const result = await request('/projects/' + selectedProjectId.value + '/reports', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ artifact_type: reportType.value, title: reportTitle.value.trim(), analysis_run_ids: reportSelectedAnalysisIds.value, generation_request: reportGenerationRequest.value.trim() }) })
    let reportVersion = result
    if (result.task_id) {
      ElMessage.info('成果生成任务已提交，正在执行…')
      const task = await waitForTask(result.task_id)
      await loadAnalysisData(selectedProjectId.value)
      const report = reports.value.find((item) => item.latest_version_id === task.result_id)
      if (report) reportDetail.value = await request('/reports/' + report.artifact_id)
    } else {
      reportDetail.value = { versions: [reportVersion] }
    }
    reportTitle.value = ''; reportGenerationRequest.value = ''
    await loadAnalysisData()
    ElMessage.success('成果草稿已生成')
  } catch (error) { ElMessage.error('成果生成失败：' + error.message) } finally { processing.value = false }
}
async function openReport(report) {
  try { reportDetail.value = await request('/reports/' + report.artifact_id); activeView.value = 'artifacts' } catch (error) { ElMessage.error('成果加载失败：' + error.message) }
}
async function saveReport() {
  if (!reportDetail.value?.artifact?.artifact_id || !reportDetail.value?.versions?.[0]) return
  const version = reportDetail.value.versions[0]
  try {
    await request('/reports/' + reportDetail.value.artifact.artifact_id, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: reportDetail.value.artifact.title, content_markdown: version.content_markdown, review_status: version.review_status }) }); await loadAnalysisData(); ElMessage.success('成果已保存')
  } catch (error) { ElMessage.error('成果保存失败：' + error.message) }
}
function downloadReport(format) {
  const versionId = reportDetail.value?.versions?.[0]?.artifact_version_id
  if (versionId) window.open(api + '/artifact-versions/' + versionId + '/download?format=' + format, '_blank', 'noopener')
}
function formatBytes(value) {
  if (value === null || value === undefined) return '大小未知'
  if (value < 1024) return value + ' B'
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KB'
  return (value / 1024 / 1024).toFixed(1) + ' MB'
}
function formatDateTime(value) {
  if (!value) return '时间未知'
  const date = new Date(/^\d{4}-\d\d-\d\dT[\d:.]+$/.test(value) ? value+'Z' : value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}
function openSourcesPanel(showNotice = false) {
  showSourcesPanel.value = true
  if (showNotice) ElMessage.success('资料面板已打开')
}
function closeSourcesPanel() {
  showSourcesPanel.value = false
}
async function onSourceUploaded(source) {
  if (source?.source_id && !selectedSourceIds.value.includes(source.source_id)) selectedSourceIds.value = [...selectedSourceIds.value, source.source_id]
  if (!selectedProjectId.value) return
  await Promise.all([loadSources(selectedProjectId.value), loadProjects()])
}
function handleSourceAuthExpired() {
  ElMessage.warning('登录状态已失效，请重新登录后再上传资料。')
  clearPrivateWorkspace()
  authUser.value = null
  authMessage.value = '登录状态已失效，请重新登录。'
}
function openSourcePicker() {
  if (!selectedProjectId.value) { ElMessage.warning('请先选择或创建项目'); return }
  sourcePickerSelection.value = [...selectedSourceIds.value]
  sourcePickerVisible.value = true
}
function confirmSourcePicker() {
  selectedSourceIds.value = [...new Set(sourcePickerSelection.value)]
  sourcePickerVisible.value = false
}
async function openSourceDetail(source, tab = 'overview', query = '') {
  const versions = versionsBySource.value[source.source_id] || []
  const versionId = source.versionId || source.latest_version_id || versions[0]?.source_version_id
  const version = versions.find((item) => item.source_version_id === versionId) || null
  sourceDetail.value = { source, versionId: version?.source_version_id || versionId, version }
  sourceDetailTab.value = tab
  sourceDetailVisible.value = true
  sourceDetailPage.value = 1
  sourceDetailQuery.value = query
  sourceRawText.value = ''
  sourceRawMeta.value = null
  focusedEvidence.value = tab === 'evidence' ? focusedEvidence.value : null
  if (tab === 'raw') await loadSourceRawText()
  else await refreshSourceDetail()
}
async function switchSourceDetailTab(tab) {
  if (sourceDetailTab.value === tab && tab !== 'raw') return
  sourceDetailTab.value = tab
  if (tab === 'raw') { await loadSourceRawText(); return }
  if (tab === 'evidence') { sourceDetailPage.value = 1; await refreshSourceDetail() }
}
async function loadSourceRawText() {
  const versionId = sourceDetail.value?.versionId
  if (!versionId) {
    sourceRawText.value = ''
    sourceRawMeta.value = { raw_text_available: false, raw_text_notice: '当前资料没有可读取的版本，无法展示原文。', raw_text_source: 'unavailable' }
    return
  }
  sourceRawLoading.value = true
  try {
    const response = await request('/source-versions/' + versionId + '/content')
    sourceRawText.value = response.raw_text || ''
    sourceRawMeta.value = response
  } catch (error) {
    sourceRawText.value = ''
    sourceRawMeta.value = { raw_text_available: false, raw_text_source: 'unavailable', raw_text_notice: '原文读取失败：' + error.message + '。可尝试下载原文件核验。' }
    ElMessage.error('原文加载失败：' + error.message)
  } finally { sourceRawLoading.value = false }
}
function segmentLocation(segment) {
  const locator = segment?.locator || {}
  const page = locator.page ? '第 ' + locator.page + ' 页' : ''
  const paragraph = locator.paragraph ? '第 ' + locator.paragraph + ' 段' : ''
  const row = locator.row ? '第 ' + locator.row + ' 行' : ''
  const line = locator.line ? '第 ' + locator.line + ' 行' : ''
  const section = locator.section ? String(locator.section) : ''
  const parts = [page, paragraph, row, line, section].filter(Boolean)
  if (parts.length) return parts.join(' · ')
  const keys = Object.keys(locator).filter((key) => locator[key] !== null && locator[key] !== '')
  if (!keys.length) return '原文位置待定'
  return keys.map((key) => key + '：' + locator[key]).join(' · ')
}
async function refreshSourceDetail() {
  const detail = sourceDetail.value
  if (!detail?.versionId) return
  sourceDetailLoading.value = true
  try {
    const [segments, tasks] = await Promise.all([
      request('/source-versions/' + detail.versionId + '/segments?page=' + sourceDetailPage.value + '&page_size=' + sourceDetailPageSize + '&query=' + encodeURIComponent(sourceDetailQuery.value)),
      request('/source-versions/' + detail.versionId + '/tasks'),
    ])
    sourceDetailSegments.value = segments.segments || []
    sourceDetailTotal.value = segments.total || 0
    sourceDetailTasks.value = tasks.tasks || []
  } catch (error) {
    sourceDetailSegments.value = []
    sourceDetailTasks.value = []
    sourceDetailTotal.value = 0
    ElMessage.error('资料详情加载失败：' + error.message)
  } finally { sourceDetailLoading.value = false }
}
async function changeDetailPage(page) {
  if (page < 1 || page > detailPageCount.value) return
  sourceDetailPage.value = page
  await refreshSourceDetail()
}
async function searchDetailSegments() {
  sourceDetailPage.value = 1
  await refreshSourceDetail()
}
function downloadSourceFile() {
  if (sourceDetail.value?.versionId) window.open(api + '/files/' + sourceDetail.value.versionId + '/download', '_blank', 'noopener')
}
async function retrySource(source) {
  if (!source.versionId) return
  processing.value = true
  try {
    const task = await request('/source-versions/' + source.versionId + '/process', { method: 'POST' })
    await waitForTask(task.task_id, 120000)
    await loadSources(selectedProjectId.value)
    const refreshed = sourceRows.value.find((item) => item.source_id === source.source_id)
    if (refreshed) await openSourceDetail(refreshed, 'records')
    ElMessage.success('资料已重新处理')
  } catch (error) { ElMessage.error('重新处理失败：' + error.message) } finally { processing.value = false }
}
async function confirmDeleteSource(source) {
  if (!source?.source_id || deletingSourceId.value) return
  try {
    await ElMessageBox.confirm(
      `删除后，该资料将从当前项目中移除，相关解析文本及证据片段不再参与后续 AI 分析，原始资料暂时保留在受控存储中。\n\n资料名称：${source.fileName || source.title || '未命名资料'}`,
      '确认删除资料',
      { confirmButtonText: '确认删除', cancelButtonText: '取消', type: 'warning', distinguishCancelAndClose: true },
    )
  } catch { return }
  deletingSourceId.value = source.source_id
  try {
    await request('/projects/' + selectedProjectId.value + '/sources/' + source.source_id, { method: 'DELETE' })
    selectedSourceIds.value = selectedSourceIds.value.filter((id) => id !== source.source_id)
    if (sourceDetail.value?.source?.source_id === source.source_id) {
      sourceDetailVisible.value = false
      sourceDetail.value = null
      sourceDetailSegments.value = []
      sourceDetailTasks.value = []
    }
    if (focusedEvidence.value?.source_id === source.source_id) focusedEvidence.value = null
    await Promise.all([loadProjects(), loadSources(selectedProjectId.value)])
    ElMessage.success('资料已删除')
  } catch (error) {
    ElMessage.error('删除资料失败：' + error.message)
  } finally {
    deletingSourceId.value = ''
  }
}
async function handleCitationClick(event, message) {
  const target = event.target.closest?.('[data-citation-index]')
  if (!target) return
  const index = Number(target.dataset.citationIndex)
  const evidence = message.result?.evidence?.find((item) => item.citation_index === index)
  if (!evidence) { ElMessage.warning('该引用未能定位到真实证据'); return }
  const sourceExists = !evidence.source_id || sourceRows.value.some((item) => item.source_id === evidence.source_id)
  focusedEvidence.value = sourceExists ? evidence : { ...evidence, source_deleted: true, source_title: '来源资料已删除', quote: '' }
  showSourcesPanel.value = true
  if (!sourceExists) ElMessage.info('来源资料已删除，原文不再提供访问')
}
async function viewEvidenceFromPanel(evidence) {
  focusedEvidence.value = evidence
  showSourcesPanel.value = true
}
async function openFocusedEvidenceDetail() {
  if (!focusedEvidence.value) return
  if (focusedEvidence.value.source_deleted) { ElMessage.info('来源资料已删除，原文不再提供访问。'); return }
  if (!focusedEvidence.value.source_id) { ElMessage.info('这是系统知识条目引用，可在知识库页面查看来源；不对应项目上传文件。'); return }
  const source = sourceRows.value.find((item) => item.source_id === focusedEvidence.value.source_id)
  if (source) await openSourceDetail(source, 'evidence')
  else ElMessage.info('当前资料列表中找不到该证据的资料版本')
}
function openCreateProject() { projectForm.value = { name: '', topic: '', description: '' }; createDialogVisible.value = true }
async function createProject() {
  if (!projectForm.value.name.trim()) { ElMessage.warning('请填写项目名称'); return }
  try {
    const project = await request('/projects', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: projectForm.value.name.trim(), topic: projectForm.value.topic.trim(), description: projectForm.value.description.trim() }),
    })
    projects.value = [project, ...projects.value]
    selectedProjectId.value = project.project_id
    createDialogVisible.value = false
    activeView.value = 'workspace'
    resetConversation()
    await loadSources(project.project_id)
    ElMessage.success('项目已创建')
  } catch (error) { ElMessage.error('项目创建失败：' + error.message) }
}
function projectStatusLabel(status) {
  return status === 'archived' ? '已归档' : status === 'deleted' ? '已删除' : '进行中'
}
function formatDate(value) {
  if (!value) return '未知'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value).slice(0, 10)
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}
async function switchProject(project) {
  if (project.status === 'archived') { ElMessage.warning('该项目已归档，请先取消归档后再切换'); return }
  selectedProjectId.value = project.project_id
  activeView.value = 'workspace'
  resetConversation()
  await Promise.all([loadSources(project.project_id), loadAnalysisData(project.project_id)])
  ElMessage.success(`已切换到「${project.name}」`)
}
async function openProjectDetail(project) {
  projectDetailVisible.value = true
  projectDetailLoading.value = true
  projectDetail.value = project
  try {
    const detail = await request('/projects/' + project.project_id)
    const latest = projects.value.find((item) => item.project_id === project.project_id)
    projectDetail.value = { ...project, ...detail, source_count: latest?.source_count ?? detail.source_count }
  } catch (error) {
    ElMessage.error('项目详情加载失败：' + error.message)
  } finally { projectDetailLoading.value = false }
}
function openProjectEdit(project) {
  projectEditId.value = project.project_id
  projectEditForm.value = { name: project.name || '', topic: project.topic || '', description: project.description || '' }
  projectEditVisible.value = true
}
async function saveProjectEdit() {
  if (!projectEditForm.value.name.trim()) { ElMessage.warning('项目名称不能为空'); return }
  projectSaving.value = true
  try {
    const updated = await request('/projects/' + projectEditId.value, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: projectEditForm.value.name.trim(), topic: projectEditForm.value.topic.trim(), description: projectEditForm.value.description.trim() }),
    })
    projects.value = projects.value.map((item) => (item.project_id === updated.project_id ? { ...item, ...updated } : item))
    if (projectDetail.value?.project_id === updated.project_id) projectDetail.value = { ...projectDetail.value, ...updated }
    projectEditVisible.value = false
    ElMessage.success('项目信息已更新')
  } catch (error) { ElMessage.error('项目更新失败：' + error.message) } finally { projectSaving.value = false }
}
async function toggleProjectArchive(project) {
  const archiving = project.status !== 'archived'
  try {
    const updated = await request('/projects/' + project.project_id + (archiving ? '/archive' : '/unarchive'), { method: 'POST' })
    projects.value = projects.value.map((item) => (item.project_id === updated.project_id ? { ...item, ...updated } : item))
    if (projectDetail.value?.project_id === updated.project_id) projectDetail.value = { ...projectDetail.value, ...updated }
    if (archiving && selectedProjectId.value === project.project_id) {
      const next = projects.value.find((item) => item.project_id !== project.project_id && item.status !== 'archived')
      selectedProjectId.value = next?.project_id || ''
      resetConversation()
      if (next) {
        await Promise.all([loadSources(next.project_id), loadAnalysisData(next.project_id)])
        ElMessage.success(`项目已归档，已切换到「${next.name}」`)
      } else {
        sources.value = []
        versionsBySource.value = {}
        analysisRuns.value = []
        datasets.value = []
        reports.value = []
        ElMessage.info('项目已归档；当前没有进行中的项目')
      }
    } else {
      ElMessage.success(archiving ? '项目已归档' : '项目已恢复')
    }
  } catch (error) { ElMessage.error((archiving ? '归档' : '恢复') + '失败：' + error.message) }
}
async function confirmDeleteProject(project) {
  const count = Number(project.source_count || 0)
  try {
    await ElMessageBox.confirm(
      `即将删除项目「${project.name}」。删除仅影响你本人的项目入口。该项目下 ${count} 份资料将不再出现在工作区。案例库、公开知识库等共享资料不会被删除。`,
      '删除项目',
      { type: 'warning', confirmButtonText: '继续删除', cancelButtonText: '取消', distinguishCancelAndClose: true },
    )
    await ElMessageBox.confirm(
      '再次确认：删除后项目将从“我的项目”中移除。此操作不会删除其他用户或共享资料，但项目入口无法在界面恢复。',
      '二次确认',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消', distinguishCancelAndClose: true },
    )
  } catch { return }
  deletingProjectId.value = project.project_id
  try {
    await request('/projects/' + project.project_id, { method: 'DELETE' })
    projects.value = projects.value.filter((item) => item.project_id !== project.project_id)
    if (projectDetail.value?.project_id === project.project_id) projectDetailVisible.value = false
    if (selectedProjectId.value === project.project_id) {
      const next = projects.value.find((item) => item.status !== 'archived')
      selectedProjectId.value = next?.project_id || ''
      resetConversation()
      if (selectedProjectId.value) await Promise.all([loadSources(selectedProjectId.value), loadAnalysisData(selectedProjectId.value)])
      else { sources.value = []; versionsBySource.value = {}; analysisRuns.value = []; datasets.value = []; reports.value = [] }
    }
    ElMessage.success('项目已删除')
  } catch (error) { ElMessage.error('项目删除失败：' + error.message) } finally { deletingProjectId.value = '' }
}
function resetConversation() {
  const attachmentIds = new Set(chatAttachments.value.map((item) => item.sourceId).filter(Boolean))
  sessionId.value = ''; messages.value = []; question.value = ''; requestedAction.value = ''
  if (attachmentIds.size) selectedSourceIds.value = selectedSourceIds.value.filter((id) => !attachmentIds.has(id))
  chatAttachments.value = []
}
async function ensureSession() {
  if (sessionId.value) return
  const session = await request('/chat/sessions', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: selectedProjectId.value || null, case_id: selectedCaseId.value || null, title: currentProject.value?.name || selectedCase.value?.title || '新会话' }),
  })
  sessionId.value = session.session_id
}
async function ask() {
  const userText = question.value.trim()
  if (!userText || processing.value) return
  processing.value = true
  try {
    await ensureChatAttachmentsReady()
    await ensureSession()
    messages.value.push({ role: 'user', content: userText })
    question.value = ''
    await nextTick(); scrollMessagesToEnd()
    const result = await request('/chat/sessions/' + sessionId.value + '/messages', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: userText, project_id: selectedProjectId.value || null, case_id: selectedCaseId.value || null, selected_source_ids: [...new Set(selectedSourceIds.value)], requested_action: requestedAction.value || null }),
    })
    messages.value.push({ role: 'assistant', content: result.content, result: result.result })
    requestedAction.value = ''
    await nextTick(); scrollMessagesToEnd()
  } catch (error) { ElMessage.error('发送失败：' + error.message) } finally { processing.value = false }
}

function scrollMessagesToEnd() {
  const node = document.querySelector('.conversation-scroll')
  if (node) node.scrollTop = node.scrollHeight
}
function fillPrompt(prompt) {
  question.value = prompt
  activeView.value = 'workspace'
  nextTick(() => composerRef.value?.focus())
}
function selectCase(item) {
  selectedCaseId.value = item.case_id
  caseResourcesVisible.value = false
  caseResources.value = []
  caseResourcesPage.value = 1
  caseResourcesTotal.value = 0
  resetConversation()
  activeView.value = 'workspace'
}
function switchLibraryTab(tab) {
  libraryTab.value = tab
  activeView.value = 'library'
  showSourcesPanel.value = false
  if (tab === 'cases' && !cases.value.length) loadCases()
  if (tab === 'knowledge' && !knowledgeResults.value.length && !knowledgeResources.value.length) loadKnowledge()
}
function chooseCapability(card) {
  if (card.id === 'library') { switchLibraryTab(libraryTab.value || 'ich'); return }
  activeView.value = card.id
  if (card.id === 'design') { showSourcesPanel.value = false; loadResearchDesign() }
  if (card.id === 'sources') openSourcesPanel()
  if (card.id === 'analysis' || card.id === 'artifacts') loadAnalysisData()
}
function selectView(item) {
  if (!item.enabled) { ElMessage.info(item.label + '暂未开放'); return }
  activeView.value = item.id
  if (item.id === 'design') { showSourcesPanel.value = false; loadResearchDesign() }
  if (item.id === 'sources') openSourcesPanel()
  if (item.id === 'library') {
    showSourcesPanel.value = false
    if (libraryTab.value === 'knowledge' && !knowledgeResults.value.length) loadKnowledge()
    if (libraryTab.value === 'cases' && !cases.value.length) loadCases()
  }
  if (item.id === 'analysis' || item.id === 'artifacts') loadAnalysisData()
  if (item.id === 'admin') loadAdmin()
}
function toggleSourceSelection(sourceId) {
  selectedSourceIds.value = selectedSourceIds.value.includes(sourceId) ? selectedSourceIds.value.filter((id) => id !== sourceId) : [...selectedSourceIds.value, sourceId]
}
function openChatFileDialog() {
  if (!selectedProjectId.value) { ElMessage.warning('请先选择或创建项目'); return }
  chatFileInputRef.value?.click()
}
function inferChatSourceType(file) {
  const name = String(file?.name || '').toLowerCase()
  if (/\.(csv|xlsx|xls)$/.test(name)) return 'questionnaire'
  if (/访谈|interview|transcript/.test(name)) return 'interview'
  return 'other'
}
function handleChatFiles(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  addChatFiles(files)
}
function addChatFiles(files) {
  if (!files.length) return
  if (!selectedProjectId.value) { ElMessage.warning('请先选择或创建项目'); return }
  files.forEach((file) => {
    const attachment = { id: `chat_${Date.now()}_${chatUploadSequence.value++}`, file, name: file.name, size: file.size, status: 'queued', progress: 0, message: '等待上传', sourceId: '', promise: null }
    chatAttachments.value.push(attachment)
    attachment.promise = uploadChatAttachment(attachment).catch(() => null)
  })
}
function handleChatDrop(event) {
  chatDragActive.value = false
  addChatFiles(Array.from(event.dataTransfer?.files || []))
}
function uploadFormWithProgress(path, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', api + path)
    xhr.withCredentials = true
    const csrf = document.cookie.split('; ').find((item) => item.startsWith('wenye_csrf='))?.split('=')[1]
    if (csrf) xhr.setRequestHeader('X-CSRF-Token', decodeURIComponent(csrf))
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total) onProgress(Math.min(70, Math.max(2, Math.round((event.loaded / event.total) * 70))))
    }
    xhr.onerror = () => reject(new Error('网络中断，上传未完成'))
    xhr.onload = () => {
      let body = {}
      try { body = JSON.parse(xhr.responseText || '{}') } catch { body = {} }
      if (xhr.status >= 200 && xhr.status < 300) { resolve(body); return }
      const detail = body.detail
      const message = typeof detail === 'string' ? detail : detail?.message || `上传失败（HTTP ${xhr.status}）`
      reject(new Error(message))
    }
    xhr.send(form)
  })
}
async function uploadChatAttachment(attachment) {
  attachment.status = 'uploading'; attachment.progress = 2; attachment.message = '上传中'
  try {
    const form = new FormData()
    form.append('file', attachment.file)
    form.append('source_type', inferChatSourceType(attachment.file))
    form.append('title', attachment.name.replace(/\.[^/.]+$/, ''))
    const source = await uploadFormWithProgress('/projects/' + selectedProjectId.value + '/sources', form, (percent) => {
      attachment.progress = percent
      attachment.message = `上传中 · ${percent}%`
    })
    attachment.status = 'processing'; attachment.progress = 74; attachment.message = '解析中'
    const task = source.latest_version_id ? await request('/source-versions/' + source.latest_version_id + '/process', { method: 'POST' }) : null
    if (task?.task_id) {
      await waitForTask(task.task_id, 120000, (progress) => {
        attachment.progress = Math.min(98, 74 + Math.round(Number(progress || 0) * 0.24))
        attachment.message = `解析中${progress ? ' · ' + progress + '%' : ''}`
      })
    }
    attachment.sourceId = source.source_id
    if (attachment.removed) return
    attachment.status = 'ready'; attachment.progress = 100; attachment.message = '已就绪'
    if (!selectedSourceIds.value.includes(source.source_id)) selectedSourceIds.value = [...selectedSourceIds.value, source.source_id]
    await Promise.all([loadSources(selectedProjectId.value), loadProjects()])
  } catch (error) {
    attachment.status = 'failed'; attachment.progress = 0; attachment.message = error.message || '失败'
    throw error
  }
}
async function ensureChatAttachmentsReady() {
  const pending = chatAttachments.value.filter((item) => ['queued', 'uploading', 'processing'].includes(item.status) && item.promise)
  if (pending.length) await Promise.all(pending.map((item) => item.promise))
  const failed = chatAttachments.value.filter((item) => item.status === 'failed')
  if (failed.length) throw new Error(`有 ${failed.length} 个附件处理失败，请移除后重试`)
}
function removeChatAttachment(attachment) {
  attachment.removed = true
  if (attachment.sourceId) selectedSourceIds.value = selectedSourceIds.value.filter((id) => id !== attachment.sourceId)
  chatAttachments.value = chatAttachments.value.filter((item) => item.id !== attachment.id)
}
function retryChatAttachment(attachment) {
  if (attachment.status !== 'failed') return
  attachment.removed = false
  attachment.promise = uploadChatAttachment(attachment).catch(() => null)
}
async function waitForTask(taskId, timeoutMs = 900000, onProgress = null) {
  const intervalMs = 1000
  const maxChecks = Math.max(1, Math.ceil(timeoutMs / intervalMs))
  for (let index = 0; index < maxChecks; index += 1) {
    const task = await request('/tasks/' + taskId)
    if (onProgress) onProgress(task.progress)
    if (['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(task.status)) {
      if (task.status !== 'SUCCEEDED') throw new Error(task.error_message || '资料处理失败')
      return task
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs))
  }
  throw new Error('任务处理超时，请稍后查看资料状态')
}
function applyDesignPayload(data) {
  design.value = data
  designMessages.value = data.messages || []
  nextTick(() => scrollDesignToEnd())
}
function scrollDesignToEnd() {
  const node = designChatScroll.value
  if (node) node.scrollTop = node.scrollHeight
}
async function loadResearchDesign(projectId = selectedProjectId.value) {
  if (!projectId) { design.value = null; designMessages.value = []; return }
  designLoading.value = true
  try {
    applyDesignPayload(await request('/projects/' + projectId + '/research-design'))
  } catch (error) {
    ElMessage.error('研究设计加载失败：' + error.message)
  } finally {
    designLoading.value = false
  }
}
async function sendDesignMessage(message, options = {}) {
  const text = String(message || '').trim()
  if (!text || designSending.value) return
  if (!selectedProjectId.value) { ElMessage.warning('请先选择或创建项目'); return }
  designSending.value = true
  const optimistic = { message_id: 'local_' + Date.now(), role: 'user', content: text, quick_replies: [], changed_sections: [] }
  designMessages.value.push(optimistic)
  designInput.value = ''
  designEditing.value = false
  nextTick(() => scrollDesignToEnd())
  try {
    const data = await request('/projects/' + selectedProjectId.value + '/research-design/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, action: options.action || 'auto', section: options.section || null }),
    })
    applyDesignPayload(data)
    loadProjects()
  } catch (error) {
    designMessages.value = designMessages.value.filter((item) => item.message_id !== optimistic.message_id)
    designInput.value = text
    ElMessage.error('研究设计对话失败：' + error.message)
  } finally {
    designSending.value = false
  }
}
function sendDesignInput() {
  sendDesignMessage(designInput.value)
}
function handleDesignKeydown(event) {
  if (event.isComposing) return
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); sendDesignInput() }
}
function applyDesignQuickReply(reply) {
  designInput.value = designInput.value ? designInput.value.replace(/[；;]\s*$/, '') + '；' + reply.text : reply.text
  nextTick(() => document.querySelector('.design-composer textarea')?.focus())
}
async function regenerateDesignSection(section) {
  if (!section?.key || designSending.value) return
  designSectionBusy.value = section.key
  try {
    await sendDesignMessage('请只重新生成「' + section.title + '」这一节，其余章节保持不变。', { action: 'refine_section', section: section.key })
  } finally {
    designSectionBusy.value = ''
  }
}
async function regenerateDesignPlan() {
  try {
    await ElMessageBox.confirm('将整体重写当前方案，人工修改的内容会被覆盖。是否继续？', '整体重新生成', { confirmButtonText: '重新生成', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  await sendDesignMessage('请整体重新生成研究方案，保留已确认的研究要素和调查对象。', { action: 'regenerate' })
}
function startDesignEdit() {
  if (!designPlan.value) return
  designDraft.value = designPlan.value
  designEditing.value = true
}
function cancelDesignEdit() {
  designEditing.value = false
  designDraft.value = ''
}
async function saveDesignEdit() {
  if (!designDraft.value.trim()) { ElMessage.warning('方案内容不能为空'); return }
  designSaving.value = true
  try {
    const data = await request('/projects/' + selectedProjectId.value + '/research-design', {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ plan_markdown: designDraft.value }),
    })
    applyDesignPayload(data)
    designEditing.value = false
    ElMessage.success('方案修改已保存')
  } catch (error) {
    ElMessage.error('保存方案失败：' + error.message)
  } finally {
    designSaving.value = false
  }
}
async function copyDesignPlan() {
  const text = designPlan.value
  if (!text) return
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const area = document.createElement('textarea')
      area.value = text
      area.style.position = 'fixed'
      area.style.opacity = '0'
      document.body.appendChild(area)
      area.select()
      document.execCommand('copy')
      area.remove()
    }
    ElMessage.success('方案已复制到剪贴板')
  } catch {
    ElMessage.error('复制失败，请进入编辑状态手动选择文本')
  }
}
async function saveDesignArtifact() {
  if (!designPlan.value) { ElMessage.warning('请先生成研究方案'); return }
  if (!selectedProjectId.value) return
  designArtifactSaving.value = true
  try {
    const data = await request('/projects/' + selectedProjectId.value + '/research-design/artifact', { method: 'POST' })
    if (data.design) applyDesignPayload(data.design)
    ElMessage.success('已保存到成果中心：' + data.title + '（v' + data.version_number + '）')
  } catch (error) {
    ElMessage.error('保存成果失败：' + error.message)
  } finally {
    designArtifactSaving.value = false
  }
}
function scrollToDesignSection(section) {
  const root = designPlanBody.value
  if (!root) return
  const headings = Array.from(root.querySelectorAll('h2, h3'))
  const target = headings.find((node) => node.textContent.includes(section.title))
  if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' })
  else ElMessage.info('该章节暂未出现在方案正文中')
}
async function goToArtifactCenter() {
  activeView.value = 'artifacts'
  await loadAnalysisData()
}
function statusLabel(status) {
  const labels = { UPLOADED: '待处理', PROCESSING: '处理中', READY: '已就绪', FAILED: '处理失败', QUEUED: '排队中', RUNNING: '执行中', SUCCEEDED: '已完成', CANCELLED: '已取消', NOT_REQUIRED: '无需审核', PENDING: '待审核', APPROVED: '已审核', REJECTED: '已驳回', NOT_INDEXED: '待建立索引', INDEXING: '索引中', INDEXED: '已建立索引', STALE: '需更新', starting: '启动任务', validating_inputs: '校验输入', running_analysis: '执行分析', preparing_report: '准备成果', generating_report: '生成成果', processing_source: '解析资料', retrying: '重试中', completed: '已完成', cancelled: '已取消', timeout: '执行超时' }
  return labels[status] || status || '未知状态'
}
function analysisTypeLabel(value) {
  return { qualitative: '访谈质性分析', quantitative: '问卷定量分析', multi_source: '多源综合分析', research_guidance: '研究设计建议' }[value] || value || '研究分析'
}
function analysisModeLabel(output) {
  const mode = output?.analysis_mode
  if (mode === 'statistics_report') return '已有统计结果分析'
  if (mode === 'raw_dataset') return '原始问卷数据分析'
  if (mode === 'interview_coding') return output.method || '访谈质性分析'
  if (mode === 'multi_source') return '多源综合分析'
  return '研究分析'
}
function artifactTypeLabel(value) {
  return { fieldwork_report: '田野调查研究报告', interview_report: '访谈分析报告', questionnaire_report: '问卷统计分析报告', analysis_report: '研究分析报告', research_design: '研究设计方案' }[value] || value || '研究成果'
}
function chartMax(chart) {
  return Math.max(...(chart?.values || [0]), 0)
}
function chartValueText(chart, value) {
  const unit = chart?.unit || ''
  if (typeof value !== 'number') return `${value}${unit}`
  if (unit === '分') return `${value.toFixed(2)} 分`
  if (unit === '%') return `${Number(value.toFixed(2))}%`
  return `${value}${unit}`
}
function statusTone(status) {
  if (['READY', 'APPROVED', 'INDEXED', 'SUCCEEDED'].includes(status)) return 'success'
  if (['PROCESSING', 'PENDING', 'INDEXING', 'UPLOADED', 'QUEUED', 'RUNNING'].includes(status)) return 'pending'
  if (['FAILED', 'REJECTED'].includes(status)) return 'danger'
  return 'neutral'
}
function formatMarkdown(value = '') {
  return renderMarkdown(value)
}
watch(selectedProjectId, async (projectId, previousId) => {
  if (projectId === previousId) return
  analysisResult.value = null
  reportSelectedAnalysisIds.value = []
  targetArtifact.value = ''
  resetConversation(); selectedSourceIds.value = []; analysisResult.value=null; analysisMethod.value='auto'; analysisSelectedSourceVersions.value = []; analysisSelectedDataset.value = ''; analysisSelectedReportVersion.value = ''; analysisSelectedDatasetIds.value = []; analysisSheetName.value = ''; analysisSelectedFields.value = []; analysisCrossFields.value = []; datasetPreviewData.value = null; questionnaireUpload.value = { file: null, dictionary: null, status: 'idle', progress: 0, message: '' }; analysisMaterialState.value = { file: null, status: 'idle', progress: 0, message: '' }; design.value = null; designMessages.value = []; designEditing.value = false; designDraft.value = ''; await loadSources(projectId); await loadAnalysisData(projectId); if (activeView.value === 'design') await loadResearchDesign(projectId)
})
/** 版本徽标：在界面上直接确认云端运行的是哪一版，避免部署核对靠猜。 */
async function loadSystemBuild() {
  try {
    const response = await fetch(`${api}/health`, { cache: 'no-store' })
    if (!response.ok) return
    const data = await response.json()
    if (data.package_version) systemBuild.value = `${data.package_version} · ${(data.build_id || '').slice(0, 6)}`
  } catch {
    // 版本信息只用于部署核对，取不到不影响业务功能。
  }
}

onMounted(async () => {
  loadSystemBuild()
  const pendingEmail = localStorage.getItem(pendingVerificationEmailKey)
  if (pendingEmail) authForm.value.email = pendingEmail
  await loadAuth()
  if (authUser.value) await bootstrapWorkspace()
})
onUnmounted(() => stopVerificationCooldown())
</script>

<template>
  <div v-if="!authReady" class="auth-loading">正在检查登录状态…</div>
  <section v-else-if="!authUser" class="auth-shell">
    <div class="auth-card">
      <BrandLogo class="auth-brand" />
      <h1 class="auth-title">欢迎使用问野</h1>
      <p class="auth-intro">从田野调查出发，让研究发现有据可循。</p>

      <div class="auth-tabs" role="tablist">
        <button type="button" class="auth-tab" :class="{ active: authTab === 'normal' }" @click="switchAuthTab('normal')">普通用户登录</button>
        <button type="button" class="auth-tab" :class="{ active: authTab === 'judge' }" @click="switchAuthTab('judge')">评委体验登录</button>
      </div>

      <!-- 评委体验登录 -->
      <div v-if="authTab === 'judge'" class="auth-judge">
        <label class="auth-field-label">评委登录名</label>
        <el-input v-model="judgeCredentials.loginName" type="text" placeholder="请输入评委登录名" autocomplete="username" />
        <label class="auth-field-label">密码</label>
        <el-input v-model="judgeCredentials.password" type="password" show-password placeholder="请输入登录密码" autocomplete="current-password" />

        <div v-if="authConfig.judge_login_enabled" class="judge-note">
          <div class="judge-note-head"><span class="judge-note-icon">ⓘ</span><strong>评审体验说明</strong></div>
          <p>请使用管理员单独提供的登录名和密码。无需注册或验证邮箱。</p>
        </div>
        <p v-else class="auth-message">评委体验入口已关闭，请使用普通用户登录。</p>

        <button class="primary-button full-width" type="button" :disabled="authLoading || !authConfig.judge_login_enabled" @click="submitAuth">{{ authLoading ? '登录中…' : '进入评审体验' }}</button>
      </div>

      <!-- 普通用户登录 -->
      <div v-else class="auth-normal">
        <template v-if="authMode === 'login'">
          <label class="auth-field-label">邮箱地址</label>
          <el-input v-model="authForm.email" type="text" placeholder="请输入邮箱地址" autocomplete="username" />
          <label class="auth-field-label">密码</label>
          <el-input v-model="authForm.password" type="password" show-password placeholder="请输入登录密码" autocomplete="current-password" />
        </template>
        <template v-else-if="authMode === 'register'">
          <label class="auth-field-label">邮箱地址</label>
          <el-input v-model="authForm.email" type="text" placeholder="请输入邮箱地址" autocomplete="username" />
          <label class="auth-field-label">密码</label>
          <el-input v-model="authForm.password" type="password" show-password placeholder="密码（至少 8 位，含字母和数字）" autocomplete="new-password" />
          <label class="auth-field-label">显示名称</label>
          <el-input v-model="authForm.displayName" placeholder="显示名称" />
          <label class="auth-consent"><input v-model="authForm.acceptTerms" type="checkbox" /> 我已阅读并同意<a href="/api/v1/auth/legal/terms" target="_blank" rel="noopener">用户协议</a>和<a href="/api/v1/auth/legal/privacy" target="_blank" rel="noopener">隐私政策</a>（{{ authConfig.privacy_policy_version }}）</label>
        </template>
        <template v-else-if="authMode === 'verify'">
          <div class="verification-intro">验证邮件已发送至您的注册邮箱，请查收邮件并输入完整的验证凭证。凭证有效期 30 分钟，支持直接粘贴长字符串。</div>
          <div v-if="authForm.email" class="verification-email"><span>注册邮箱</span><strong>{{ authForm.email }}</strong></div>
          <label class="auth-field-label">验证凭证</label>
          <el-input v-model="authForm.verificationToken" type="textarea" :rows="3" maxlength="200" resize="none" placeholder="粘贴完整邮箱验证凭证" autocomplete="one-time-code" />
          <div class="verification-actions"><button class="secondary-button full-width" type="button" :disabled="authLoading || verificationCooldown > 0" @click="resendVerification">{{ verificationCooldown > 0 ? `重新发送（${verificationCooldown}s）` : '重新发送验证邮件' }}</button><span>如果邮件未收到，请检查垃圾邮件或稍后重试。</span></div>
        </template>
        <template v-else-if="authMode === 'reset'">
          <label class="auth-field-label">邮箱地址</label>
          <el-input v-model="authForm.email" type="text" placeholder="请输入注册邮箱" autocomplete="username" />
        </template>
        <template v-else-if="authMode === 'reset-confirm'">
          <label class="auth-field-label">重置凭证</label>
          <el-input v-model="authForm.resetToken" placeholder="密码重置凭证" autocomplete="one-time-code" />
          <label class="auth-field-label">新密码</label>
          <el-input v-model="authForm.newPassword" type="password" show-password placeholder="新密码（至少 8 位，含字母和数字）" autocomplete="new-password" />
        </template>

        <button class="primary-button full-width" type="button" :disabled="authLoading || (authMode === 'register' && !authConfig.registration_enabled)" @click="submitAuth">{{ authLoading ? '处理中…' : authMode === 'login' ? '登录' : authMode === 'register' ? (authConfig.registration_enabled ? '注册并验证邮箱' : '注册暂未开放') : authMode === 'verify' ? '确认验证' : authMode === 'reset-confirm' ? '设置新密码' : '发送重置邮件' }}</button>
        <p v-if="authMessage" class="auth-message">{{ authMessage }}</p>
        <div class="auth-links"><button v-if="authMode !== 'login'" type="button" @click="authMode = 'login'; authMessage = ''">返回登录</button><button v-if="authMode === 'login'" type="button" @click="authMode = 'register'; authMessage = ''">注册账号</button><button v-if="authMode === 'login'" type="button" @click="authMode = 'reset'; authMessage = ''">忘记密码</button><button v-if="authMode === 'login'" type="button" @click="openVerification(authForm.email, '请输入验证凭证，或重新发送验证邮件。')">邮箱尚未验证？前往验证</button></div>
      </div>
    </div>
  </section>
  <div v-else class="app-shell" :class="{ 'nav-collapsed': sidebarCollapsed }">
    <aside class="app-sidebar" :class="{ 'is-collapsed': sidebarCollapsed }">
      <div class="brand">
        <BrandLogo :icon="sidebarCollapsed" responsive />
        <button v-if="!sidebarCollapsed" class="collapse-button" type="button" title="收起导航" aria-label="收起导航" @click="sidebarCollapsed = true">
          <svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M9 3 5 7l4 4" />
          </svg>
        </button>
      </div>
      <div class="sidebar-body">
        <button v-if="sidebarCollapsed" class="sidebar-expand-button" type="button" title="展开导航" aria-label="展开导航" @click="sidebarCollapsed = false">»</button>
        <button class="new-chat-button" type="button" :title="sidebarCollapsed ? '新建对话' : undefined" @click="resetConversation(); activeView = 'workspace'"><span>＋</span><span v-if="!sidebarCollapsed">新建对话</span></button>
        <nav class="sidebar-nav" aria-label="主要导航">
          <p v-if="!sidebarCollapsed" class="nav-caption">工作空间</p>
          <button v-for="item in navItems" v-show="!item.adminOnly || authUser?.role === 'admin'" :key="item.id" class="nav-item" :class="{ active: activeView === item.id, disabled: !item.enabled }" type="button" :title="sidebarCollapsed ? item.label : undefined" @click="selectView(item)"><span class="nav-icon">{{ item.icon }}</span><span v-if="!sidebarCollapsed">{{ item.label }}</span><em v-if="!item.enabled && !sidebarCollapsed">暂未开放</em></button>
        </nav>
        <div class="recent-section"><p v-if="!sidebarCollapsed" class="nav-caption">最近对话</p><div v-if="!sidebarCollapsed" class="recent-empty">暂无对话记录</div></div>
        <div class="sidebar-profile"><div class="profile-avatar">{{ (authUser?.display_name || '研').slice(0, 1) }}</div><span v-if="!sidebarCollapsed">{{ authUser?.display_name || '个人工作空间' }}<small class="sidebar-email">{{ authUser?.email || '开发身份' }}</small><small v-if="quota?.ai_request" class="sidebar-email">今日 AI：{{ quota.ai_request.used }}/{{ quota.ai_request.limit }}</small></span><button v-if="!sidebarCollapsed" class="logout-button" type="button" @click="logout">退出</button></div>
      </div>
    </aside>

    <section class="app-main">
      <PageHeader :title="currentPage.title">
        <el-select v-model="selectedProjectId" class="project-select" size="small" placeholder="当前项目">
          <el-option v-for="project in projects" :key="project.project_id" :label="project.status === 'archived' ? project.name + '（已归档）' : project.name" :value="project.project_id" :disabled="project.status === 'archived'" />
          <template #empty><div class="select-empty">暂无项目，请先创建</div></template>
        </el-select>
        <button :class="activeView === 'projects' ? 'primary-button' : 'header-create-button'" type="button" @click="openCreateProject">＋ 新建项目</button>
        <button class="header-panel-button" type="button" :class="{ active: showSourcesPanel }" :aria-pressed="showSourcesPanel" @click="showSourcesPanel ? closeSourcesPanel() : openSourcesPanel(true)">{{ showSourcesPanel ? '收起资料面板' : '打开资料面板' }}</button>
        <button v-if="activeView === 'design' && designTab === 'research'" type="button" class="secondary-button" :disabled="designSending || !designPlan" @click="regenerateDesignPlan">重新生成对话方案</button>
        <button v-if="activeView === 'library' && libraryTab === 'ich'" type="button" class="secondary-button" :disabled="!ichArchive" @click="ichArchive.refresh()">刷新</button>
        <button v-if="activeView === 'case-detail' && selectedCase" type="button" class="secondary-button" @click="backToCases">返回案例库</button>
        <button v-if="activeView === 'admin' && authUser?.role === 'admin'" type="button" class="secondary-button" @click="loadAdmin">刷新</button>
      </PageHeader>

      <div class="content-grid" :class="{ 'without-sources': !showSourcesPanel }">
        <main class="workbench">
          <p v-if="currentPage.description" class="page-description">{{ currentPage.description }}</p>
          <section v-if="activeView === 'workspace'" class="workspace-view">
            <div v-if="!hasMessages" class="welcome-panel">
              <BrandLogo class="welcome-logo" />
              <h2>开启你的田野研究</h2><p>从研究问题出发，让调查资料转化为可信的研究成果。</p>
              <div class="capability-grid">
                <button v-for="card in capabilityCards" :key="card.id" class="capability-card" type="button" @click="chooseCapability(card)"><span class="capability-icon">{{ card.icon }}</span><span class="capability-copy"><strong>{{ card.title }}</strong><small>{{ card.description }}</small></span><span class="card-arrow">↗</span></button>
              </div>
              <div class="prompt-section"><div class="section-label">试试这样提问</div><button v-for="prompt in promptExamples" :key="prompt" class="prompt-item" type="button" @click="fillPrompt(prompt)"><span>{{ prompt }}</span><span>↗</span></button></div>
            </div>

            <div v-else class="conversation-view">
              <div class="conversation-head"><div><span class="header-eyebrow">当前会话</span><h2>{{ currentProjectLabel }}</h2></div><span class="message-count">{{ messages.length }} 条消息</span></div>
              <div class="conversation-scroll">
                <article v-for="(message, index) in messages" :key="message.role + '-' + index" class="chat-message" :class="message.role"><div v-if="message.role === 'user'" class="message-avatar">我</div><BrandLogo v-else icon class="assistant-avatar" aria-hidden="true" /><div class="message-body"><div class="message-meta">{{ message.role === 'user' ? '你' : '问野 AI' }}</div><div v-if="message.role === 'assistant'" class="message-content markdown-content" v-html="formatMarkdown(message.content)" @click="handleCitationClick($event, message)" /><div v-else class="message-content">{{ message.content }}</div><div v-if="message.result?.analysis_scope?.segment_count" class="analysis-scope-note">分析范围：{{ message.result.analysis_scope.source_count }} 份资料 · {{ message.result.analysis_scope.analyzed_segment_count }}/{{ message.result.analysis_scope.segment_count }} 个片段<span v-if="message.result.analysis_scope.coverage_ratio < 1"> · 覆盖 {{ Math.round(message.result.analysis_scope.coverage_ratio * 100) }}%</span></div><div v-if="message.result?.limitations?.length" class="message-limitations">{{ message.result.limitations.join('；') }}</div><div v-if="message.result?.error_code" class="message-error">{{ message.result.error_message || '本次模型任务未完成' }}</div><div v-if="message.result?.evidence?.length" class="message-evidence"><span>已关联 {{ message.result.evidence.length }} 条证据</span><span class="status-pill" :class="statusTone(message.result.review_status)">{{ statusLabel(message.result.review_status) }}</span></div></div></article>
                <div v-if="processing" class="typing-row"><BrandLogo icon class="assistant-avatar" /><span>正在整理研究建议…</span></div>
              </div>
            </div>

            <div class="composer-wrap" :class="{ 'drop-active': chatDragActive }" @dragover.prevent="selectedProjectId && (chatDragActive = true)" @dragleave.prevent="chatDragActive = false" @drop.prevent="handleChatDrop">
              <div v-if="chatDragActive" class="composer-drop-hint">松开即可上传到当前项目</div>
              <ChatComposer ref="composerRef" v-model="question" placeholder="描述你的研究问题，或拖拽上传资料…" :disabled="processing || chatAttachments.some((item) => item.status === 'failed')" @send="ask">
                <template #attachments>
                <div v-if="chatAttachments.length" class="chat-attachments">
                  <div v-for="attachment in chatAttachments" :key="attachment.id" class="chat-attachment" :class="attachment.status">
                    <span class="chat-attachment-icon">▤</span>
                    <span class="chat-attachment-copy"><strong>{{ attachment.name }}</strong><small>{{ attachment.message || attachment.status }}<template v-if="attachment.status === 'uploading' || attachment.status === 'processing'"> · {{ attachment.progress }}%</template></small><span v-if="['uploading', 'processing', 'ready'].includes(attachment.status)" class="chat-attachment-bar"><i :style="{ width: Math.max(2, attachment.progress) + '%' }"></i></span></span>
                    <button v-if="attachment.status === 'failed'" type="button" class="chat-attachment-retry" @click="retryChatAttachment(attachment)">重试</button>
                    <button type="button" class="chat-attachment-remove" title="移除附件" @click="removeChatAttachment(attachment)">×</button>
                  </div>
                </div>
                </template>
                <button type="button" class="composer-tool" @click="openChatFileDialog">＋ 添加附件</button><button type="button" class="composer-tool" @click="openSourcePicker">关联项目资料</button><button type="button" class="composer-tool" :class="{ selected: requestedAction }" @click="requestedAction = requestedAction ? '' : 'research_design'">智能任务识别⌄</button><span v-if="selectedSourceCount" class="source-context">{{ selectedSourceCount }} 份资料已关联</span>
                <input ref="chatFileInputRef" class="visually-hidden" type="file" multiple accept=".txt,.md,.csv,.xlsx,.xls,.docx,.pdf" @change="handleChatFiles" />
              </ChatComposer>
              <p class="verification-note">支持多文件与拖拽上传；AI 生成的研究建议及分析结果需由研究者核验。</p>
            </div>
          </section>

          <section v-else-if="activeView === 'projects'" class="subpage projects-page">
            <div class="project-tabs" role="tablist">
              <button type="button" :class="{ active: projectTab === 'active' }" @click="projectTab = 'active'">进行中<span>{{ activeProjects.length }}</span></button>
              <button type="button" :class="{ active: projectTab === 'archived' }" @click="projectTab = 'archived'">已归档<span>{{ archivedProjects.length }}</span></button>
            </div>
            <div v-if="visibleProjects.length" class="project-grid">
              <article v-for="project in visibleProjects" :key="project.project_id" class="project-card" :class="{ selected: project.project_id === selectedProjectId }">
                <div class="project-card-head"><span class="project-card-icon">⌂</span><span class="status-pill" :class="project.status === 'archived' ? 'pending' : 'success'">{{ projectStatusLabel(project.status) }}</span></div>
                <h3>{{ project.name }}</h3>
                <p class="project-topic">{{ project.topic || '未填写研究主题' }}</p>
                <p class="project-description">{{ project.description || '暂无项目描述' }}</p>
                <dl class="project-meta">
                  <div><dt>资料数量</dt><dd>{{ project.source_count || 0 }} 份</dd></div>
                  <div><dt>创建时间</dt><dd>{{ formatDate(project.created_at) }}</dd></div>
                  <div><dt>更新时间</dt><dd>{{ formatDate(project.updated_at) }}</dd></div>
                </dl>
                <div class="project-card-actions">
                  <button type="button" class="project-action primary" :disabled="project.status === 'archived'" @click="switchProject(project)">{{ project.project_id === selectedProjectId ? '当前项目' : '设为当前' }}</button>
                  <button type="button" class="project-action" @click="openProjectDetail(project)">查看详情</button>
                  <button type="button" class="project-action" @click="openProjectEdit(project)">编辑</button>
                  <button type="button" class="project-action" @click="toggleProjectArchive(project)">{{ project.status === 'archived' ? '取消归档' : '归档' }}</button>
                  <button type="button" class="project-action danger" :disabled="deletingProjectId === project.project_id" @click="confirmDeleteProject(project)">{{ deletingProjectId === project.project_id ? '删除中…' : '删除' }}</button>
                </div>
              </article>
            </div>
            <div v-else class="empty-state"><span>⌂</span><h3>{{ projectTab === 'archived' ? '没有已归档项目' : '还没有研究项目' }}</h3><p>{{ projectTab === 'archived' ? '归档后的项目会保留资料，可随时取消归档。' : '创建一个项目，开始整理你的田野资料。' }}</p></div>
          </section>

          <section v-else-if="activeView === 'design'" class="subpage design-page">

            <div class="design-tab-bar">
              <button
                v-for="tab in designTabs"
                :key="tab.id"
                type="button"
                class="design-tab"
                :class="{ active: designTab === tab.id }"
                @click="designTab = tab.id"
              >
                <span class="design-tab-icon">{{ tab.icon }}</span>
                <span class="design-tab-copy"><strong>{{ tab.label }}</strong><small>{{ tab.description }}</small></span>
              </button>
            </div>

            <div v-if="!currentProject" class="empty-state compact">
              <span>◇</span>
              <h3>请先创建研究项目</h3>
              <p>设计稿、文献题录与审核记录都会保存在当前项目下。</p>
              <button class="primary-button" type="button" @click="openCreateProject">＋ 新建项目</button>
            </div>

            <template v-else>
              <p class="design-review-note"><span v-if="design?.plan_version" class="status-pill success">对话方案 v{{ design.plan_version }}</span> 系统会先检查生成内容。请核对文献来源与核验等级，修改并审核初稿，勿引用来源不明的内容。</p>
              <div v-if="designTab === 'research'" class="design-mode-switch">
                <button type="button" :class="{ active: designMode === 'chat' }" @click="designMode = 'chat'">对话式方案</button>
                <button type="button" :class="{ active: designMode === 'structured' }" @click="designMode = 'structured'">结构化设计（六要素对齐）</button>
              </div>

              <div v-show="designTab === 'research' && designMode === 'chat'" class="design-workbench">
              <section class="design-chat-panel">
                <header class="design-panel-head">
                  <div><h3>研究设计对话</h3><small>{{ currentProject.name }}</small></div>
                  <span class="design-msg-count">{{ designMessages.length }} 条</span>
                </header>
                <div ref="designChatScroll" class="design-chat-scroll">
                  <div v-if="designLoading" class="design-placeholder">正在加载该项目的研究设计…</div>
                  <template v-else>
                    <div v-if="!designMessages.length" class="design-welcome">
                      <strong>先描述你的研究主题</strong>
                      <p>例如：我想调查广埠屯城市记忆的数字化征集现状，请帮我设计调查方案。</p>
                      <div class="design-starters">
                        <button v-for="starter in designStarters" :key="starter" type="button" @click="designInput = starter">{{ starter }}</button>
                      </div>
                    </div>
                    <article v-for="message in designMessages" :key="message.message_id" class="design-message" :class="message.role">
                      <div class="design-message-meta">{{ message.role === 'user' ? '你' : 'AI 研究助手' }}</div>
                      <div v-if="message.role === 'user'" class="design-bubble user">{{ message.content }}</div>
                      <div v-else class="design-bubble assistant markdown-content" v-html="formatMarkdown(message.content)" />
                      <div v-if="message.quick_replies?.length" class="design-quick-replies">
                        <button v-for="reply in message.quick_replies" :key="reply.field + '-' + reply.label" type="button" @click="applyDesignQuickReply(reply)">{{ reply.label }}</button>
                      </div>
                      <div v-if="message.changed_sections?.length" class="design-changed">已更新：{{ message.changed_sections.join('、') }}</div>
                    </article>
                    <div v-if="designSending" class="design-typing">AI 正在整理方案…</div>
                  </template>
                </div>
                <div class="design-composer">
                  <el-input v-model="designInput" class="design-composer-input" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" resize="none" placeholder="直接补充信息或提出修改，例如：调查周期改为三周，访谈提纲精简到 8 个问题" @keydown="handleDesignKeydown" />
                  <div class="design-composer-bar">
                    <span>补充增量信息即可，无需重复已提供的背景</span>
                    <button type="button" class="primary-button" :disabled="designSending || !designInput.trim()" @click="sendDesignInput">{{ designSending ? '生成中…' : '发送' }}</button>
                  </div>
                </div>
              </section>

              <section class="design-plan-panel">
                <header class="design-panel-head">
                  <div><h3>研究方案成果</h3><small>{{ designPlan ? designPlanTitle : '尚未生成方案' }}</small></div>
                  <div class="design-plan-actions">
                    <template v-if="!designEditing">
                      <button type="button" class="plan-tool" :disabled="!designPlan" @click="startDesignEdit">编辑方案</button>
                    </template>
                    <template v-else>
                      <button type="button" class="plan-tool" @click="cancelDesignEdit">取消</button>
                      <button type="button" class="plan-tool primary" :disabled="designSaving" @click="saveDesignEdit">{{ designSaving ? '保存中…' : '保存修改' }}</button>
                    </template>
                    <button type="button" class="plan-tool" :disabled="!designPlan" @click="copyDesignPlan">复制</button>
                    <button type="button" class="plan-save-button" :disabled="!designPlan || designArtifactSaving" @click="saveDesignArtifact">{{ designArtifactSaving ? '保存中…' : '保存成果' }}</button>
                  </div>
                </header>

                <div v-if="!designPlan" class="design-plan-empty">
                  <span>◇</span>
                  <h4>还没有生成方案</h4>
                  <p>{{ designMissingLabels.length ? '先在左侧补充：' + designMissingLabels.slice(0, 4).join('、') : '可以先生成一版初稿，再逐节细化。' }}</p>
                  <button type="button" class="primary-button" :disabled="designSending" @click="sendDesignMessage('请先生成一版研究方案初稿，未确认的信息标注为待确认假设。', { action: 'generate' })">生成方案初稿</button>
                </div>

                <template v-else>
                  <div class="design-brief-strip">
                    <span v-for="field in designBriefFields.filter((item) => !item.missing)" :key="field.field" class="design-brief-chip"><em>{{ field.label }}</em>{{ field.value }}</span>
                    <span v-for="label in designMissingLabels" :key="'missing-' + label" class="design-brief-chip missing"><em>{{ label }}</em>待确认</span>
                  </div>
                  <nav class="design-toc" aria-label="方案章节">
                    <button v-for="section in designSections" :key="section.key + '-' + section.index" type="button" @click="scrollToDesignSection(section)">
                      <span class="design-toc-index">{{ String(section.index).padStart(2, '0') }}</span>
                      <span class="design-toc-title">{{ section.title }}</span>
                      <span class="design-toc-action" :class="{ busy: designSectionBusy === section.key }" @click.stop="regenerateDesignSection(section)">{{ designSectionBusy === section.key ? '重写中' : '重写' }}</span>
                    </button>
                  </nav>
                  <div class="design-plan-scroll">
                    <div v-if="designEditing" class="design-plan-editor">
                      <p class="design-editor-hint">使用 Markdown 编辑；保存后会生成新版本，并保留在当前项目内。</p>
                      <el-input v-model="designDraft" type="textarea" :autosize="{ minRows: 18, maxRows: 40 }" resize="none" />
                    </div>
                    <template v-else>
                      <h3 class="design-plan-title">{{ designPlanTitle }}</h3>
                      <div ref="designPlanBody" class="markdown-content design-plan-markdown" v-html="formatMarkdown(designBody)" />
                      <p v-if="design.artifact_id" class="design-artifact-note">已保存到成果中心 · <button type="button" class="link-button" @click="goToArtifactCenter">前往查看</button></p>
                    </template>
                  </div>
                </template>
              </section>
              </div>

              <DesignStudio
                v-if="designTab === 'research' && designMode === 'structured'"
                design-type="research"
                :api="api"
                :project-id="selectedProjectId"
                @auth-expired="handleSourceAuthExpired"
              />
              <DesignStudio
                v-else-if="designTab === 'interview' || designTab === 'survey' || designTab === 'mixed'"
                :key="designTab"
                :design-type="designTab"
                :api="api"
                :project-id="selectedProjectId"
                @auth-expired="handleSourceAuthExpired"
              />
              <LiteratureImportPanel
                v-else-if="designTab === 'literature'"
                :api="api"
                :project-id="selectedProjectId"
                @auth-expired="handleSourceAuthExpired"
              />
            </template>
          </section>

          <section v-else-if="activeView === 'sources'" class="subpage" :class="{ 'media-page': sourceTab === 'media' }">
            <div class="source-mode-switch">
              <button type="button" :class="{ active: sourceTab === 'files' }" @click="sourceTab = 'files'">文件资料</button>
              <button type="button" :class="{ active: sourceTab === 'media' }" @click="sourceTab = 'media'">多媒体资料</button>
              <small v-if="sourceTab === 'files'">文本、表格与文档的解析与索引</small>
            </div>
            <template v-if="sourceTab === 'files'">

            <SourceUploadZone v-if="selectedProjectId" class="sources-upload-card" :api="api" :project-id="selectedProjectId" default-type="auto" hint="上传后保留原始文件，自动解析并建立索引" @uploaded="onSourceUploaded" @auth-expired="handleSourceAuthExpired" />
            <div v-else class="empty-state compact"><span>▤</span><h3>请先创建研究项目</h3><p>创建项目后才能上传资料。</p><button class="primary-button" type="button" @click="openCreateProject">＋ 新建项目</button></div>
            <div class="source-overview-card"><div class="overview-stat"><strong>{{ sourceRows.length }}</strong><span>当前项目资料</span></div><div class="overview-stat"><strong>{{ sourceRows.filter((item) => item.processStatus === 'READY').length }}</strong><span>已处理</span></div><div class="overview-stat"><strong>{{ sourceRows.filter((item) => item.indexStatus === 'INDEXED').length }}</strong><span>已建立索引</span></div></div>
            <div v-if="sourceRows.length" class="source-table-card"><div v-for="source in sourceRows" :key="source.source_id" class="source-table-row"><span class="source-file-icon">▤</span><div><strong>{{ source.fileName }}</strong><small>{{ source.source_type }} · {{ formatBytes(source.fileSize) }} · {{ formatDateTime(source.uploadedAt) }} · {{ source.segmentCount }} 个片段</small></div><span class="status-pill" :class="statusTone(source.processStatus)">{{ statusLabel(source.processStatus) }}</span><button class="source-detail-action" type="button" @click="openSourceDetail(source)">详情</button><button class="source-delete-action" type="button" :disabled="deletingSourceId === source.source_id" @click="confirmDeleteSource(source)">{{ deletingSourceId === source.source_id ? '删除中…' : '删除' }}</button></div></div>
            <div v-else class="empty-state compact"><span>▤</span><h3>当前项目还没有资料</h3><p>从右侧面板上传访谈、问卷或文献。</p></div>
            </template>
            <MediaLibrary v-if="sourceTab === 'media' && selectedProjectId"
              :api="api"
              :project-id="selectedProjectId"
              @auth-expired="handleSourceAuthExpired"
              @changed="selectedProjectId && loadSources(selectedProjectId)"
            />
            <div v-if="sourceTab === 'media' && !selectedProjectId" class="empty-state compact">
              <span>▤</span><h3>请先创建研究项目</h3><p>创建项目后才能上传音视频资料。</p>
              <button class="primary-button" type="button" @click="openCreateProject">＋ 新建项目</button>
            </div>
          </section>

          <section v-else-if="activeView === 'analysis'" class="subpage analysis-page" :class="{interview:!!currentProject}">
            <div v-if="!currentProject" class="empty-state compact"><span>▥</span><h3>请先创建研究项目</h3><p>选择项目后才能选择资料并开始分析。</p></div>
            <template v-else>
              <div class="analysis-config-card">
                <div class="analysis-tabs"><button type="button" :class="{ active: analysisType === 'qualitative' }" @click="analysisType = 'qualitative'; analysisResult = null">访谈质性分析</button><button type="button" :class="{ active: analysisType === 'quantitative' }" @click="analysisType = 'quantitative'; analysisResult = null">问卷定量分析</button><button type="button" :class="{ active: analysisType === 'multi_source' }" @click="analysisType = 'multi_source'; analysisResult = null">多源综合分析</button></div>

                <input ref="analysisMaterialInputRef" class="visually-hidden" type="file" :accept="analysisMaterialAccept(analysisType === 'qualitative' ? 'qualitative' : analysisType === 'multi_source' ? 'multi' : analysisQuestionnaireMode)" @change="uploadAnalysisMaterial" />
                <div v-if="analysisMaterialState.status !== 'idle'" class="questionnaire-upload-card">
                  <div class="questionnaire-upload-row"><span>{{ analysisMaterialState.file?.name || '新资料' }}</span><small>{{ analysisMaterialState.message }}</small></div>
                  <div v-if="analysisMaterialState.progress" class="upload-progress"><span :style="{ width: analysisMaterialState.progress + '%' }"></span></div>
                  <div class="questionnaire-upload-actions"><button v-if="analysisMaterialState.status === 'success' || analysisMaterialState.status === 'failed'" type="button" class="secondary-button" @click="clearAnalysisMaterialState">清除</button></div>
                </div>

                <InterviewConversation v-if="analysisType==='qualitative'" ref="interviewChat" :key="selectedProjectId"
                  :project-id="selectedProjectId" :request="request" :wait-for-task="waitForTask" :authorize="confirmInterviewAccess"
                  :media="sourceRows.filter(r=>r.versionId && /\.(mp3|mp4|wav|m4a|mov|webm|aac|flac|avi)$/i.test(r.fileName))"
                  :methods="interviewMethods" :options="interviewSourceOptions" v-model:selected="analysisSelectedSourceVersions"
                  v-model:method="analysisMethod" :run="analysisResult" @result="run=>analysisResult=run" @jump="jumpToCode"
                  @refresh="loadAnalysisData()" @upload="openAnalysisMaterial('qualitative')">
                  <template #result>
              <AnalysisResultPanel v-if="analysisResult" :key="analysisResult.analysis_run_id" :title="runTitle(analysisResult)"
                :method="analysisModeLabel(analysisResult.output)" :review="reviewText(analysisResult)"
                :question="analysisResult.output?.research_question" :version="analysisResult.output?.coding_version">
                <QualitativeResult ref="codingPanel" v-if="analysisResult.analysis_type==='qualitative'" :busy="processing"
                  :output="analysisResult.output" @change="changeCoding" @locate="locateAnalysisEvidence" />
                <template #actions>
                  <button class="secondary-button" v-if="analysisResult.output.skill_run_id" @click="interviewChat?.focus()">继续追问 ↑</button>
                  <button class="secondary-button" @click="reviewAnalysis(analysisResult)">人工审核</button>
                  <button class="primary-button" :disabled="processing" @click="analysisReport(analysisResult)">生成报告</button>
                  <button class="secondary-button" :disabled="processing" @click="analysisReport(analysisResult,true)">导出报告</button>
                  <button class="secondary-button" @click="deleteAnalysis(analysisResult)">删除</button>
                </template>
              </AnalysisResultPanel>
                  </template>
                </InterviewConversation>
                <QuestionnaireConversation ref="questionnaireChat" v-else-if="analysisType==='quantitative'" :key="'qr'+selectedProjectId"
                  :project-id="selectedProjectId" :request="request" :wait-for-task="waitForTask"
                  :datasets="datasets" :report-sources="reportSourceOptions" :run="analysisResult"
                  v-model:mode="analysisQuestionnaireMode" v-model:dataset-id="analysisSelectedDataset"
                  v-model:report-id="analysisSelectedReportVersion"
                  @result="run=>analysisResult=run" @refresh="loadAnalysisData()"
                  @upload="openAnalysisMaterial(analysisQuestionnaireMode==='raw'?'raw':'report')"
                  @review="reviewAnalysis" @report="run=>analysisReport(run)" @export="run=>analysisReport(run,true)"
                  @delete="deleteAnalysis" @workbench="showQuantWorkbench=!showQuantWorkbench" />
                <MixedMethodsWorkbench v-else ref="mixedChat" :key="'mix'+selectedProjectId"
                  :project-id="selectedProjectId" :request="request" :wait-for-task="waitForTask"
                  :sources="sourceRows" :datasets="datasets" :runs="analysisRuns" :run="analysisResult"
                  @upload="type=>{analysisMaterialType=type;openAnalysisMaterial('multi')}"
                  @result="run=>analysisResult=run" @refresh="loadAnalysisData()" @supplement="supplementAnalysis"
                  @open="openAnalysis" @locate="locateAnalysisEvidence" @review="reviewAnalysis"
                  @report="run=>analysisReport(run)" @export="run=>analysisReport(run,true)" @delete="deleteAnalysis">
              <AnalysisResultPanel v-if="analysisResult?.analysis_type==='multi_source'" :key="analysisResult.analysis_run_id" :title="runTitle(analysisResult)"
                :method="analysisModeLabel(analysisResult.output)" :review="reviewText(analysisResult)"
                :question="analysisResult.output?.research_question" :version="analysisResult.output?.coding_version">
                <template v-if="analysisResult">
                <div v-if="analysisScopeSummary.length" class="dataset-summary"><span v-for="chip in analysisScopeSummary" :key="chip">{{ chip }}</span></div>

                <div v-if="analysisFindings.length" class="result-section">
                  <h4>核心发现</h4>
                  <article v-for="(item, index) in analysisFindings" :key="index" class="finding-card">
                    <strong>{{ item.title }}</strong>
                    <AnalysisMarkdown :text="item.detail" />
                    <small v-if="item.source">{{ item.source }}</small>
                  </article>
                </div>

                <div v-if="analysisCharts.length" class="result-section">
                  <h4>统计图表</h4>
                  <div class="chart-grid">
                    <div v-for="chart in analysisCharts" :key="chart.chart_id || chart.field" class="chart-card">
                      <h4>{{ chart.title || chart.field }}</h4>
                      <div class="hbar-chart">
                        <div v-for="(value, index) in chart.values" :key="index" class="hbar-row">
                          <small class="hbar-label" :title="chart.labels[index]">{{ chart.labels[index] }}</small>
                          <div class="hbar-track"><div class="hbar-fill" :style="{ width: chartMax(chart) ? Math.max(2, value / chartMax(chart) * 100) + '%' : '2%' }"></div></div>
                          <b class="hbar-value">{{ chartValueText(chart, value) }}</b>
                        </div>
                      </div>
                      <small v-if="chart.note" class="chart-note">{{ chart.note }}</small>
                    </div>
                  </div>
                </div>

                <div v-if="analysisTables.length" class="result-section">
                  <h4>统计表</h4>
                  <div v-for="table in analysisTables" :key="table.table_id || table.title" class="stat-table-block">
                    <strong>{{ table.title }}</strong>
                    <div class="markdown-table-wrap"><table><thead><tr><th v-for="(header, headerIndex) in table.headers" :key="headerIndex">{{ header }}</th></tr></thead><tbody><tr v-for="(row, rowIndex) in table.rows" :key="rowIndex"><td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell }}</td></tr></tbody></table></div>
                  </div>
                </div>

                <div v-if="analysisResult.output?.descriptive" class="result-section">
                  <h4>描述性统计</h4>
                  <div class="result-table"><div v-for="(item, field) in analysisResult.output.descriptive" :key="field" class="result-row"><strong>{{ field }}</strong><span>{{ item.type === 'numeric' ? `均值 ${item.mean} · 中位数 ${item.median} · 有效 ${item.valid_n}` : `有效 ${item.valid_n} · 缺失 ${item.missing} · ${item.frequencies?.map((v) => v.label + '：' + v.count).join('，')}` }}</span></div></div>
                </div>

                <div v-if="analysisResult.output?.group_findings?.length" class="result-section">
                  <h4>分组资料</h4>
                  <article v-for="group in analysisResult.output.group_findings" :key="group.group" class="group-card">
                    <AnalysisMarkdown :text="group.group" />
                    <small>资料 {{ group.source_count }} 份 · 片段/条目 {{ group.segment_count }}</small>
                    <details v-if="group.key_quotes?.length"><summary>查看资料摘录</summary><AnalysisMarkdown v-for="(quote,index) in group.key_quotes" :key="index" :text="quote.quote" /></details>
                  </article>
                </div>

                <div v-if="analysisResult.output?.conclusion" class="result-section">
                  <h4>分析结论</h4>
                  <AnalysisMarkdown v-for="(item,index) in [analysisResult.output.conclusion].flat()" :key="index" :text="item" />
                </div>

                <div v-if="analysisEvidenceList.length" class="result-section">
                  <h4>来源证据</h4>
                  <details v-for="(item,index) in analysisEvidenceList" :key="item.id || index" class="result-evidence">
                    <summary>{{ item.source }} · {{ evidenceLocator(item.locator) }}</summary>
                    <AnalysisMarkdown :text="item.quote" />
                  </details>
                </div>
                <div v-if="analysisResult.output?.ai_summary" class="result-section"><h4>AI 解读</h4><AnalysisMarkdown :text="analysisResult.output.ai_summary" /></div>
                <AnalysisMarkdown v-for="(item,index) in analysisResult.output?.limitations" :key="index" :text="item" />
                </template>
                <template #actions>
                  <button class="secondary-button" v-if="analysisResult.output.skill_run_id" @click="interviewChat?.focus()">继续追问 ↑</button>
                  <button class="secondary-button" @click="reviewAnalysis(analysisResult)">人工审核</button>
                  <button class="primary-button" :disabled="processing" @click="analysisReport(analysisResult)">生成报告</button>
                  <button class="secondary-button" :disabled="processing" @click="analysisReport(analysisResult,true)">导出报告</button>
                  <button class="secondary-button" @click="deleteAnalysis(analysisResult)">删除</button>
                </template>
              </AnalysisResultPanel>
                </MixedMethodsWorkbench>
              </div>
              <div v-if="analysisType==='quantitative' && showQuantWorkbench" class="analysis-workbench-embed">
                <div class="analysis-material-head">
                  <div><span class="field-label">数据清洗与统计工作台</span><p class="muted-note">清洗会生成新的数据集版本，不覆盖原始数据；日常分析可直接用问卷研究助手完成。</p></div>
                  <div class="analysis-material-actions"><button type="button" class="secondary-button" @click="showQuantWorkbench=false">收起</button></div>
                </div>
                <QuantitativeWorkbench :project-id="currentProject?.project_id" :datasets="datasets" :request="request" @datasets-changed="loadAnalysisData()" @message="(m) => ElMessage.info(m)" />
              </div>

              <button class="history-trigger" @click="taskHistory=true">◷　历史分析任务 · {{ historyRuns.length }}　›</button>
              <el-drawer v-model="taskHistory" title="历史分析任务" size="min(780px,94vw)" append-to-body>
              <div class="analysis-history">
                <article v-for="run in historyRuns" :key="run.analysis_run_id" class="analysis-record">
                  <div><strong>{{ runTitle(run) }}<template v-if="run.output?.coding_version"> · 第 {{ run.output.coding_version }} 版</template><template v-if="run.output?.integration_version"> · {{ run.output.design_label }} · 第 {{ run.output.integration_version }} 版</template></strong>
                    <div>{{ formatDateTime(run.created_at) }} · {{ reviewText(run) }}</div>
                    <details v-if="run.output?.research_question?.length>58"><summary>{{ run.output.research_question.slice(0,58) }}…</summary><AnalysisMarkdown :text="run.output.research_question" /></details>
                    <p v-else>{{ run.output?.research_question || '未填写研究问题' }}</p>
                  </div>
                  <div class="case-card-actions">
                    <button @click="openAnalysis(run)">查看</button><button @click="reviewAnalysis(run)">审核</button>
                    <button :disabled="processing" @click="analysisReport(run)">生成报告</button><button :disabled="processing" @click="analysisReport(run,true)">导出</button><button @click="deleteAnalysis(run)">删除</button>
                  </div>
                </article>
                <p v-if="!historyRuns.length">暂无历史分析</p>
              </div></el-drawer>
            </template>
          </section>

          <section v-else-if="activeView === 'artifacts'" class="subpage artifacts-page">
            <ArtifactCenterView :initial-artifact="targetArtifact" @opened="targetArtifact = ''" :request="request" :project-id="selectedProjectId" />
          </section>

          <section v-else-if="activeView === 'library' && libraryTab === 'ich'" class="subpage library-page">
            <IchArchiveView ref="ichArchive" :api-base="api" :project-id="selectedProjectId" :projects="projects" @select-project="selectedProjectId = $event">
              <LibrarySwitch :tabs="libraryTabs" :model-value="libraryTab" @update:model-value="switchLibraryTab" />
            </IchArchiveView>
          </section>

          <section v-else-if="activeView === 'case-detail'" class="subpage case-detail-page">
            <template v-if="selectedCase">
              <div class="case-status">
                <span class="muted-note">编号 {{ selectedCase.case_id }}</span>
                <span class="status-pill" :class="selectedCase.status === 'published' ? 'success' : 'pending'">{{ selectedCase.status === 'published' ? '已发布' : (selectedCase.status === 'pending_authorization' ? '待授权' : '待完善') }}</span>
              </div>
              <div class="case-detail-tabs" role="tablist">
                <button type="button" :class="{ active: caseDetailTab === 'overview' }" @click="switchCaseDetailTab('overview')">案例概览</button>
                <button type="button" :class="{ active: caseDetailTab === 'resources' }" @click="switchCaseDetailTab('resources')">公开资料</button>
              </div>
              <article v-if="caseDetailTab === 'overview'" class="case-detail-panel">
                <p class="case-detail-summary">{{ selectedCase.metadata?.summary || '暂无可公开简介。' }}</p>
                <dl class="case-detail-grid">
                  <div><dt>所在地区</dt><dd>{{ selectedCase.metadata?.province || '待核验' }} {{ selectedCase.metadata?.city || '' }}</dd></div>
                  <div><dt>类别 / 级别</dt><dd>{{ selectedCase.metadata?.category || '待核验' }} · {{ selectedCase.metadata?.level || '待核验' }}</dd></div>
                  <div><dt>核验状态</dt><dd>{{ selectedCase.metadata?.verification_status || '待核验' }}</dd></div>
                  <div><dt>公开权限</dt><dd>{{ selectedCase.metadata?.permission_status || '待授权' }}</dd></div>
                  <div><dt>已接入资料</dt><dd>{{ selectedCase.metadata?.resource_count || 0 }} 条</dd></div>
                  <div><dt>案例状态</dt><dd>{{ selectedCase.status === 'published' ? '已发布' : (selectedCase.status === 'pending_authorization' ? '待授权' : '待完善') }}</dd></div>
                </dl>
                <div class="case-detail-actions">
                  <button class="primary-button" type="button" @click="selectCase(selectedCase); fillPrompt('请参考当前案例的调查设计，说明可借鉴的方法与需要重新核验的事实。')">参考该案例设计调查方案</button>
                  <button class="secondary-button" type="button" @click="switchCaseDetailTab('resources')">查看公开资料</button>
                </div>
              </article>
              <article v-else class="case-detail-panel">
                <div class="case-resources-head"><div><h3>公开资料</h3><p>仅展示已发布、已核验且允许公开的独立资料；知识片段、登记表与来源索引不重复计入。</p></div><button v-if="caseMaterials.length" type="button" class="secondary-button" @click="loadCaseMaterials(selectedCaseId)">刷新</button></div>
                <div v-if="caseMaterialsLoading" class="detail-loading">正在加载公开案例资料…</div>
                <template v-else>
                  <div class="cm-category-tabs" role="tablist">
                    <button v-for="cat in caseMaterialCategories" :key="cat.category" type="button" :class="{ active: activeMaterialCategory === cat.category }" @click="selectMaterialCategory(cat.category)">{{ categoryIcon(cat.category) }} {{ cat.label }} ({{ cat.count }})</button>
                  </div>
                  <div v-if="filteredCaseMaterials().length" class="cm-list">
                    <p class="cm-list-head">共 {{ filteredCaseMaterials().length }} 份{{ categoryLabel(activeMaterialCategory) }}</p>
                    <article v-for="item in filteredCaseMaterials()" :key="item.material_id" class="cm-card" role="button" tabindex="0" @click="openMaterialDetail(item)" @keydown.enter="openMaterialDetail(item)">
                      <div class="cm-card-head"><span class="cm-id">{{ item.source_id || item.material_id }}</span><span class="status-pill success">{{ item.verification_status === 'PASSED' || item.verification_status === 'published' ? '已校验' : item.verification_status }}</span></div>
                      <h4>{{ item.title }}</h4>
                      <p class="cm-meta">{{ item.author }} · {{ item.year }}{{ item.source_type ? ' · ' + item.source_type : '' }}</p>
                      <p v-if="item.abstract" class="cm-abstract">{{ item.abstract }}</p>
                      <span class="cm-more">查看资料详情 ›</span>
                    </article>
                  </div>
                  <div v-else class="empty-state compact"><span>▤</span><h3>暂无{{ categoryLabel(activeMaterialCategory) }}</h3><p>当前案例暂无该类型的公开资料。</p></div>
                </template>
              </article>
            </template>
            <div v-else class="empty-state"><span>▦</span><h3>案例信息不可用</h3><p>请返回案例库重新选择案例。</p><button class="primary-button" type="button" @click="backToCases">返回案例库</button></div>
          </section>

          <section v-else-if="activeView === 'library' && libraryTab === 'cases'" class="subpage library-page">
            <LibrarySwitch :tabs="libraryTabs" :model-value="libraryTab" @update:model-value="switchLibraryTab" />
            <div v-if="cases.length" class="case-grid"><article v-for="item in cases" :key="item.case_id" class="case-card" :class="{ selected: item.case_id === selectedCaseId }"><span class="case-tag">{{ item.status === 'published' ? '已发布' : (item.status === 'pending_authorization' ? '待授权' : '待完善') }}</span><h3>{{ item.title }}</h3><p>{{ item.metadata?.province || '地区待核验' }} · {{ item.metadata?.category || '类别待核验' }} · {{ item.metadata?.level || '级别待核验' }}</p><small class="case-summary">{{ item.metadata?.summary || '暂无可公开简介' }}</small><small>已接入资料：{{ item.metadata?.resource_count || 0 }} 条</small><div class="case-card-actions"><button type="button" @click="selectCase(item)">向 AI 提问 ↗</button><button type="button" @click="openCaseDetail(item, 'overview')">查看详情</button><button type="button" @click="openCaseDetail(item, 'resources')">公开资料</button></div></article></div>
            <div v-else class="empty-state"><span>▦</span><h3>暂无案例</h3><p>案例目录正在准备中。</p></div>
          </section>

          <section v-else-if="activeView === 'library' && libraryTab === 'knowledge'" class="subpage knowledge-page library-page">
            <LibrarySwitch :tabs="libraryTabs" :model-value="libraryTab" @update:model-value="switchLibraryTab" />
            <div class="knowledge-tabs"><button type="button" :class="{ active: knowledgeKind === 'dialect' }" @click="selectKnowledgeKind('dialect')">地域方言知识</button><button type="button" :class="{ active: knowledgeKind === 'parallel' }" @click="selectKnowledgeKind('parallel')">方言对照语料</button><button type="button" :class="{ active: knowledgeKind === 'terminology' }" @click="selectKnowledgeKind('terminology')">专业术语</button><button type="button" :class="{ active: knowledgeKind === 'rules' }" @click="selectKnowledgeKind('rules')">研究规范（按任务加载）</button></div>
            <p class="knowledge-access-note">仅供查阅已发布且通过核验的条目，内部资源不公开。</p>
            <template v-if="knowledgeKind !== 'rules'">
              <div class="knowledge-search"><el-input v-model="knowledgeQuery" clearable :placeholder="knowledgeKind === 'terminology' ? '搜索术语名称、别名、释义或适用场景' : '搜索方言词、普通话释义或语境；留空则浏览全部已发布条目'" @keyup.enter="knowledgePage = 1; searchKnowledge()" /><button class="primary-button" type="button" @click="knowledgePage = 1; searchKnowledge()">搜索</button><button v-if="knowledgeQuery || knowledgeField || knowledgeRegion" class="secondary-button" type="button" @click="clearKnowledgeFilters">重置</button></div>
              <div class="knowledge-filter-row">
                <select v-if="knowledgeKind === 'terminology'" v-model="knowledgeField" class="knowledge-filter-select" @change="knowledgePage = 1; searchKnowledge()"><option value="">全部所属领域</option><option v-for="field in knowledgeFields" :key="field" :value="field">{{ field }}</option></select>
                <select v-else v-model="knowledgeRegion" class="knowledge-filter-select" @change="knowledgePage = 1; searchKnowledge()"><option value="">全部地区</option><option v-for="region in knowledgeRegions" :key="region" :value="region">{{ region }}</option></select>
                <span class="knowledge-scope-hint">{{ knowledgeQuery ? '关键词检索结果' : '默认按编号浏览已发布条目' }}</span>
              </div>
              <div v-if="knowledgeLoading" class="detail-loading">正在读取已发布知识条目…</div>
              <template v-else>
                <div class="knowledge-meta">当前显示 {{ knowledgeResults.length }} 条 · 共 {{ knowledgeTotal }} 条 · 资源清单 {{ knowledgeResources.length }} 项</div>
                <div v-if="knowledgeResults.length" class="knowledge-list">
                  <article v-for="item in knowledgeResults" :key="item.entry_id" class="knowledge-card knowledge-card-clickable" role="button" tabindex="0" @click="openKnowledgeDetail(item)" @keydown.enter="openKnowledgeDetail(item)">
                    <div class="knowledge-card-head"><span class="knowledge-id">{{ item.original_id || '条目' }}</span><span class="status-pill success">{{ item.verification_status }}</span></div>
                    <h3>{{ item.title || item.original_id }}</h3>
                    <template v-if="knowledgeKind === 'terminology'">
                      <p>{{ item.structured?.['专业定义'] || item.content }}</p>
                      <small>{{ item.structured?.['所属领域'] || '未标注领域' }} · {{ item.structured?.['适用场景'] || '适用场景待补' }}</small>
                    </template>
                    <template v-else-if="knowledgeKind === 'dialect'">
                      <p>{{ item.structured?.['普通话释义'] || item.content }}</p>
                      <small v-if="item.structured?.['读音及声调']">读音：{{ item.structured['读音及声调'] }}</small>
                      <small v-if="item.structured?.['使用语境/文化含义']">语境：{{ item.structured['使用语境/文化含义'] }}</small>
                      <small>{{ item.structured?.['具体地区'] || '地区未标注' }}</small>
                    </template>
                    <template v-else>
                      <p>{{ item.structured?.['普通话释义'] || item.content }}</p>
                      <small v-if="item.structured?.['上下文']">上下文：{{ item.structured['上下文'] }}</small>
                      <small>{{ item.structured?.['具体地区'] || '地区未标注' }}</small>
                    </template>
                    <small>{{ item.source_location }} · {{ item.permission_status }}</small>
                  </article>
                </div>
                <div v-else class="empty-state compact"><span>⌘</span><h3>{{ knowledgeKind === 'terminology' ? '暂无专业术语命中' : knowledgeKind === 'dialect' ? '暂无方言词条命中' : '暂无对照语料命中' }}</h3><p>{{ knowledgeQuery || knowledgeField || knowledgeRegion ? '当前关键词或筛选条件下没有已发布条目，可重置条件后浏览全部条目。' : '知识库中没有已发布的该类条目，请检查资源清单与导入结果。' }}</p></div>
                <div v-if="knowledgeTotal > knowledgePageSize" class="knowledge-pagination"><button type="button" class="secondary-button" :disabled="knowledgePage <= 1" @click="knowledgePageChanged(knowledgePage - 1)">上一页</button><span>第 {{ knowledgePage }} / {{ Math.max(1, Math.ceil(knowledgeTotal / knowledgePageSize)) }} 页</span><button type="button" class="secondary-button" :disabled="knowledgePage >= Math.ceil(knowledgeTotal / knowledgePageSize)" @click="knowledgePageChanged(knowledgePage + 1)">下一页</button></div>
              </template>
            </template>
            <div v-else class="knowledge-list"><article v-for="item in knowledgeResources.filter((resource) => resource.resource_scope === 'rules')" :key="item.resource_id" class="knowledge-card"><div class="knowledge-card-head"><span class="knowledge-id">{{ item.version }}</span><span class="status-pill success">已启用</span></div><h3>{{ item.metadata?.file_name || item.resource_type }}</h3><p>按任务加载的固定研究规范，不作为普通事实检索；适用范围由资源清单与规则内容共同约束。</p><small>{{ item.resource_type }} · {{ item.relative_path }}</small></article></div>
          </section>

          <section v-else-if="activeView === 'account'" class="subpage account-page">
            <div class="account-grid">
              <article class="account-card"><h3>基本信息</h3><p class="muted-note">{{ authUser?.email }}</p><el-input v-model="authForm.displayName" :placeholder="authUser?.display_name || '显示名称'" /><button class="primary-button" type="button" @click="saveProfile">保存显示名称</button><button class="secondary-button" type="button" @click="request('/auth/deletion-request', { method: 'POST' }).then(() => ElMessage.success('注销申请已记录')).catch((error) => ElMessage.error(error.message))">申请注销账号</button></article>
              <article class="account-card"><h3>修改密码</h3><p class="muted-note">登录凭据仅保存在服务端会话 Cookie 中。修改密码后需重新登录。</p><el-input v-model="authForm.currentPassword" type="password" show-password placeholder="当前密码" /><el-input v-model="authForm.newPassword" type="password" show-password placeholder="新密码（至少 8 位，含字母和数字）" /><button class="primary-button" type="button" @click="changePassword">修改密码</button></article>
              <article class="account-card quota-card"><h3>今日额度</h3><div v-for="(item, key) in quota" v-if="key !== 'date' && key !== 'storage'" :key="key" class="quota-row"><span>{{ key === 'ai_request' ? '普通 AI 请求' : key === 'deep_analysis' ? '深度分析' : '报告生成' }}</span><strong>{{ item.used }}/{{ item.limit == null ? '不限' : item.limit }}</strong></div><div v-if="quota?.storage" class="quota-row"><span>个人存储</span><strong>{{ quota.storage.used_mb }} / {{ quota.storage.limit_mb }} MB</strong></div></article>
            </div>
          </section>

          <section v-else-if="activeView === 'admin' && authUser?.role === 'admin'" class="subpage admin-page">
            <div class="admin-toolbar"><span>公开注册：<strong>{{ adminRegistrationEnabled ? '已开启' : '已关闭' }}</strong></span><button class="primary-button" type="button" @click="toggleRegistration">{{ adminRegistrationEnabled ? '关闭注册' : '开启注册' }}</button><span>模型服务：<strong>{{ adminModelServiceEnabled ? '运行中' : '已暂停' }}</strong></span><button class="secondary-button" type="button" @click="toggleModelService">{{ adminModelServiceEnabled ? '暂停模型' : '恢复模型' }}</button></div>
            <div class="admin-card"><h3>系统版本</h3><p class="muted-note">用于核对云端部署是否已更新到最新包。</p><div class="admin-global-stat"><span>版本：<strong>{{ systemBuild || '未知' }}</strong></span></div></div>
            <div class="admin-card"><h3>生成评委账号（免邮箱）</h3><p class="muted-note">为评委一键生成无需验证邮件的登录账号，评委凭登录名和密码即可登录。</p><div class="invite-form"><el-input v-model="inviteForm.loginName" placeholder="登录名（3-80 位字母/数字/点/下划线/连字符）" /><el-input v-model="inviteForm.displayName" placeholder="显示名称（如：评委 张三）" /><el-input v-model="inviteForm.password" type="password" show-password placeholder="初始密码（至少 8 位，含字母和数字）" /><button class="primary-button" type="button" :disabled="inviteLoading" @click="createInvite">{{ inviteLoading ? '创建中…' : '生成账号' }}</button></div><p v-if="inviteResult" class="invite-result">已创建账号 <strong>{{ inviteResult.login_name }}</strong>，密码为刚才设置的初始密码，请转告评委用于登录。</p></div>
            <div class="admin-card"><h3>评委体验入口</h3><p class="muted-note">首次使用请先设置密码，保存后再开启体验入口。请单独将密码告知评委。</p><div class="invite-form"><el-input v-model="judgeConfigForm.loginName" placeholder="体验登录名" /><el-input v-model="judgeConfigForm.password" type="password" show-password placeholder="新密码（留空则不修改）" /><button class="primary-button" type="button" :disabled="judgeConfigLoading" @click="saveJudgeConfig">保存</button><button class="secondary-button" type="button" @click="toggleJudgeLogin">{{ authConfig.judge_login_enabled ? '关闭体验入口' : '开启体验入口' }}</button></div></div>
            <div class="admin-card"><h3>用户账号</h3><p class="muted-note">此处仅管理账号状态，不提供未经审计的私人访谈访问权限。</p><div class="admin-table"><div class="admin-row admin-head"><span>账号</span><span>角色</span><span>状态</span><span>操作</span></div><div v-for="item in adminUsers" :key="item.user_id" class="admin-row"><span><strong>{{ item.display_name }}</strong><small>{{ item.email || item.user_id }}</small></span><span>{{ item.role }}</span><span>{{ item.status }}</span><button class="secondary-button" type="button" :disabled="item.user_id === authUser.user_id" @click="updateAdminUserStatus(item)">{{ item.status === 'active' ? '禁用' : '启用' }}</button></div></div></div>
            <div class="admin-card"><h3>Skill 版本与许可</h3><p class="muted-note">只登记服务端受信任目录中的 Skill，不提供上传入口；同一 Skill 同时只允许一个启用版本。</p><div class="invite-form"><button class="secondary-button" type="button" :disabled="adminSkillLoading" @click="syncSkillRegistry">{{ adminSkillLoading ? '读取中…' : '扫描受信任目录' }}</button></div><div v-if="adminSkills.length" class="admin-table"><div class="admin-row admin-head"><span>Skill</span><span>状态</span><span>许可</span><span>操作</span></div><div v-for="item in adminSkills" :key="item.skill_version_id" class="admin-row"><span><strong>{{ item.skill_id }}</strong><small>{{ item.version }} · {{ item.allowed_tools.length }} 个工具</small></span><span>{{ item.status }}</span><span>{{ item.license || '未声明' }}</span><button class="secondary-button" type="button" @click="toggleSkillStatus(item)">{{ item.status === 'enabled' ? '停用' : '启用' }}</button></div></div><p v-else class="muted-note">暂无已登记 Skill，可点击上方按钮扫描目录。</p></div>
            <div class="admin-card"><h3>最近 Skill 执行</h3><p class="muted-note">失败记录保留错误码与脱敏后的信息，不保存密钥与访谈原文。</p><div v-if="adminSkillRuns.length" class="admin-table"><div class="admin-row admin-head"><span>Skill</span><span>状态</span><span>错误码</span><span>时间</span></div><div v-for="item in adminSkillRuns" :key="item.skill_run_id" class="admin-row"><span><strong>{{ item.skill_id }}</strong><small>{{ item.skill_version }}</small></span><span>{{ item.status }}</span><span>{{ item.error_code || '—' }}</span><span>{{ (item.started_at || '').slice(0, 16).replace('T', ' ') }}</span></div></div><p v-else class="muted-note">暂无执行记录。</p></div>
            <div class="admin-card"><h3>模型调用统计</h3><div class="admin-global-stat" v-if="adminGlobalUsage"><span>全站今日调用：{{ adminGlobalUsage.call_count }}/{{ adminGlobalUsage.call_limit }}</span><span>Token：{{ adminGlobalUsage.token_count }}/{{ adminGlobalUsage.token_budget }}</span></div><div v-if="adminUsage.length" class="admin-table"><div class="admin-row admin-head"><span>日期</span><span>额度类型</span><span>次数</span><span>Token</span></div><div v-for="item in adminUsage" :key="item.usage_date + item.quota_type" class="admin-row"><span>{{ item.usage_date }}</span><span>{{ item.quota_type }}</span><span>{{ item.count }}</span><span>{{ item.token_count }}</span></div></div><p v-else class="muted-note">暂无调用记录。</p></div>
          </section>

          <section v-else class="subpage empty-state"><span>✦</span><h3>{{ currentPage.title }}暂未开放</h3><p>该模块将在后续版本中提供。</p></section>
        </main>

        <aside v-if="showSourcesPanel" class="source-panel">
          <div class="source-panel-head"><div><span class="header-eyebrow">当前上下文</span><h2>项目资料</h2></div><button type="button" class="icon-button" title="关闭资料面板" @click="showSourcesPanel = false">×</button></div>
          <div v-if="currentProject" class="current-project-card"><span>当前研究项目</span><strong>{{ currentProject.name }}</strong><small>{{ currentProject.topic || '未填写研究主题' }}</small><button type="button" @click="activeView = 'projects'">查看项目详情&nbsp;›</button></div>
          <div v-else class="project-empty-card"><span>还没有当前项目</span><button type="button" @click="openCreateProject">创建研究项目</button></div>
          <SourceUploadZone v-if="selectedProjectId" compact :api="api" :project-id="selectedProjectId" default-type="auto" :show-type-select="false" @uploaded="onSourceUploaded" @auth-expired="handleSourceAuthExpired" />
          <div v-else class="project-empty-card"><span>还没有当前项目</span><button type="button" @click="openCreateProject">创建研究项目</button></div>
          <div class="panel-section"><div class="panel-section-title"><strong>资料列表</strong><span>{{ sourceRows.length }}</span></div><div v-if="sourceRows.length" class="source-list"><div v-for="source in sourceRows" :key="source.source_id" class="source-item" :class="{ selected: selectedSourceIds.includes(source.source_id) }" role="button" tabindex="0" @click="toggleSourceSelection(source.source_id)" @keydown.enter="toggleSourceSelection(source.source_id)"><span class="source-file-icon">▤</span><span class="source-item-copy"><strong>{{ source.fileName }}</strong><small>{{ statusLabel(source.processStatus) }} · {{ statusLabel(source.indexStatus) }} · {{ source.segmentCount }} 个片段</small></span><button class="source-detail-action" type="button" @click.stop="openSourceDetail(source)">详情</button><button class="source-delete-action compact" type="button" :disabled="deletingSourceId === source.source_id" @click.stop="confirmDeleteSource(source)">{{ deletingSourceId === source.source_id ? '…' : '删' }}</button><span class="source-check">{{ selectedSourceIds.includes(source.source_id) ? '✓' : '' }}</span></div></div><div v-else class="source-empty">按实际资料展示<br><small>解析状态 / 来源 / 处理结果</small></div></div>
          <div v-if="focusedEvidence" class="focused-panel-evidence"><div><span>[{{ focusedEvidence.citation_index || '证据' }}]</span><strong>{{ focusedEvidence.source_title || '当前引用' }}</strong></div><p v-if="focusedEvidence.source_deleted" class="deleted-source-note">来源资料已删除，原文不再提供访问。</p><p v-else>{{ focusedEvidence.quote }}</p><small v-if="!focusedEvidence.source_deleted">{{ focusedEvidence.locator?.page ? '第 ' + focusedEvidence.locator.page + ' 页' : (focusedEvidence.locator?.paragraph ? '第 ' + focusedEvidence.locator.paragraph + ' 段' : '来源位置待定') }}</small><button type="button" @click="openFocusedEvidenceDetail">查看资料详情</button></div>
          <div class="panel-section evidence-section"><div class="panel-section-title"><strong>研究证据</strong><span v-if="evidenceItems.length">{{ evidenceItems.length }}</span></div><div v-if="evidenceItems.length" class="evidence-list"><button v-for="evidence in evidenceItems" :key="evidence.evidence_id" class="evidence-item" type="button" @click="viewEvidenceFromPanel(evidence)"><span class="evidence-index">[{{ evidence.citation_index || '—' }}]</span><p v-if="evidence.source_deleted" class="deleted-source-note">来源资料已删除，原文不再提供访问。</p><p v-else>{{ evidence.quote || '已关联来源片段' }}</p><small v-if="!evidence.source_deleted">{{ evidence.source_title || '资料来源' }} · {{ evidence.locator?.page ? '第 ' + evidence.locator.page + ' 页' : (evidence.locator?.paragraph ? '第 ' + evidence.locator.paragraph + ' 段' : '来源位置待定') }}</small><small v-else>历史引用仍保留，原文访问已关闭</small></button></div><div v-else class="evidence-empty">在资料分析后展示引用<br><small>证据将关联真实资料来源与原文位置</small></div></div>
        </aside>
      </div>
    </section>
  </div>

  <el-dialog v-model="materialDetailVisible" :title="selectedMaterial?.category_label || '资料详情'" width="640px" class="material-detail-dialog" destroy-on-close>
    <div v-if="selectedMaterial" class="cm-detail-content">
      <div class="cm-detail-head"><span class="cm-id">{{ selectedMaterial.source_id || selectedMaterial.material_id }}</span><span class="status-pill success">{{ selectedMaterial.verification_status === 'PASSED' || selectedMaterial.verification_status === 'published' ? '已校验' : selectedMaterial.verification_status }}</span></div>
      <h3>{{ selectedMaterial.title }}</h3>
      <dl class="cm-detail-grid">
        <div><dt>所属项目</dt><dd>{{ selectedMaterial.project_name || '待补充' }}</dd></div>
        <div v-if="selectedMaterial.author"><dt>{{ selectedMaterial.category === 'interview' ? '受访者/整理者' : '作者' }}</dt><dd>{{ selectedMaterial.author }}</dd></div>
        <div v-if="selectedMaterial.year && selectedMaterial.year !== '待补充'"><dt>发表时间</dt><dd>{{ selectedMaterial.year }}</dd></div>
        <div v-if="selectedMaterial.source_type && selectedMaterial.source_type !== '待补充'"><dt>{{ selectedMaterial.category === 'interview' ? '访谈类型' : '文献类型' }}</dt><dd>{{ selectedMaterial.source_type }}</dd></div>
        <div v-if="selectedMaterial.pages && selectedMaterial.pages !== '待补充'"><dt>页码/位置</dt><dd>{{ selectedMaterial.pages }}</dd></div>
      </dl>
      <div v-if="selectedMaterial.abstract" class="cm-detail-section"><h4>摘要</h4><p>{{ selectedMaterial.abstract }}</p></div>
      <div v-if="selectedMaterial.fragments && selectedMaterial.fragments.length" class="cm-detail-section"><h4>{{ selectedMaterial.category === 'interview' ? '访谈正文' : '主要研究内容' }}</h4><ol class="cm-fragments"><li v-for="(frag, idx) in selectedMaterial.fragments" :key="idx"><strong>{{ frag.title || frag.evidence_id }}</strong><p v-if="frag.content">{{ frag.content }}</p><small v-if="frag.page">{{ frag.page }}</small></li></ol></div>
      <div class="cm-detail-section"><h4>来源信息</h4><dl class="cm-detail-grid"><div v-if="selectedMaterial.publisher && selectedMaterial.publisher !== '待补充'"><dt>文献出处</dt><dd>{{ selectedMaterial.publisher }}</dd></div><div><dt>DOI / 原文链接</dt><dd>{{ selectedMaterial.doi || '待补充' }}</dd></div></dl></div>
      <div v-if="selectedMaterial.usage_notes" class="cm-detail-section"><h4>核验状态及使用限制</h4><p class="cm-usage-notes">{{ selectedMaterial.usage_notes }}</p></div>
    </div>
  </el-dialog>

  <el-dialog v-model="knowledgeDetailVisible" title="专业知识条目详情" width="560px" class="knowledge-detail-dialog" destroy-on-close>
    <div v-if="knowledgeDetail" class="knowledge-detail-content"><div class="knowledge-card-head"><span class="knowledge-id">{{ knowledgeDetail.original_id }}</span><span class="status-pill success">{{ knowledgeDetail.verification_status }}</span></div><h3>{{ knowledgeDetail.title }}</h3><dl class="knowledge-detail-grid"><div><dt>专业释义</dt><dd>{{ knowledgeDetail.structured?.['专业定义'] || knowledgeDetail.content || '未提供' }}</dd></div><div><dt>所属领域</dt><dd>{{ knowledgeDetail.structured?.['所属领域'] || '未标注' }}</dd></div><div><dt>适用场景</dt><dd>{{ knowledgeDetail.structured?.['适用场景'] || '未提供' }}</dd></div><div><dt>来源依据</dt><dd>{{ knowledgeDetail.structured?.['来源及位置'] || knowledgeDetail.source_location || '未提供' }}</dd></div><div><dt>使用限制</dt><dd>{{ knowledgeDetail.structured?.['使用限制'] || '未提供' }}</dd></div></dl><small>权限：{{ knowledgeDetail.permission_status }} · 来源位置：{{ knowledgeDetail.source_location }}</small></div>
  </el-dialog>

  <el-dialog v-model="sourcePickerVisible" title="关联项目资料" width="520px" class="source-picker-dialog" destroy-on-close>
    <div class="dialog-intro">选择本轮对话要参考的项目资料。列表只包含当前项目、当前账号有权访问的资料。</div>
    <div v-if="sourceRows.length" class="source-picker-list">
      <el-checkbox-group v-model="sourcePickerSelection">
        <el-checkbox v-for="source in sourceRows" :key="source.source_id" :label="source.source_id" class="source-picker-item">
          <span class="source-picker-name">{{ source.fileName }}</span>
          <small>{{ statusLabel(source.processStatus) }} · {{ source.segmentCount }} 个片段</small>
        </el-checkbox>
      </el-checkbox-group>
    </div>
    <div v-else class="detail-empty">当前项目还没有资料，请先在资料管理或右侧面板上传。</div>
    <template #footer><button class="dialog-cancel" type="button" @click="sourcePickerVisible = false">取消</button><button class="primary-button" type="button" @click="confirmSourcePicker">确定关联（{{ sourcePickerSelection.length }}）</button></template>
  </el-dialog>

  <el-dialog v-model="projectDetailVisible" title="项目详情" width="520px" class="project-detail-dialog" destroy-on-close>
    <div v-if="projectDetailLoading" class="detail-loading">正在读取项目信息…</div>
    <div v-else-if="projectDetail" class="project-detail-body">
      <div class="project-detail-head"><div><span class="header-eyebrow">项目编号 · {{ projectDetail.project_id }}</span><h3>{{ projectDetail.name }}</h3></div><span class="status-pill" :class="projectDetail.status === 'archived' ? 'pending' : 'success'">{{ projectStatusLabel(projectDetail.status) }}</span></div>
      <dl class="project-detail-grid">
        <div><dt>研究主题</dt><dd>{{ projectDetail.topic || '未填写研究主题' }}</dd></div>
        <div><dt>资料数量</dt><dd>{{ projectDetail.source_count || 0 }} 份</dd></div>
        <div><dt>创建时间</dt><dd>{{ formatDateTime(projectDetail.created_at) }}</dd></div>
        <div><dt>更新时间</dt><dd>{{ formatDateTime(projectDetail.updated_at) }}</dd></div>
      </dl>
      <div class="project-detail-description"><span>项目描述</span><p>{{ projectDetail.description || '暂无项目描述' }}</p></div>
      <p class="muted-note">项目资料、分析结果与成果均只对当前账号可见；共享案例和公开知识库不受项目操作影响。</p>
    </div>
    <template #footer><button class="dialog-cancel" type="button" @click="projectDetailVisible = false">关闭</button><button class="secondary-button" type="button" @click="projectDetailVisible = false; openProjectEdit(projectDetail)">编辑项目</button><button class="primary-button" type="button" :disabled="projectDetail?.status === 'archived'" @click="projectDetailVisible = false; switchProject(projectDetail)">{{ projectDetail?.project_id === selectedProjectId ? '进入当前项目' : '进入项目' }}</button></template>
  </el-dialog>

  <el-dialog v-model="projectEditVisible" title="编辑项目" width="500px" class="create-project-dialog" destroy-on-close>
    <div class="dialog-intro">修改项目名称、研究主题与描述，不会影响已上传资料和既有分析。</div>
    <el-form label-position="top" @submit.prevent="saveProjectEdit">
      <el-form-item label="项目名称" required><el-input v-model="projectEditForm.name" placeholder="项目名称" /></el-form-item>
      <el-form-item label="研究主题"><el-input v-model="projectEditForm.topic" placeholder="研究主题" /></el-form-item>
      <el-form-item label="项目描述"><el-input v-model="projectEditForm.description" type="textarea" :rows="3" resize="none" placeholder="研究对象、范围或阶段目标" /></el-form-item>
    </el-form>
    <template #footer><button class="dialog-cancel" type="button" @click="projectEditVisible = false">取消</button><button class="primary-button" type="button" :disabled="projectSaving || !projectEditForm.name.trim()" @click="saveProjectEdit">{{ projectSaving ? '保存中…' : '保存修改' }}</button></template>
  </el-dialog>

  <el-dialog v-model="createDialogVisible" title="新建研究项目" width="460px" class="create-project-dialog" destroy-on-close>
    <div class="dialog-intro">先建立项目上下文，再上传资料并开始对话研究。</div>
    <el-form label-position="top" @submit.prevent="createProject">
      <el-form-item label="项目名称" required><el-input v-model="projectForm.name" placeholder="例如：社区治理与青年参与" /></el-form-item>
      <el-form-item label="研究主题"><el-input v-model="projectForm.topic" placeholder="可选，帮助 AI 理解项目方向" /></el-form-item>
      <el-form-item label="项目描述"><el-input v-model="projectForm.description" type="textarea" :rows="3" resize="none" placeholder="记录研究对象、范围或阶段目标" /></el-form-item>
    </el-form>
    <template #footer><button class="dialog-cancel" type="button" @click="createDialogVisible = false">取消</button><button class="primary-button" type="button" @click="createProject">创建项目</button></template>
  </el-dialog>

  <el-drawer v-model="sourceDetailVisible" :with-header="false" size="460px" class="source-detail-drawer">
    <div class="source-detail-head">
      <div><span class="header-eyebrow">资料详情</span><h2>{{ sourceDetail?.source?.fileName || sourceDetail?.source?.title || '项目资料' }}</h2><p>{{ sourceDetail?.source?.source_type || '资料' }} · {{ formatDateTime(sourceDetail?.source?.uploadedAt) }}</p></div>
      <button type="button" class="icon-button" title="关闭资料详情" @click="sourceDetailVisible = false">×</button>
    </div>
    <div v-if="sourceDetail" class="source-detail-status"><span class="status-pill" :class="statusTone(sourceDetail.source.processStatus)">{{ statusLabel(sourceDetail.source.processStatus) }}</span><span class="status-pill" :class="statusTone(sourceDetail.source.reviewStatus)">{{ statusLabel(sourceDetail.source.reviewStatus) }}</span><span class="status-pill" :class="statusTone(sourceDetail.source.indexStatus)">{{ statusLabel(sourceDetail.source.indexStatus) }}</span></div>
    <div class="detail-tabs" role="tablist"><button type="button" :class="{ active: sourceDetailTab === 'overview' }" @click="switchSourceDetailTab('overview')">处理概览</button><button type="button" :class="{ active: sourceDetailTab === 'raw' }" @click="switchSourceDetailTab('raw')">原始文本</button><button type="button" :class="{ active: sourceDetailTab === 'evidence' }" @click="switchSourceDetailTab('evidence')">证据片段</button><button type="button" :class="{ active: sourceDetailTab === 'records' }" @click="switchSourceDetailTab('records')">处理记录</button></div>
    <div v-if="sourceDetailLoading" class="detail-loading">正在读取真实资料详情…</div>
    <div v-else-if="sourceDetailTab === 'overview'" class="detail-pane overview-pane">
      <dl class="detail-metadata"><div><dt>文件名称</dt><dd>{{ sourceDetail.source.fileName }}</dd></div><div><dt>格式 / 大小</dt><dd>{{ sourceDetail.source.fileName?.split('.').pop()?.toUpperCase() || '未知' }} · {{ formatBytes(sourceDetail.source.fileSize) }}</dd></div><div><dt>上传时间</dt><dd>{{ formatDateTime(sourceDetail.source.uploadedAt) }}</dd></div><div><dt>解析片段</dt><dd>{{ sourceDetail.source.segmentCount }} 个</dd></div><div><dt>版本</dt><dd>v{{ detailVersion?.version_number || '—' }}</dd></div><div><dt>内容哈希</dt><dd class="breakable">{{ detailVersion?.content_hash || '—' }}</dd></div></dl>
      <div class="detail-action-row"><button type="button" class="secondary-button" @click="switchSourceDetailTab('raw')">查看原文</button><button type="button" class="secondary-button" @click="downloadSourceFile">下载原文件</button><button v-if="sourceDetail.source.processStatus === 'FAILED'" type="button" class="secondary-button" :disabled="processing" @click="retrySource(sourceDetail.source)">重试处理</button><button type="button" class="secondary-button danger-action" :disabled="deletingSourceId === sourceDetail.source.source_id" @click="confirmDeleteSource(sourceDetail.source)">{{ deletingSourceId === sourceDetail.source.source_id ? '删除中…' : '删除资料' }}</button></div>
      <div v-if="detailVersion?.metadata && Object.keys(detailVersion.metadata).length" class="parser-note"><strong>解析信息</strong><span v-for="(value, key) in detailVersion.metadata" :key="key">{{ key }}：{{ value }}</span></div>
    </div>
    <div v-else-if="sourceDetailTab === 'raw'" class="detail-pane raw-text-pane">
      <div v-if="sourceRawLoading" class="detail-loading">正在读取完整原文…</div>
      <template v-else>
        <div v-if="sourceRawMeta" class="raw-text-meta">
          <span class="raw-source-badge" :class="sourceRawMeta.raw_text_source">{{ sourceRawMeta.raw_text_source === 'original_file' ? '原文件文本' : sourceRawMeta.raw_text_source === 'segments' ? '解析还原文本' : '原文不可用' }}</span>
          <span v-if="sourceRawMeta.raw_text_available">{{ sourceRawMeta.char_count }} 字符 · {{ sourceRawMeta.segment_count }} 个解析片段</span>
          <span v-else>未获取到可展示的完整原文</span>
        </div>
        <p v-if="sourceRawMeta?.raw_text_notice" class="raw-text-notice">{{ sourceRawMeta.raw_text_notice }}</p>
        <pre v-if="sourceRawText" class="raw-text-body">{{ sourceRawText }}</pre>
        <div v-else class="detail-empty">无法获取完整原文。{{ sourceRawMeta?.raw_text_notice || '请确认资料已完成解析，或下载原文件查看。' }}</div>
        <p v-if="sourceRawMeta?.truncated" class="raw-text-notice">原文较长，此处仅展示前 300000 个字符；可下载原文件查看完整内容。</p>
        <div class="raw-text-actions"><button type="button" class="secondary-button" :disabled="!sourceRawMeta?.raw_text_available" @click="downloadSourceFile">下载原文件核验</button></div>
      </template>
    </div>
    <div v-else-if="sourceDetailTab === 'evidence'" class="detail-pane">
      <div class="evidence-hint">证据片段按解析分块展示，保留分块编号与原文位置，便于回溯核验。</div>
      <div v-if="focusedEvidence" class="focused-evidence"><span>[{{ focusedEvidence.citation_index || '证据' }}]</span><strong>{{ focusedEvidence.source_title || sourceDetail.source.title }}</strong><p v-if="focusedEvidence.source_deleted" class="deleted-source-note">来源资料已删除，原文不再提供访问。</p><p v-else>{{ focusedEvidence.quote }}</p><small v-if="!focusedEvidence.source_deleted">{{ evidenceLocator(focusedEvidence.locator) }} · 审核状态：{{ statusLabel(focusedEvidence.review_status) }}</small></div>
      <div class="detail-search"><el-input v-model="sourceDetailQuery" size="small" clearable placeholder="搜索证据片段内容" @keyup.enter="searchDetailSegments" /><button type="button" class="secondary-button" @click="searchDetailSegments">搜索</button></div>
      <div v-if="sourceDetailSegments.length" class="detail-segment-list">
        <article v-for="segment in sourceDetailSegments" :key="segment.segment_id" class="detail-segment">
          <div class="segment-head"><span class="segment-index">第 {{ segment.ordinal }} 段</span><span class="segment-locator">{{ segmentLocation(segment) }}</span></div>
          <p v-if="focusedEvidence?.segment_id === segment.segment_id">{{ focusedEvidence.quote }}</p>
          <p v-else>{{ segment.text }}</p>
          <small class="segment-review">审核状态：{{ statusLabel(segment.review_status) }}</small>
        </article>
      </div>
      <div v-else class="detail-empty">没有找到可展示的证据片段。</div>
      <div class="detail-pagination"><button type="button" class="secondary-button" :disabled="sourceDetailPage <= 1" @click="changeDetailPage(sourceDetailPage - 1)">上一页</button><span>第 {{ sourceDetailPage }} / {{ detailPageCount }} 页 · 共 {{ sourceDetailTotal }} 段</span><button type="button" class="secondary-button" :disabled="sourceDetailPage >= detailPageCount" @click="changeDetailPage(sourceDetailPage + 1)">下一页</button></div>
    </div>
    <div v-else class="detail-pane records-pane"><div v-if="sourceDetailTasks.length" class="task-record-list"><article v-for="task in sourceDetailTasks" :key="task.task_id" class="task-record"><div><strong>{{ task.task_type }}</strong><small>{{ formatDateTime(task.created_at) }} · {{ task.trace_id }}</small></div><span class="status-pill" :class="statusTone(task.status)">{{ statusLabel(task.status) }} {{ task.progress }}%</span><p v-if="task.error_message" class="task-error">{{ task.error_message }}</p></article></div><div v-else class="detail-empty">暂无处理记录。系统此前没有记录的处理信息不会被补写。</div></div>
  </el-drawer>
</template>

<style>
 .analysis-page.interview { display:flex; flex-direction:column; overflow:hidden; padding-bottom:6px }
.interview .analysis-config-card { flex:1; min-height:0; display:flex; flex-direction:column; padding:0; border:none; margin:0; box-shadow:none }
.interview .analysis-tabs { flex:none; margin:0 0 12px; gap:10px }
.interview .analysis-tabs button { font-size:14px; padding:9px 19px; border-radius:8px }
.interview .analysis-tabs button.active { background:#09674f; color:white }
.interview .analysis-result-card { padding:6px 0; border:none; box-shadow:none; margin:0 }
.history-trigger { text-align:left; padding:11px 6px; color:#155844; font-size:15px; background:none; font-weight:600 }
.analysis-result-card,.analysis-history { min-width:0; overflow-wrap:anywhere; font-size:15px; line-height:1.7; }
.analysis-record,.interview-method { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:12px; padding:16px 0; font-size:14px; line-height:1.7; border-bottom:1px solid #dfebe5; }
.analysis-record > div:first-child { flex:1 1 320px; min-width:0; color:#587166; }
.analysis-record strong { color:#163e30; font-size:15px; }
.analysis-record p { margin:0; }
.analysis-record summary,.run-question summary,.result-evidence summary { cursor:pointer; }
.analysis-record .case-card-actions,.analysis-result-actions { display:flex; gap:8px; flex-wrap:wrap; }
.interview-method { justify-content:flex-start; padding:6px 0 12px; }
.interview-method select { padding:8px; border:1px solid #c8ddd2; border-radius:7px; color:#174e39; background:white; max-width:100%; }
.run-question { font-size:14px; color:#526d60; margin:12px 0; }
.analysis-result-actions { margin-top:18px; padding-top:16px; border-top:1px solid #dfebe5; }
</style>
