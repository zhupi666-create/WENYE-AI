<template>
  <div class="stat-workbench">
    <!-- 环境与数据准备 -->
    <div class="stat-panel">
      <div class="stat-panel-head">
        <h4>统计环境</h4>
        <span class="stat-env" :class="env?.ready ? 'ok' : 'bad'">
          {{ env ? (env.ready ? '已就绪' : '未就绪') : '检测中…' }}
          <template v-if="env?.versions?.python"> · Python {{ env.versions.python }}</template>
        </span>
      </div>
      <div v-if="env" class="stat-env-chips">
        <span v-for="(value, key) in envPackages" :key="key" class="stat-chip">{{ key }} {{ value }}</span>
        <span v-if="!env.ready" class="stat-chip warn">{{ env.message || '缺少独立统计环境' }}</span>
      </div>
      <p class="stat-hint">
        统计量全部由独立 Python 3.13 执行器计算并保存为 StatResult；模型只写解释，解释里的每个数字都要能在结果里对上，对不上整段作废。
      </p>

      <div class="stat-dataset-row">
        <span class="field-label">数据集版本</span>
        <el-select v-model="datasetId" placeholder="选择问卷数据集" class="stat-dataset-select" @change="loadDataset">
          <el-option
            v-for="dataset in datasets"
            :key="dataset.dataset_version_id"
            :label="`${dataset.file_name} · ${dataset.dictionary_status || '未配置数据字典'}`"
            :value="dataset.dataset_version_id"
          />
        </el-select>
        <button type="button" class="secondary-button" :disabled="!datasetId || loading" @click="loadDataset">刷新画像</button>
      </div>
      <p v-if="!datasets.length" class="stat-hint">当前项目还没有问卷数据集，请先在资料管理中上传 XLSX / CSV。</p>

      <template v-if="profile">
        <div class="stat-metrics">
          <div class="stat-metric"><small>记录</small><strong>{{ profile.quality?.rows ?? '—' }}</strong></div>
          <div class="stat-metric"><small>变量</small><strong>{{ variableList.length }}</strong></div>
          <div class="stat-metric"><small>重复行</small><strong>{{ profile.quality?.duplicate_rows ?? 0 }}</strong></div>
          <div class="stat-metric"><small>版本链</small><strong>{{ profile.version_chain?.length || 1 }}</strong></div>
        </div>

        <div class="stat-tabs">
          <button type="button" :class="{ active: dataTab === 'variables' }" @click="dataTab = 'variables'">变量与数据字典</button>
          <button type="button" :class="{ active: dataTab === 'cleaning' }" @click="dataTab = 'cleaning'">清洗与版本</button>
          <button type="button" :class="{ active: dataTab === 'scales' }" @click="dataTab = 'scales'">量表题项分组</button>
        </div>

        <div v-if="dataTab === 'variables'" class="stat-tab-body">
          <div class="stat-table-wrap">
            <table class="stat-table">
              <thead>
                <tr><th>变量</th><th>测量尺度</th><th>类型</th><th>缺失</th><th>异常值</th><th>取值示例</th></tr>
              </thead>
              <tbody>
                <tr v-for="variable in variableList" :key="variable.name">
                  <td><strong>{{ variable.name }}</strong><small v-if="variable.label"> · {{ variable.label }}</small></td>
                  <td>{{ measureLabel(variable.measure) }}</td>
                  <td>{{ kindLabel(variable.kind) }}</td>
                  <td :class="{ 'stat-warn': variable.missing }">{{ variable.missing ?? 0 }}</td>
                  <td :class="{ 'stat-warn': variable.outliers_iqr }">{{ variable.outliers_iqr ?? 0 }}</td>
                  <td class="stat-muted">{{ (variable.top_values || []).slice(0, 3).map((v) => `${v.label}(${v.count})`).join('，') || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="missingCodeColumns.length" class="stat-hint">
            检测到可能的缺失值编码：{{ missingCodeColumns.join('、') }}。是否替换由你在清洗规则里显式选择，系统不会自动抹掉。
          </p>
        </div>

        <div v-else-if="dataTab === 'cleaning'" class="stat-tab-body">
          <div class="stat-rule-list">
            <div v-for="(rule, index) in cleaningRules" :key="index" class="stat-rule-row">
              <el-select v-model="rule.type" class="stat-rule-type">
                <el-option v-for="item in cleanRuleOptions" :key="item.value" :label="item.label" :value="item.value" />
              </el-select>
              <el-select v-if="needsColumns(rule.type)" v-model="rule.columns" multiple collapse-tags placeholder="作用列" class="stat-rule-cols">
                <el-option v-for="variable in variableList" :key="variable.name" :label="variable.name" :value="variable.name" />
              </el-select>
              <template v-if="rule.type === 'reverse_score'">
                <el-select v-model="rule.items" multiple collapse-tags placeholder="反向计分题项" class="stat-rule-cols">
                  <el-option v-for="variable in variableList" :key="variable.name" :label="variable.name" :value="variable.name" />
                </el-select>
                <input v-model.number="rule.min" type="number" class="stat-num" placeholder="量表下限" />
                <input v-model.number="rule.max" type="number" class="stat-num" placeholder="量表上限" />
              </template>
              <template v-if="rule.type === 'winsorize'">
                <input v-model.number="rule.lower" type="number" step="0.01" class="stat-num" placeholder="下限分位" />
                <input v-model.number="rule.upper" type="number" step="0.01" class="stat-num" placeholder="上限分位" />
              </template>
              <button type="button" class="stat-mini" @click="cleaningRules.splice(index, 1)">移除</button>
            </div>
          </div>
          <div class="stat-actions">
            <button type="button" class="secondary-button" @click="addCleanRule">＋ 添加规则</button>
            <button type="button" class="primary-button" :disabled="busy || !cleaningRules.length" @click="applyCleaning">生成清洗后新版本</button>
            <span class="stat-hint">清洗只生成新版本，原始数据永远保留。</span>
          </div>
          <div v-if="profile.cleaning_rules?.length" class="stat-chain">
            <strong>本版本已应用的处理规则</strong>
            <div v-for="(rule, index) in profile.cleaning_rules" :key="index" class="stat-chain-row">
              <span>{{ index + 1 }}. {{ cleanRuleLabel(rule.type) }}</span>
              <small>{{ ruleSummary(rule) }}</small>
            </div>
          </div>
          <div v-if="profile.version_chain?.length" class="stat-chain">
            <strong>版本链</strong>
            <div v-for="(item, index) in profile.version_chain" :key="item.dataset_version_id" class="stat-chain-row">
              <span>{{ index + 1 }}. {{ item.dataset_version_id }}</span>
              <small>{{ item.rules }} 条规则{{ item.parent_dataset_version_id ? ' · 派生版本' : ' · 原始版本' }}</small>
            </div>
          </div>
        </div>

        <div v-else class="stat-tab-body">
          <p class="stat-hint">以下只是按题项命名给出的候选分组，不替研究者决定维度；确认后再用于信度与 EFA。</p>
          <div v-for="group in scaleGroups" :key="group.key" class="stat-scale-row">
            <div>
              <strong>{{ group.key }}</strong>
              <small>{{ group.items.join('、') }}</small>
            </div>
            <div class="stat-scale-actions">
              <button type="button" class="stat-mini" @click="addScaleStep('cronbach_alpha', group.items)">做信度分析</button>
              <button type="button" class="stat-mini" @click="addScaleStep('kmo_bartlett', group.items)">看 KMO</button>
              <button type="button" class="stat-mini" @click="addScaleStep('efa', group.items)">试 EFA</button>
            </div>
          </div>
          <p v-if="!scaleGroups.length" class="stat-hint">没有识别到成组的量表题项，可手动在分析步骤里选择。</p>
        </div>
      </template>
    </div>

    <!-- 分析计划 -->
    <div class="stat-panel">
      <div class="stat-panel-head">
        <h4>分析计划</h4>
        <span class="stat-hint">先出计划、看适用条件，再执行。</span>
      </div>
      <div class="stat-plan-meta">
        <label><span class="field-label">设计类型</span>
          <el-select v-model="config.design" size="small">
            <el-option label="验证性" value="confirmatory" />
            <el-option label="探索性" value="exploratory" />
          </el-select>
        </label>
        <label><span class="field-label">显著性水平 α</span>
          <input v-model.number="config.alpha" type="number" step="0.01" min="0.001" max="0.2" class="stat-num" />
        </label>
        <label><span class="field-label">分析单位</span>
          <input v-model="config.analysis_unit" class="stat-text" placeholder="如：每位受访者" />
        </label>
        <label><span class="field-label">估计目标</span>
          <input v-model="config.estimand" class="stat-text" placeholder="如：组间均值差" />
        </label>
        <label><span class="field-label">缺失处理</span>
          <el-select v-model="config.missing_policy" size="small">
            <el-option label="列表删除" value="listwise" />
            <el-option label="成对删除" value="pairwise" />
          </el-select>
        </label>
        <label><span class="field-label">多重比较族</span>
          <input v-model="config.multiplicity_family" class="stat-text" placeholder="如：三组两两比较" />
        </label>
      </div>

      <div class="stat-steps">
        <div v-for="(step, index) in steps" :key="step.step_id" class="stat-step">
          <div class="stat-step-head">
            <span class="stat-step-index">{{ index + 1 }}</span>
            <el-select v-model="step.method" class="stat-step-method" @change="resetStepParams(step)">
              <el-option v-for="item in methodOptions" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
            <input v-model="step.purpose" class="stat-text" placeholder="这一步要回答什么（可选）" />
            <button type="button" class="stat-mini" @click="steps.splice(index, 1)">移除</button>
          </div>
          <div class="stat-step-params">
            <template v-for="field in stepFields(step.method)" :key="field">
              <el-select
                v-if="isMultiField(field)"
                v-model="step.params[field]"
                multiple
                collapse-tags
                :placeholder="fieldLabel(field)"
                class="stat-field-multi"
              >
                <el-option v-for="variable in variableList" :key="variable.name" :label="variable.name" :value="variable.name" />
              </el-select>
              <el-select v-else-if="isSingleField(field)" v-model="step.params[field]" :placeholder="fieldLabel(field)" class="stat-field-single" clearable>
                <el-option v-for="variable in variableList" :key="variable.name" :label="variable.name" :value="variable.name" />
              </el-select>
              <el-select v-else-if="field === 'kind'" v-model="step.params.kind" class="stat-field-single">
                <el-option label="两组均值" value="two_means" />
                <el-option label="两个比例" value="two_proportions" />
                <el-option label="相关系数" value="correlation" />
              </el-select>
              <el-select v-else-if="field === 'adjust_method'" v-model="step.params.method" class="stat-field-single">
                <el-option label="Holm" value="holm" />
                <el-option label="Bonferroni" value="bonferroni" />
                <el-option label="Benjamini-Hochberg" value="fdr_bh" />
              </el-select>
              <input v-else-if="field === 'p_values'" v-model="step.params.__p_text" class="stat-text" placeholder="待校正的 p 值，逗号分隔" />
              <label v-else-if="field === 'welch'" class="stat-check">
                <input v-model="step.params.welch" type="checkbox" /> Welch 校正
              </label>
              <input v-else v-model.number="step.params[field]" type="number" step="0.01" class="stat-num" :placeholder="fieldLabel(field)" />
            </template>
          </div>
          <div v-if="planCheck(step.step_id)" class="stat-eligibility" :class="planCheck(step.step_id).eligible ? 'ok' : 'bad'">
            <span>{{ planCheck(step.step_id).eligible ? '适用条件通过' : '不满足执行条件' }}</span>
            <small v-if="planCheck(step.step_id).issues?.length">{{ planCheck(step.step_id).issues.join('；') }}</small>
          </div>
        </div>
      </div>

      <div class="stat-actions">
        <button type="button" class="secondary-button" @click="addStep">＋ 添加分析步骤</button>
        <button type="button" class="secondary-button" :disabled="busy || !datasetId" @click="makePlan">生成计划与条件检查</button>
      </div>

      <div v-if="plan" class="stat-plan-result">
        <div v-if="plan.warnings?.length" class="stat-callout warn">
          <strong>需要注意</strong>
          <p v-for="(item, index) in plan.warnings" :key="index">{{ item }}</p>
        </div>
        <div v-if="plan.notes?.length" class="stat-callout">
          <strong>方法学提醒</strong>
          <p v-for="(item, index) in plan.notes" :key="index">{{ item }}</p>
        </div>
        <small class="stat-muted">数据哈希 {{ (plan.data_hash || '').slice(0, 16) }}… · {{ plan.rows }} 条记录</small>
      </div>
    </div>

    <!-- 运行 -->
    <div class="stat-panel">
      <div class="stat-panel-head"><h4>执行分析</h4></div>
      <el-input v-model="researchQuestion" type="textarea" :rows="2" resize="none" placeholder="研究问题：这一步统计要回答什么？" />
      <div class="stat-actions">
        <label class="stat-check"><input v-model="withInterpretation" type="checkbox" /> 生成模型解释（数值会对账）</label>
        <button type="button" class="primary-button" :disabled="busy || !datasetId || !steps.length" @click="runAnalysis">
          {{ busy ? '计算中…' : '开始分析并保存' }}
        </button>
        <button v-if="busy && taskId" type="button" class="secondary-button" @click="cancelTask">取消任务</button>
      </div>
      <TaskProgress
        v-if="busy && taskId"
        title="统计分析"
        :percent="taskProgress"
        :phase="taskPhase"
        :hint="`任务 ${taskId}：可以离开本页，计算在后台继续，回来能看到历史记录。`"
      />
      <p v-if="errorMessage" class="stat-error">{{ errorMessage }}</p>
    </div>

    <!-- 结果 -->
    <div v-if="result" class="stat-panel">
      <div class="stat-panel-head">
        <h4>{{ result.output?.research_question || '分析结果' }}</h4>
        <span class="stat-status" :class="statusClass(result.review_status)">{{ reviewLabel(result.review_status) }}</span>
      </div>
      <div class="stat-env-chips">
        <span class="stat-chip">软件 {{ softwareSummary }}</span>
      </div>

      <div v-for="step in result.output?.steps || []" :key="step.step_id" class="stat-result-step">
        <div class="stat-result-head">
          <strong>{{ step.step_id }} · {{ step.label || step.method }}</strong>
          <span v-if="step.status === 'completed'" class="stat-chip ok">有效样本 {{ step.effective_n }} · {{ step.elapsed_seconds }}s</span>
          <span v-else class="stat-chip bad">{{ step.status === 'not_eligible' ? '未执行' : step.status }}</span>
        </div>
        <p v-if="step.status !== 'completed'" class="stat-hint">{{ (step.reasons || []).join('；') }}</p>
        <template v-else>
          <div class="stat-kv">
            <div v-for="row in stepNumbers(step)" :key="row.key" class="stat-kv-item">
              <small>{{ row.label }}</small><strong>{{ row.value }}</strong>
            </div>
          </div>
          <div v-if="step.effect_sizes?.length" class="stat-chip-line">
            <span class="field-label">效应量</span>
            <span v-for="item in step.effect_sizes" :key="item.name" class="stat-chip">{{ item.label || item.name }} = {{ formatNumber(item.value) }}</span>
          </div>
          <div v-if="diagnosticEntries(step).length" class="stat-chip-line">
            <span class="field-label">诊断</span>
            <span v-for="item in diagnosticEntries(step)" :key="item.key" class="stat-chip">{{ item.label }} {{ item.value }}</span>
          </div>
          <div v-if="step.cautions?.length" class="stat-callout warn">
            <p v-for="(item, index) in step.cautions" :key="index">{{ item }}</p>
          </div>
          <AnalysisMarkdown v-if="interpretationFor(step.step_id)" :text="interpretationFor(step.step_id)" />
        </template>
      </div>

      <div v-if="charts.length" class="stat-charts">
        <div v-for="chart in charts" :key="chart.title" class="stat-chart">
          <h5>{{ chart.title }}</h5>
          <div v-for="(label, index) in chart.labels" :key="label" class="stat-bar-row">
            <small :title="label">{{ label }}</small>
            <div class="stat-bar-track"><div class="stat-bar-fill" :style="{ width: barWidth(chart, index) }"></div></div>
            <b>{{ formatNumber(chart.values[index]) }}</b>
          </div>
          <small v-if="chart.note" class="stat-muted">{{ chart.note }}</small>
        </div>
      </div>

      <div v-if="result.output?.core_findings?.length" class="stat-findings">
        <h5>要点（由真实结果自动生成）</h5>
        <article v-for="(item, index) in result.output.core_findings" :key="index">
          <strong>{{ item.title }}</strong>
          <AnalysisMarkdown :text="item.detail" />
        </article>
      </div>

      <div v-if="interpretationState" class="stat-callout" :class="interpretationState.tone">
        <strong>{{ interpretationState.title }}</strong>
        <AnalysisMarkdown :text="interpretationState.detail" />
        <AnalysisMarkdown v-for="(issue, index) in interpretationState.issues || []" :key="index" :text="issue" />
      </div>

      <div v-if="result.output?.limitations?.length" class="stat-callout">
        <strong>限制</strong>
        <AnalysisMarkdown v-for="(item, index) in result.output.limitations" :key="index" :text="item" />
      </div>

      <div class="stat-actions">
        <button type="button" class="secondary-button" @click="review('ACCEPTED')">审核通过</button>
        <button type="button" class="secondary-button" @click="review('NEEDS_REVISION')">标记需修订</button>
        <button type="button" class="secondary-button" @click="review('REJECTED')">退回</button>
        <button type="button" class="secondary-button" @click="verify">复现校验</button>
        <button type="button" class="secondary-button" @click="exportReport">导出 Markdown</button>
      </div>
      <div v-if="verifyResult" class="stat-callout" :class="verifyResult.reproducible ? '' : 'warn'">
        <strong>{{ verifyResult.reproducible ? '复现校验通过：重算与原结果一致' : '复现校验未通过' }}</strong>
        <p v-for="(diff, index) in verifyResult.differences || []" :key="index" class="stat-issue">
          {{ diff.step_id }} {{ diff.field }}：原 {{ diff.old }} → 现 {{ diff.new }}
        </p>
        <p v-if="verifyResult.reason">{{ verifyResult.reason }}</p>
      </div>
    </div>

    <!-- 历史 -->
    <div class="stat-panel">
      <div class="stat-panel-head">
        <h4>历史分析</h4>
        <button type="button" class="stat-mini" @click="loadHistory">刷新</button>
      </div>
      <div v-if="history.length" class="stat-history">
        <article v-for="run in history" :key="run.analysis_run_id" class="stat-history-row">
          <div>
            <strong>{{ run.output?.research_question || '未填写研究问题' }}</strong>
            <small>{{ run.analysis_run_id }} · {{ run.method }} · {{ (run.created_at || '').slice(0, 19).replace('T', ' ') }}</small>
          </div>
          <span class="stat-status" :class="statusClass(run.review_status)">{{ reviewLabel(run.review_status) }}</span>
          <button type="button" class="stat-mini" @click="openRun(run)">查看</button>
        </article>
      </div>
      <p v-else class="stat-hint">当前项目还没有统计分析记录。</p>
    </div>
  </div>
</template>

<script setup>
import AnalysisMarkdown from './AnalysisMarkdown.vue'
import { computed, defineEmits, defineProps, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import TaskProgress from './ui/TaskProgress.vue'

const props = defineProps({
  projectId: { type: String, default: '' },
  datasets: { type: Array, default: () => [] },
  request: { type: Function, required: true },
  apiBase: { type: String, default: '' },
})
const emit = defineEmits(['message', 'datasets-changed'])

const env = ref(null)
const datasetId = ref('')
const profile = ref(null)
const scaleGroups = ref([])
const steps = ref([{ step_id: 's1', method: 'descriptive', purpose: '数据概览', params: { variables: [] } }])
const plan = ref(null)
const result = ref(null)
const history = ref([])
const verifyResult = ref(null)
const cleaningRules = ref([])
const researchQuestion = ref('')
const withInterpretation = ref(true)
const busy = ref(false)
const loading = ref(false)
const errorMessage = ref('')
const taskId = ref('')
const taskProgress = ref(0)
const taskPhase = ref('')
const dataTab = ref('variables')
const config = reactive({
  design: 'confirmatory',
  alpha: 0.05,
  analysis_unit: '',
  estimand: '',
  missing_policy: 'listwise',
  multiplicity_family: '',
})

const methodOptions = [
  { value: 'descriptive', label: '描述统计', fields: ['variables'] },
  { value: 'frequency', label: '频数分布', fields: ['variables'] },
  { value: 'crosstab', label: '交叉分析（卡方）', fields: ['row', 'col'] },
  { value: 'ttest_ind', label: '独立样本 t / Welch t', fields: ['group', 'outcome', 'welch'] },
  { value: 'ttest_paired', label: '配对样本 t', fields: ['var1', 'var2'] },
  { value: 'mannwhitney', label: 'Mann-Whitney U', fields: ['group', 'outcome'] },
  { value: 'wilcoxon', label: 'Wilcoxon 符号秩', fields: ['var1', 'var2'] },
  { value: 'kruskal', label: 'Kruskal-Wallis', fields: ['group', 'outcome'] },
  { value: 'anova', label: '单因素 ANOVA', fields: ['group', 'outcome'] },
  { value: 'welch_anova', label: 'Welch ANOVA', fields: ['group', 'outcome'] },
  { value: 'correlation', label: '相关分析', fields: ['variables'] },
  { value: 'linear_regression', label: '线性回归', fields: ['outcome', 'predictors', 'categorical'] },
  { value: 'logistic_regression', label: 'Logistic 回归', fields: ['outcome', 'predictors', 'categorical'] },
  { value: 'cronbach_alpha', label: "Cronbach's α", fields: ['items', 'reverse_items'] },
  { value: 'kmo_bartlett', label: 'KMO 与 Bartlett', fields: ['items'] },
  { value: 'efa', label: '探索性因子分析', fields: ['items', 'n_factors'] },
  { value: 'sample_size', label: '样本量计算', fields: ['kind', 'effect_size', 'r', 'p1', 'p2'] },
  { value: 'adjust_pvalues', label: '多重比较校正', fields: ['p_values', 'adjust_method'] },
]

const MULTI_FIELDS = ['variables', 'items', 'reverse_items', 'predictors', 'categorical']
const SINGLE_FIELDS = ['group', 'outcome', 'row', 'col', 'var1', 'var2']
const FIELD_LABELS = {
  variables: '变量（可多选）',
  items: '题项（可多选）',
  reverse_items: '反向计分题项',
  predictors: '自变量（可多选）',
  categorical: '按类别处理的自变量',
  group: '分组变量',
  outcome: '因变量',
  row: '行变量',
  col: '列变量',
  var1: '变量 1',
  var2: '变量 2',
  n_factors: '因子数（留空按 λ>1）',
  effect_size: '效应量 Cohen d',
  r: '相关系数 r',
  p1: '比例 1',
  p2: '比例 2',
}

const cleanRuleOptions = [
  { value: 'missing_code_to_nan', label: '缺失编码转空值' },
  { value: 'drop_duplicates', label: '删除重复行' },
  { value: 'drop_missing_on', label: '按列删除缺失' },
  { value: 'impute_mean', label: '均值填补' },
  { value: 'impute_median', label: '中位数填补' },
  { value: 'winsorize', label: '缩尾处理' },
  { value: 'reverse_score', label: '反向计分' },
  { value: 'rename_variable', label: '重命名变量' },
  { value: 'set_variable_type', label: '设定变量类型' },
]

const variableList = computed(() => {
  const variables = profile.value?.variable_schema?.variables || {}
  return Object.entries(variables).map(([name, item]) => ({ name, ...item }))
})
const envPackages = computed(() => {
  const versions = env.value?.versions || {}
  return Object.fromEntries(Object.entries(versions).filter(([key]) => key !== 'python'))
})
const softwareSummary = computed(() => {
  const versions = result.value?.output?.software_versions || {}
  return Object.entries(versions).map(([key, value]) => `${key} ${value}`).join(' · ') || '—'
})

const missingCodeColumns = computed(() => Object.keys(profile.value?.quality?.missing_code_candidates || {}))
const charts = computed(() => {
  const output = result.value?.output || {}
  const items = []
  for (const step of output.steps || []) {
    if (step.status !== 'completed') continue
    const payload = step.result?.result || {}
    if (['ttest_ind', 'anova', 'welch_anova', 'kruskal'].includes(step.method) && payload.group_stats) {
      items.push({
        title: `${step.label}：各组均值`,
        labels: payload.group_stats.map((g) => `${g.label}（n=${g.n}）`),
        values: payload.group_stats.map((g) => g.mean ?? 0),
        note: `均值比较；${payload.test || ''} p=${formatNumber(payload.p_value)}`,
      })
    } else if (step.method === 'descriptive' && payload.variables) {
      const entries = Object.entries(payload.variables)
      items.push({
        title: '变量均值',
        labels: entries.map(([name]) => name),
        values: entries.map(([, item]) => item.mean ?? 0),
        note: '仅连续变量有均值；分类变量请看频数。',
      })
    } else if (step.method === 'frequency' && payload.variables) {
      const [name, block] = Object.entries(payload.variables)[0] || []
      if (name && block?.categories) {
        items.push({
          title: `${name} 频数分布`,
          labels: block.categories.map((c) => c.label),
          values: block.categories.map((c) => c.count),
          note: '计数口径为有效样本。',
        })
      }
    }
  }
  return items
})

const interpretationState = computed(() => {
  const interpretation = result.value?.output?.interpretation
  if (!interpretation) return null
  if (interpretation.status === 'completed') {
    return {
      tone: '',
      title: '模型解释（数值已逐项对账）',
      detail: interpretation.content?.summary || '',
      issues: interpretation.content?.conclusion_limits || [],
    }
  }
  if (interpretation.status === 'failed') {
    return {
      tone: 'warn',
      title: '解释已作废',
      detail: interpretation.message || interpretation.code,
      issues: interpretation.issues || [],
    }
  }
  return { tone: '', title: '未生成文字解释', detail: interpretation.message || '未请求或未配置模型；统计表照常可用。', issues: [] }
})

function measureLabel(value) {
  return { scale: '等距/比率', ordinal: '顺序', nominal: '名义', unknown: '待确认' }[value] || value || '—'
}
function kindLabel(value) {
  return { identifier: '标识', continuous: '连续', binary: '二分', likert: '量表', coded_category: '编码类别', categorical: '分类' }[value] || value || '—'
}
function reviewLabel(value) {
  return { PENDING: '待审核', ACCEPTED: '已通过', REJECTED: '已退回', NEEDS_REVISION: '需修订' }[value] || value || '待审核'
}
function statusClass(value) {
  return { ACCEPTED: 'ok', NEEDS_REVISION: 'warn', REJECTED: 'bad', PENDING: 'pending' }[value] || 'pending'
}
function stepFields(method) {
  return methodOptions.find((item) => item.value === method)?.fields || []
}
function isMultiField(field) {
  return MULTI_FIELDS.includes(field)
}
function isSingleField(field) {
  return SINGLE_FIELDS.includes(field)
}
function fieldLabel(field) {
  return FIELD_LABELS[field] || field
}
function needsColumns(type) {
  return ['missing_code_to_nan', 'drop_missing_on', 'impute_mean', 'impute_median', 'winsorize'].includes(type)
}
function cleanRuleLabel(type) {
  return cleanRuleOptions.find((item) => item.value === type)?.label || type
}
function ruleSummary(rule) {
  const parts = []
  if (rule.columns?.length) parts.push(`列：${rule.columns.join('、')}`)
  if (rule.items?.length) parts.push(`题项：${rule.items.join('、')}`)
  if (rule.dropped_rows) parts.push(`删除 ${rule.dropped_rows} 行`)
  if (rule.replaced_cells) parts.push(`替换 ${rule.replaced_cells} 个单元格`)
  if (rule.rows_after !== undefined) parts.push(`处理后 ${rule.rows_after} 行`)
  return parts.join(' · ') || '—'
}
function planCheck(stepId) {
  return (plan.value?.eligibility || []).find((item) => item.step_id === stepId)
}

function formatNumber(value) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (Number.isNaN(number)) return String(value)
  if (Number.isInteger(number)) return String(number)
  if (Math.abs(number) >= 1000) return number.toFixed(2)
  if (Math.abs(number) < 0.0001 && number !== 0) return number.toExponential(2)
  return number.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')
}
function barWidth(chart, index) {
  const max = Math.max(...chart.values.map((v) => Math.abs(Number(v) || 0)), 1)
  const value = Math.abs(Number(chart.values[index]) || 0)
  return `${Math.max(2, (value / max) * 100)}%`
}
function stepNumbers(step) {
  const payload = step.result?.result || {}
  const labelMap = {
    statistic: '统计量',
    df: '自由度',
    p_value: 'p 值',
    mean_difference: '均值差',
    chi2: 'χ²',
    cramers_v: "Cramér's V",
    alpha: "Cronbach's α",
    kmo: 'KMO',
    r2: 'R²',
    adj_r2: '调整 R²',
    auc: 'AUC',
    f: 'F',
    eta_squared: 'η²',
    effective_n: '有效样本',
    n: '样本量',
    df_between: '组间 df',
    df_within: '组内 df',
    bartlett_chi2: 'Bartlett χ²',
    n_factors: '因子数',
  }
  const rows = []
  for (const [key, label] of Object.entries(labelMap)) {
    if (payload[key] === undefined || payload[key] === null) continue
    rows.push({ key, label, value: formatNumber(payload[key]) })
  }
  if (payload.ci95_difference) {
    rows.push({ key: 'ci', label: '均值差 95%CI', value: `[${formatNumber(payload.ci95_difference[0])}, ${formatNumber(payload.ci95_difference[1])}]` })
  }
  return rows
}
function diagnosticEntries(step) {
  const diagnostics = step.diagnostics || {}
  const labelMap = { levene_p: 'Levene p', breusch_pagan_p: 'Breusch-Pagan p', durbin_watson: 'Durbin-Watson', shapiro_p: 'Shapiro p', max_cooks_distance: "最大 Cook's D", condition_number: '条件数', auc: 'AUC', hosmer_lemeshow_p: 'H-L p' }
  const rows = []
  for (const [key, label] of Object.entries(labelMap)) {
    if (diagnostics[key] === undefined || diagnostics[key] === null) continue
    rows.push({ key, label, value: formatNumber(diagnostics[key]) })
  }
  if (diagnostics.note) rows.push({ key: 'note', label: '说明', value: diagnostics.note })
  return rows
}
function interpretationFor(stepId) {
  const content = result.value?.output?.interpretation?.content
  if (!content) return ''
  const item = (content.step_interpretations || []).find((entry) => entry.step_id === stepId)
  if (!item) return ''
  return `${item.interpretation}${item.caution ? `（注意：${item.caution}）` : ''}`
}

function addCleanRule() {
  cleaningRules.value.push({ type: 'drop_duplicates', columns: [], items: [], lower: 0.01, upper: 0.99 })
}
function addStep() {
  const index = steps.value.length + 1
  steps.value.push({ step_id: `s${index}`, method: 'descriptive', purpose: '', params: { variables: [] } })
}
function resetStepParams(step) {
  const params = {}
  for (const field of stepFields(step.method)) {
    if (MULTI_FIELDS.includes(field)) params[field] = []
    else if (field === 'welch') params[field] = true
    else if (field === 'kind') params[field] = 'two_means'
    else if (field === 'adjust_method') params.method = 'holm'
    else if (field === 'p_values') params.__p_text = ''
    else if (['effect_size', 'r', 'p1', 'p2', 'n_factors'].includes(field)) params[field] = null
  }
  step.params = params
}
function addScaleStep(method, items) {
  const index = steps.value.length + 1
  steps.value.push({ step_id: `s${index}`, method, purpose: '量表信度/结构', params: { items: [...items] } })
  ElMessage.success(`已加入${methodOptions.find((item) => item.value === method)?.label}步骤`)
}

async function fetchEnvironment() {
  try {
    env.value = await props.request('/statistics/environment')
  } catch (error) {
    env.value = { ready: false, message: error.message }
  }
}

async function loadDataset() {
  if (!props.projectId || !datasetId.value) return
  loading.value = true
  try {
    profile.value = await props.request(`/projects/${props.projectId}/datasets/${datasetId.value}/profile`)
    const groups = await props.request(`/projects/${props.projectId}/datasets/${datasetId.value}/scale-groups`)
    scaleGroups.value = groups.groups || []
    plan.value = null
  } catch (error) {
    errorMessage.value = error.message
    ElMessage.error('读取数据集画像失败：' + error.message)
  } finally {
    loading.value = false
  }
}

async function applyCleaning() {
  if (!cleaningRules.value.length) return
  busy.value = true
  errorMessage.value = ''
  try {
    const payload = {
      rules: cleaningRules.value.map((rule) => {
        const out = { type: rule.type, columns: rule.columns || [], items: rule.items || [], note: rule.note || '' }
        if (rule.type === 'reverse_score') {
          out.min = rule.min
          out.max = rule.max
        }
        if (rule.type === 'winsorize') {
          out.lower = rule.lower
          out.upper = rule.upper
        }
        return out
      }),
      note: '界面清洗',
    }
    const created = await props.request(`/projects/${props.projectId}/datasets/${datasetId.value}/clean`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    ElMessage.success('已生成清洗后的新版本，原始数据未改动')
    emit('datasets-changed')
    datasetId.value = created.dataset_version_id
    cleaningRules.value = []
    await loadDataset()
  } catch (error) {
    errorMessage.value = error.message
    ElMessage.error('清洗失败：' + error.message)
  } finally {
    busy.value = false
  }
}

function buildStepPayload() {
  return steps.value.map((step) => {
    const params = { ...step.params }
    if (params.__p_text !== undefined) {
      params.p_values = String(params.__p_text || '')
        .split(/[,，\s]+/)
        .filter(Boolean)
        .map(Number)
        .filter((value) => !Number.isNaN(value))
      delete params.__p_text
    }
    for (const key of Object.keys(params)) {
      if (params[key] === null || params[key] === '') delete params[key]
      if (Array.isArray(params[key]) && !params[key].length) delete params[key]
    }
    return { step_id: step.step_id, method: step.method, purpose: step.purpose || '', params }
  })
}

function planPayload() {
  return {
    dataset_version_id: datasetId.value,
    design: config.design,
    alpha: Number(config.alpha) || 0.05,
    analysis_unit: config.analysis_unit,
    estimand: config.estimand,
    missing_policy: config.missing_policy,
    multiplicity_family: config.multiplicity_family,
    steps: buildStepPayload(),
  }
}

async function makePlan() {
  busy.value = true
  errorMessage.value = ''
  try {
    plan.value = await props.request(`/projects/${props.projectId}/statistics/plan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(planPayload()),
    })
    const failed = (plan.value.eligibility || []).filter((item) => !item.eligible)
    if (failed.length) ElMessage.warning(`${failed.length} 个步骤不满足适用条件，执行时会被跳过并写明原因`)
    else ElMessage.success('计划已生成，所有步骤通过适用条件检查')
  } catch (error) {
    errorMessage.value = error.message
    ElMessage.error('生成计划失败：' + error.message)
  } finally {
    busy.value = false
  }
}

async function pollTask(id, timeoutMs = 15 * 60 * 1000) {
  const started = Date.now()
  let consecutiveErrors = 0
  while (Date.now() - started < timeoutMs) {
    let task
    try {
      task = await props.request(`/tasks/${id}`)
      consecutiveErrors = 0
    } catch (error) {
      // 轮询期间的偶发失败（网关抖动、数据库瞬时锁）不该让一次已经提交、
      // 正在后台跑的计算白跑：连续失败到 5 次才放弃，单次失败歇一下再问。
      consecutiveErrors += 1
      if (consecutiveErrors >= 5) throw error
      await new Promise((resolve) => setTimeout(resolve, 2000))
      continue
    }
    taskProgress.value = task.progress || 0
    taskPhase.value = task.phase || ''
    if (['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(task.status)) return task
    await new Promise((resolve) => setTimeout(resolve, 1500))
  }
  throw new Error('任务长时间未结束，已停止等待；可稍后在历史记录里查看')
}

async function runAnalysis() {
  if (!researchQuestion.value.trim()) {
    ElMessage.warning('请先写清这一步要回答的研究问题')
    return
  }
  busy.value = true
  errorMessage.value = ''
  verifyResult.value = null
  try {
    // 统计计算 + 模型解释可能跑几十秒，提交后立刻拿 task_id，再轮询进度。
    const submitted = await props.request(`/projects/${props.projectId}/statistics/run`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...planPayload(),
        research_question: researchQuestion.value.trim(),
        with_interpretation: withInterpretation.value,
        async_mode: true,
      }),
    })
    taskId.value = submitted.task_id
    taskProgress.value = submitted.progress || 0
    taskPhase.value = submitted.phase || 'queued'
    const finished = await pollTask(submitted.task_id)
    if (finished.status === 'CANCELLED') {
      ElMessage.info('任务已取消，结果未保存')
      return
    }
    if (finished.status !== 'SUCCEEDED') {
      throw new Error(finished.error_message || `任务结束状态：${finished.status}`)
    }
    result.value = await props.request(`/statistics/runs/${finished.result_id}`)
    await loadHistory()
    ElMessage.success('分析完成并已保存')
  } catch (error) {
    errorMessage.value = error.message
    ElMessage.error('分析失败：' + error.message)
  } finally {
    busy.value = false
    taskId.value = ''
    taskProgress.value = 0
    taskPhase.value = ''
  }
}

async function cancelTask() {
  if (!taskId.value) return
  try {
    await props.request(`/tasks/${taskId.value}/cancel`, { method: 'POST' })
    ElMessage.info('已发出取消请求，正在停止后续步骤')
  } catch (error) {
    ElMessage.error('取消失败：' + error.message)
  }
}

async function review(decision) {
  if (!result.value) return
  try {
    result.value = await props.request(`/statistics/runs/${result.value.analysis_run_id}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, note: '界面人工审核' }),
    })
    await loadHistory()
    ElMessage.success('审核状态已更新')
  } catch (error) {
    ElMessage.error('审核失败：' + error.message)
  }
}

async function verify() {
  if (!result.value) return
  try {
    verifyResult.value = await props.request(`/statistics/runs/${result.value.analysis_run_id}/verify`, { method: 'POST' })
  } catch (error) {
    ElMessage.error('复现校验失败：' + error.message)
  }
}

async function exportReport() {
  if (!result.value) return
  const base = props.apiBase || `${window.location.origin}/api/v1`
  try {
    const response = await fetch(`${base}/statistics/runs/${result.value.analysis_run_id}/export`, { credentials: 'include' })
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.detail?.message || body.detail || response.statusText)
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `统计分析_${result.value.analysis_run_id}.md`
    link.click()
    URL.revokeObjectURL(url)
  } catch (error) {
    ElMessage.error('导出失败：' + error.message)
  }
}

async function loadHistory() {
  if (!props.projectId) return
  try {
    history.value = await props.request(`/projects/${props.projectId}/statistics/runs`)
  } catch (error) {
    history.value = []
  }
}

function openRun(run) {
  result.value = run
  verifyResult.value = null
  researchQuestion.value = run.output?.research_question || researchQuestion.value
}

onMounted(async () => {
  await fetchEnvironment()
  if (props.datasets?.length) {
    datasetId.value = props.datasets[0].dataset_version_id
    await loadDataset()
  }
  await loadHistory()
})

watch(
  () => props.datasets,
  (list) => {
    if (!list?.length) return
    if (!datasetId.value || !list.some((item) => item.dataset_version_id === datasetId.value)) {
      datasetId.value = list[0].dataset_version_id
      loadDataset()
    }
  },
  { deep: true }
)

defineExpose({ loadDataset })
</script>

<style scoped>
.stat-workbench { display: flex; flex-direction: column; gap: 14px; }
.stat-panel { padding: 16px; background: #fff; border: 1px solid #e2ece8; border-radius: 12px; }
.stat-panel-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; }
.stat-panel-head h4 { margin: 0; color: var(--brand-deep, #193f3b); font-size: 14px; }
.stat-env { font-size: 12px; color: #5c7a72; }
.stat-env.ok { color: var(--brand, #246b63); font-weight: 600; }
.stat-env.bad { color: #b3261e; font-weight: 600; }
.stat-env-chips, .stat-chip-line { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 8px; }
.stat-chip { padding: 2px 8px; color: #3f635b; background: #eef6f3; border: 1px solid #dceae5; border-radius: 10px; font-size: 11px; }
.stat-chip.ok { color: #1d5952; background: #e2f1ec; }
.stat-chip.bad { color: #a3231c; background: #fdeceb; border-color: #f7d4d1; }
.stat-chip.warn { color: #8a5a00; background: #fdf3e2; border-color: #f5e3c2; }
.stat-hint { margin: 6px 0 0; color: #6b8580; font-size: 12px; line-height: 1.6; }
.stat-dataset-row { display: flex; align-items: center; gap: 8px; margin: 10px 0; }
.stat-dataset-select { min-width: 300px; }
.stat-metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 10px 0; }
.stat-metric { padding: 8px 10px; background: #f5faf8; border: 1px solid #e4efeb; border-radius: 8px; }
.stat-metric small { display: block; color: #6b8580; font-size: 11px; }
.stat-metric strong { color: var(--brand-deep, #193f3b); font-size: 16px; }
.stat-tabs { display: flex; gap: 6px; margin: 12px 0 10px; }
.stat-tabs button { padding: 5px 12px; color: #4d6b64; background: #f2f8f6; border: 1px solid #e0ece8; border-radius: 8px; font-size: 12px; cursor: pointer; }
.stat-tabs button.active { color: #fff; background: var(--brand, #246b63); border-color: var(--brand, #246b63); }
.stat-table-wrap { max-height: 340px; overflow: auto; }
.stat-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.stat-table th { position: sticky; top: 0; padding: 7px 8px; color: #4d6b64; background: #f4faf8; border-bottom: 1px solid #e2ece8; text-align: left; font-weight: 600; }
.stat-table td { padding: 6px 8px; border-bottom: 1px solid #f0f5f3; color: #35514b; }
.stat-table small { color: #7d958f; }
.stat-warn { color: #a3231c; font-weight: 600; }
.stat-muted { color: #7d958f; }
.stat-rule-list { display: flex; flex-direction: column; gap: 8px; }
.stat-rule-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px; background: #f7fbf9; border: 1px solid #e6f0ec; border-radius: 8px; }
.stat-rule-type { width: 150px; }
.stat-rule-cols { min-width: 200px; }
.stat-num { width: 92px; padding: 5px 8px; border: 1px solid #d7e5e0; border-radius: 6px; font-size: 12px; }
.stat-text { flex: 1; min-width: 140px; padding: 5px 8px; border: 1px solid #d7e5e0; border-radius: 6px; font-size: 12px; }
.stat-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 12px; }
.stat-check { display: inline-flex; align-items: center; gap: 5px; color: #4d6b64; font-size: 12px; }
.stat-mini { padding: 3px 9px; color: var(--brand, #246b63); background: #eef6f3; border: 1px solid #dceae5; border-radius: 6px; font-size: 11px; cursor: pointer; }
.stat-mini:hover { background: #e2f1ec; }
.stat-chain { margin-top: 12px; font-size: 12px; color: #4d6b64; }
.stat-chain-row { display: flex; justify-content: space-between; padding: 4px 0; border-bottom: 1px dashed #eaf2ef; }
.stat-scale-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 10px; border: 1px solid #e6f0ec; border-radius: 8px; margin-bottom: 8px; }
.stat-scale-row small { display: block; color: #7d958f; font-size: 11px; }
.stat-scale-actions { display: flex; gap: 6px; }
.stat-plan-meta { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.stat-plan-meta label { display: flex; flex-direction: column; gap: 4px; }
.stat-steps { display: flex; flex-direction: column; gap: 10px; margin-top: 14px; }
.stat-step { padding: 10px; background: #f7fbf9; border: 1px solid #e6f0ec; border-radius: 10px; }
.stat-step-head { display: flex; align-items: center; gap: 8px; }
.stat-step-index { display: grid; place-items: center; width: 22px; height: 22px; color: #fff; background: var(--brand, #246b63); border-radius: 50%; font-size: 11px; font-weight: 700; }
.stat-step-method { width: 200px; }
.stat-step-params { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.stat-field-multi { min-width: 240px; flex: 1; }
.stat-field-single { width: 170px; }
.stat-eligibility { display: flex; flex-direction: column; gap: 2px; margin-top: 8px; padding: 6px 9px; border-radius: 8px; font-size: 11px; }
.stat-eligibility.ok { color: #1d5952; background: #e8f4ef; }
.stat-eligibility.bad { color: #a3231c; background: #fdeceb; }
.stat-plan-result { margin-top: 12px; }
.stat-callout { margin-top: 10px; padding: 10px 12px; background: #f4faf8; border: 1px solid #e4efeb; border-radius: 8px; font-size: 12px; color: #40605a; }
.stat-callout.warn { background: #fdf7ea; border-color: #f3e4c4; color: #7d5606; }
.stat-callout strong { display: block; margin-bottom: 4px; }
.stat-callout p { margin: 3px 0; line-height: 1.6; }
.stat-error { margin: 8px 0 0; color: #a3231c; font-size: 12px; }
.stat-status { padding: 2px 9px; border-radius: 10px; font-size: 11px; }
.stat-status.ok { color: #1d5952; background: #e2f1ec; }
.stat-status.warn { color: #8a5a00; background: #fdf3e2; }
.stat-status.bad { color: #a3231c; background: #fdeceb; }
.stat-status.pending { color: #5c7a72; background: #eef3f1; }
.stat-result-step { padding: 12px; margin-top: 10px; background: #f7fbf9; border: 1px solid #e6f0ec; border-radius: 10px; }
.stat-result-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.stat-result-head strong { color: var(--brand-deep, #193f3b); font-size: 13px; }
.stat-kv { display: grid; grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 8px; margin: 10px 0 8px; }
.stat-kv-item { padding: 6px 8px; background: #fff; border: 1px solid #e8f1ee; border-radius: 7px; }
.stat-kv-item small { display: block; color: #7d958f; font-size: 10px; }
.stat-kv-item strong { color: #2d4a44; font-size: 13px; }
.stat-interpretation { margin: 8px 0 0; color: #34514b; font-size: 12px; line-height: 1.7; }
.stat-issue { color: #a3231c; }
.stat-charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; margin-top: 12px; }
.stat-chart { padding: 10px 12px; background: #fff; border: 1px solid #e6f0ec; border-radius: 10px; }
.stat-chart h5 { margin: 0 0 8px; color: var(--brand-deep, #193f3b); font-size: 12px; }
.stat-bar-row { display: grid; grid-template-columns: 90px 1fr 58px; align-items: center; gap: 6px; margin-bottom: 5px; font-size: 11px; }
.stat-bar-row small { overflow: hidden; color: #5c7a72; text-overflow: ellipsis; white-space: nowrap; }
.stat-bar-track { height: 8px; background: #eef5f2; border-radius: 5px; overflow: hidden; }
.stat-bar-fill { height: 100%; background: linear-gradient(90deg, var(--brand, #246b63), #58a08f); border-radius: 5px; }
.stat-bar-row b { color: #35514b; text-align: right; font-weight: 600; }
.stat-findings { margin-top: 12px; }
.stat-findings h5 { margin: 0 0 6px; color: var(--brand-deep, #193f3b); font-size: 12px; }
.stat-findings article { padding: 8px 10px; margin-bottom: 6px; background: #fff; border: 1px solid #e8f1ee; border-radius: 8px; }
.stat-findings strong { font-size: 12px; color: #2d4a44; }
.stat-findings p { margin: 3px 0 0; color: #4d6b64; font-size: 12px; }
.stat-history { display: flex; flex-direction: column; gap: 6px; }
.stat-history-row { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border: 1px solid #e8f1ee; border-radius: 8px; }
.stat-history-row div { flex: 1; }
.stat-history-row strong { display: block; color: #2d4a44; font-size: 12px; }
.stat-history-row small { color: #7d958f; font-size: 11px; }
</style>
