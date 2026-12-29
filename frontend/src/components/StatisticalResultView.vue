<script setup>
import { computed } from 'vue'
import AnalysisResultPanel from './AnalysisResultPanel.vue'
import AnalysisMarkdown from './AnalysisMarkdown.vue'

const props = defineProps({
  run: Object,
  busy: Boolean,
  title: { type: String, default: '问卷统计分析' },
  review: { type: String, default: '' },
  method: { type: String, default: '' },
})
const emit = defineEmits(['review', 'report', 'export', 'delete', 'followup'])

const output = computed(() => props.run?.output || {})
const plan = computed(() => output.value.plan || {})
const steps = computed(() => output.value.steps || [])
const findings = computed(() => output.value.core_findings || [])
const interpretation = computed(() => output.value.interpretation || {})
const extraTables = computed(() => output.value.tables || [])
const evidence = computed(() => output.value.views || output.value.evidence || [])
const isReport = computed(() => output.value.data_basis === 'aggregated_report' || !steps.value.length)
const answered = computed(() => steps.value.filter((step) => step.status === 'completed'))
const unavailable = computed(() => steps.value.filter((step) => step.status !== 'completed'))

const scopeChips = computed(() => {
  const chips = []
  if (output.value.rows) chips.push(`记录 ${output.value.rows} 条`)
  if (output.value.dataset_version_id) chips.push(`数据集 ${output.value.dataset_version_id}`)
  if (output.value.data_hash) chips.push(`数据哈希 ${String(output.value.data_hash).slice(0, 12)}…`)
  if (plan.value.missing_policy) chips.push(`缺失处理 ${missingLabel(plan.value.missing_policy)}`)
  if (plan.value.alpha) chips.push(`α = ${plan.value.alpha}`)
  if (isReport.value) chips.push('已有汇总结果 · 非原始数据')
  return chips
})

function missingLabel(value) {
  return { listwise: '列表删除', pairwise: '成对删除', exclude_flagged: '剔除标记值' }[value] || value
}

function purposeOf(step) {
  const planned = (plan.value.steps || []).find((item) => item.step_id === step.step_id)
  return step.purpose || planned?.purpose || '—'
}

function num(value) {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value !== 'number') return String(value)
  if (!Number.isFinite(value)) return '—'
  if (Number.isInteger(value)) return String(value)
  return Math.abs(value) < 0.001 ? value.toExponential(2) : String(Number(value.toFixed(4)))
}

function percent(value) {
  if (value === null || value === undefined || typeof value !== 'number') return '—'
  return `${Number(value.toFixed(2))}%`
}

const STAT_LABELS = {
  test: '检验方法', statistic: '统计量', p_value: 'p 值', rank_biserial: '秩二列相关',
  chi2: 'χ²', df: '自由度', cramers_v: 'Cramér\'s V', effective_n: '有效 n', expected_low_ratio: '期望频数<5 比例',
  fisher_p: 'Fisher 精确 p', alpha: 'α', k_items: '题项数', n: '样本量', groups: '分组',
  median: '中位数', medians: '各组中位数', n_per_group: '各组样本', mean_difference: '均值差',
  ci95_difference: '均值差 95% CI', df_between: '组间自由度', df_within: '组内自由度',
  eta_squared: 'η²', epsilon_squared: 'ε²', cohens_d: 'Cohen\'s d', hedges_g: 'Hedges\' g',
  kmo: 'KMO', bartlett_chi2: 'Bartlett χ²', n_factors: '因子数', cumulative_variance_ratio: '累计解释方差',
  r2: 'R²', mcfadden_r2: 'McFadden R²', f: 'F', f_p_value: 'F 检验 p 值', df_model: '模型自由度',
  df_resid: '残差自由度', auc: 'AUC', events: '事件数', pseudo_r2: '伪 R²',
  valid_n: '有效 n', missing: '缺失', mean: '均值', sd: '标准差',
}
function labelFor(key) {
  return STAT_LABELS[key] || key
}

function tableFor(step) {
  const result = step.result?.result || {}
  if (result.variables) {
    const numeric = Object.values(result.variables).some((item) => item.mean !== undefined && item.mean !== null)
    if (numeric) {
      return {
        headers: ['变量', '均值', 'SD', '中位数', '有效 n', '缺失'],
        rows: Object.entries(result.variables).map(([name, item]) => [
          name, num(item.mean), num(item.sd), num(item.median), num(item.valid_n), num(item.missing),
        ]),
      }
    }
    const rows = []
    Object.entries(result.variables).forEach(([name, item]) => {
      ;(item.categories || item.frequencies || []).forEach((bucket) => {
        rows.push([name, bucket.label, num(bucket.count), percent(bucket.percent)])
      })
    })
    return { headers: ['变量', '取值', '频数', '占比'], rows }
  }
  if (result.pairs) {
    return {
      headers: ['变量 1', '变量 2', 'r', 'p', 'n'],
      rows: result.pairs.map((pair) => [pair.var1, pair.var2, num(pair.r), num(pair.p_value), num(pair.n)]),
    }
  }
  if (result.coefficients) {
    return {
      headers: ['项', '系数', '标准误', 't', 'p'],
      rows: result.coefficients.map((row) => [row.term, num(row.coef), num(row.std_error), num(row.t), num(row.p_value)]),
    }
  }
  if (result.items) {
    return {
      headers: ['题项', '删除后 α', '题项-总分相关'],
      rows: result.items.map((row) => [row.item, num(row.alpha_if_deleted), num(row.item_total_correlation)]),
    }
  }
  const rows = Object.entries(result)
    .filter(([, value]) => value === null || Array.isArray(value) || ['string', 'number', 'boolean'].includes(typeof value))
    .filter(([key]) => key !== 'pairs' && key !== 'coefficients' && key !== 'items')
    .map(([key, value]) => [
      labelFor(key),
      Array.isArray(value) ? value.map((item) => num(item)).join(' / ') : num(value),
    ])
  return rows.length ? { headers: ['统计量', '数值'], rows } : null
}

function chartFor(step) {
  const result = step.result?.result || {}
  const title = purposeOf(step) !== '—' ? `${step.step_id} · ${purposeOf(step)}` : (step.label || step.method)
  if (result.variables) {
    const first = Object.entries(result.variables)[0]
    if (!first) return null
    const [name, item] = first
    const buckets = item.categories || item.frequencies
    if (buckets?.length) {
      return { key: `${step.step_id}-${name}`, title: `${title}（${name}）`, unit: '人', values: buckets.map((b) => Number(b.count) || 0), labels: buckets.map((b) => b.label) }
    }
    return null
  }
  if (result.median?.length && result.groups?.length) {
    return { key: `${step.step_id}-median`, title, unit: '', values: result.median.map(Number), labels: result.groups }
  }
  return null
}

const charts = computed(() => steps.value.map((step) => chartFor(step)).filter(Boolean))
const maxOf = (chart) => Math.max(...(chart.values || [0]), 0) || 1
</script>

<template>
  <AnalysisResultPanel :title="title" :method="method || run?.method || '统计分析'" :review="review"
    :question="output.research_question">
    <div v-if="scopeChips.length" class="dataset-summary"><span v-for="chip in scopeChips" :key="chip">{{ chip }}</span></div>

    <div v-if="unavailable.length" class="result-section">
      <h4>未执行的步骤</h4>
      <article v-for="step in unavailable" :key="step.step_id" class="stat-skip">
        <strong>{{ step.step_id }} · {{ step.label }}</strong>
        <small>{{ (step.reasons || []).join('；') || '未通过适用条件检查' }}</small>
      </article>
    </div>

    <div v-if="steps.length" class="result-section">
      <h4>分析步骤与适用性</h4>
      <div class="markdown-table-wrap">
        <table>
          <thead><tr><th>步骤</th><th>方法</th><th>用途</th><th>有效 n</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="step in steps" :key="step.step_id">
              <td>{{ step.step_id }}</td>
              <td>{{ step.label || step.method }}</td>
              <td>{{ purposeOf(step) }}</td>
              <td>{{ num(step.effective_n) }}</td>
              <td>{{ step.status === 'completed' ? '已执行' : '未执行' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-if="charts.length" class="result-section">
      <h4>统计图表</h4>
      <div class="chart-grid">
        <div v-for="chart in charts" :key="chart.key" class="chart-card">
          <h4>{{ chart.title }}</h4>
          <div class="hbar-chart">
            <div v-for="(value, index) in chart.values" :key="index" class="hbar-row">
              <small class="hbar-label" :title="chart.labels[index]">{{ chart.labels[index] }}</small>
              <div class="hbar-track"><div class="hbar-fill" :style="{ width: Math.max(2, (value / maxOf(chart)) * 100) + '%' }"></div></div>
              <b class="hbar-value">{{ num(value) }}{{ chart.unit }}</b>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div v-if="answered.length" class="result-section">
      <h4>统计表</h4>
      <div v-for="step in answered" :key="step.step_id" class="stat-table-block">
        <strong>{{ step.step_id }} · {{ step.label }}</strong>
        <div v-if="tableFor(step)" class="markdown-table-wrap">
          <table>
            <thead><tr><th v-for="(header, index) in tableFor(step).headers" :key="index">{{ header }}</th></tr></thead>
            <tbody><tr v-for="(row, index) in tableFor(step).rows" :key="index"><td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell }}</td></tr></tbody>
          </table>
        </div>
        <small v-if="step.cautions?.length" class="stat-caution">{{ step.cautions.join('；') }}</small>
        <small v-if="step.stat_result_id" class="stat-id">StatResult {{ step.stat_result_id }}</small>
      </div>
    </div>

    <div v-if="findings.length" class="result-section">
      <h4>核心发现</h4>
      <article v-for="(item, index) in findings" :key="index" class="finding-card">
        <strong>{{ item.title }}</strong>
        <p>{{ item.detail }}</p>
      </article>
    </div>

    <div v-if="extraTables.length" class="result-section">
      <h4>报告统计表</h4>
      <div v-for="table in extraTables" :key="table.table_id || table.title" class="stat-table-block">
        <strong>{{ table.title }}</strong>
        <div class="markdown-table-wrap"><table><thead><tr><th v-for="(header, index) in table.headers" :key="index">{{ header }}</th></tr></thead><tbody><tr v-for="(row, rowIndex) in table.rows" :key="rowIndex"><td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell }}</td></tr></tbody></table></div>
      </div>
    </div>

    <div v-if="interpretation.summary || interpretation.step_interpretations?.length" class="result-section">
      <h4>结果解读</h4>
      <AnalysisMarkdown :text="interpretation.summary || ''" />
      <div v-for="(item, index) in interpretation.step_interpretations || []" :key="index" class="interp-item">
        <strong>{{ item.step_id }}</strong>
        <AnalysisMarkdown :text="item.text || item.interpretation || ''" />
      </div>
    </div>

    <div v-if="evidence.length" class="result-section">
      <h4>来源证据</h4>
      <details v-for="(item, index) in evidence" :key="index" class="result-evidence">
        <summary>{{ item.source_title || item.source || '来源资料' }}</summary>
        <AnalysisMarkdown :text="item.quote || ''" />
      </details>
    </div>

    <div v-if="output.limitations?.length" class="result-section">
      <h4>结论边界</h4>
      <ul class="stat-limits"><li v-for="(item, index) in output.limitations" :key="index">{{ item }}</li></ul>
    </div>

    <template #actions>
      <button class="secondary-button" @click="emit('followup')">继续追问 ↑</button>
      <button class="secondary-button" @click="emit('review')">人工审核</button>
      <button class="primary-button" :disabled="busy" @click="emit('report')">生成报告</button>
      <button class="secondary-button" :disabled="busy" @click="emit('export')">导出报告</button>
      <button class="secondary-button" @click="emit('delete')">删除</button>
    </template>
  </AnalysisResultPanel>
</template>

<style scoped>
.stat-skip { padding: 8px 11px; margin-bottom: 7px; background: #fdf3ef; border-radius: 8px }
.stat-skip strong { display: block; font-size: 13px; color: #8a4a33 }
.stat-skip small { color: #97664f; font-size: 12px }
.dataset-summary { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 }
.stat-caution { display: block; margin-top: 4px; color: #8b6a3a; font-size: 12px }
.stat-id { display: block; margin-top: 3px; color: #7b8f88; font-size: 11px }
.finding-card p { margin: 3px 0 0; font-size: 13px; color: #37564b }
.interp-item { margin-top: 8px; font-size: 13px }
.interp-item strong { color: #12634a; font-size: 12px }
.stat-limits { margin: 0; padding-left: 18px; color: #5b726a; font-size: 13px }
.stat-limits li + li { margin-top: 4px }
</style>
