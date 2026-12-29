<script setup>
import { computed, nextTick, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import AnalysisMarkdown from './AnalysisMarkdown.vue'

const props = defineProps({ busy:Boolean, output: { type:Object, required:true } })
const emit = defineEmits(['locate','change'])
defineExpose({jump})
async function edit(action,target,group='') {
  let value='', reason=''
  try {
    if(action.startsWith('rename')) {
      value=(await ElMessageBox.prompt('请输入新的范畴名称','修改范畴',{inputValue:target,inputPattern:/\S/})).value.trim()
    } else if(action==='reject') {
      reason=(await ElMessageBox.prompt('否决后将撤回依赖该编码的解释，须重新整合。可填写理由。','否决 '+target,{confirmButtonText:'确认否决'})).value || ''
    }
    emit('change',{action,target,value,reason,group})
  } catch { /* cancelled */ }
}
const o = computed(() => props.output)
const legacy = computed(() => !o.value.result_version && (!o.value.method_key && (o.value.axial_codes || []).some(row => row.basis?.includes('同一访谈资料'))))
const codes = computed(() => legacy.value ? [] : o.value.open_codes || [])
const evidence = computed(() => o.value.evidence?.length ? o.value.evidence.filter(e =>
  !o.value.views?.length || o.value.views.some(v => v.evidence_id === e.evidence_id)) : o.value.views || [])
const byEvidence = computed(() => new Map(evidence.value.map((e,i) => [e.evidence_id, i])))
const scope = computed(() => o.value.scope || {})
const groups = computed(() => {
  const map = new Map()
  for (const row of o.value.axial_codes || []) {
    if (!map.has(row.main_category)) map.set(row.main_category, [])
    map.get(row.main_category).push(row)
  }
  return map
})
const tabs = computed(() => {
  const list = [['findings','研究发现']]
  if (!legacy.value && o.value.method_key !== 'extract') {
    const procedural = o.value.method_key === 'procedural_grounded_theory' || o.value.selective_code?.core_category
    if (procedural || codes.value.length) list.push(['open',procedural ? '开放式编码' : '片段编码'])
    if (procedural) list.push(['axial','主轴编码'], ['core','选择性编码'])
    if (o.value.framework_matrix) list.push(['matrix','框架矩阵'])
    if (o.value.themes?.length) list.push(['themes', o.value.method_key === 'constructivist_grounded_theory' ? '聚焦编码' : '主题结构'])
  }
  return [...list, ['sources','来源证据'], ['limits','研究局限']]
})
const tab = ref('findings')
const panel = ref(null)
const current = ref('')
async function jump(key, id='') {
  tab.value = key
  current.value = id
  await nextTick()
  const target = [...panel.value.querySelectorAll('[data-ref]')].find(el => el.dataset.ref === id)
  if (target?.tagName === 'DETAILS') target.open = true
  if (id) (target || panel.value).scrollIntoView({ block:'center' })
}
function locate(e) {
  const l = e?.locator || {}
  return [e?.file_name || e?.source_title || '访谈资料', l.page && (/^\d+$/.test(l.page) ? '第 ' + l.page + ' 页' : l.page),
    l.row_id || (l.line && '第 ' + l.line + ' 行') || (l.paragraph && '第 ' + l.paragraph + ' 段')].filter(Boolean).join(' · ')
}
function linked(id) {
  return codes.value.filter(c => c.evidence_id === id)
}
function categories(id) {
  return (o.value.axial_codes || []).filter(row => row.open_code_ids.includes(id))
}
const stats = computed(() => [
  ['资料', scope.value.source_count], ['处理片段', scope.value.segment_count],
  ['有效回答', scope.value.valid_answer_count], ['语义单元',scope.value.unit_count], ['概念',scope.value.concept_count], ['编码', scope.value.code_count],
  ['主范畴', scope.value.category_count], ['子范畴', scope.value.subcategory_count],
].filter(([,n]) => Number.isInteger(n)))
</script>

<template>
  <section class="qa">
    <div class="qa-stats"><div v-for="[name,n] in stats" :key="name"><strong>{{ n }}</strong>{{ name }}</div></div>
    <p v-if="legacy" class="qa-note">旧版结果按文件归组，原文截取未经过语义编码。请重新分析以获得可核验的编码表。</p>
    <p v-else class="qa-note">{{ o.conclusion }}</p>
    <details v-if="o.review_log?.length"><summary>版本与审核记录 · {{o.review_log.length}}</summary>
      <p v-for="(e,i) in o.review_log" :key="i">第 {{e.version}} 版 · {{e.action}} {{e.target}} {{e.value}} {{e.reason}} · {{new Date(e.at+'Z').toLocaleString()}}</p>
    </details>
    <nav aria-label="分析结果"><button v-for="[key,label] in tabs" :key="key" type="button" :aria-pressed="tab === key" @click="jump(key)">{{ label }}</button></nav>
    <div ref="panel" class="qa-panel">
      <template v-if="tab === 'findings'">
        <template v-if="!legacy">
          <article v-for="(f,i) in o.core_findings" :key="i">
            <h4>{{ f.title }}</h4>
            <AnalysisMarkdown :text="f.detail" />
            <div class="qa-links">
              <button v-for="id in f.evidence_ids?.filter(id => byEvidence.has(id))" :key="id" @click="jump('sources', id)">
                查看证据 · {{ evidence[byEvidence.get(id)].locator?.row_id || (byEvidence.get(id)+1) }}
              </button>
            </div>
          </article>
          <p v-if="!o.core_findings?.length && !o.ai_summary">暂无经过语义分析的发现。</p>
        </template>
        <AnalysisMarkdown v-if="o.ai_summary" :text="o.ai_summary" />
      </template>
      <div v-if="tab === 'open'" class="qa-table">
        <table><thead><tr><th style="width:12%">编码编号</th><th style="width:23%">初始概念</th><th>原文摘录</th><th style="width:24%">来源</th></tr></thead>
          <tbody><tr v-for="c in codes" :key="c.code_id" :data-ref="c.code_id" :class="{highlight:current===c.code_id}">
            <td>{{ c.code_id }}
              <div v-if="o.skill_run_id" class="decisions">
                <small v-if="c.review_status==='ACCEPTED'">已确认</small>
                <button v-else :disabled="busy" @click="edit('accept',c.code_id)">确认</button>
                <button :disabled="busy" @click="edit('reject',c.code_id)">否决</button>
              </div>
            </td>
            <td><b>{{ c.initial_concept }}</b>
              <div v-for="row in categories(c.code_id)" :key="row.sub_category"><button @click="jump('axial',row.main_category)">{{ row.sub_category }} ↗</button></div>
            </td>
            <td><details v-if="c.raw_quote?.length>110"><summary>{{ c.raw_quote.slice(0,80) }}…</summary>{{ c.raw_quote }}</details><template v-else>{{ c.raw_quote }}</template>
              <details v-if="c.rationale"><summary>编码依据</summary>{{ c.rationale }}</details>
            </td>
            <td><button @click="jump('sources',c.evidence_id)">{{ locate(c) }}</button></td>
          </tr></tbody>
        </table>
      </div>
      <div v-if="tab === 'axial'" class="qa-table">
        <table><thead><tr><th style="width:24%">主范畴</th><th>子范畴与归纳依据</th><th style="width:28%">关联初始编码</th></tr></thead>
          <tbody v-for="[name,rows] in groups" :key="name" :data-ref="name" :class="{highlight:current===name}">
            <tr v-for="(row,i) in rows" :key="i">
              <th v-if="!i" :rowspan="rows.length">{{ name }}
                <div><button v-if="o.skill_run_id" :disabled="busy" @click="edit('rename',name)">修改范畴</button></div>
              </th>
              <td><b>{{ row.sub_category }}</b>
                <button v-if="o.skill_run_id" :disabled="busy" @click="edit('rename_sub',row.sub_category,name)">修改子范畴</button>
                <div>{{ row.basis }}</div></td>
              <td><div class="qa-links"><button v-for="id in row.open_code_ids" :key="id" @click="jump('open',id)">{{ id }}</button></div></td>
            </tr>
          </tbody>
        </table>
      </div>
      <template v-if="tab === 'core' && o.selective_code">
        <article><small>核心范畴</small><h4>{{ o.selective_code.core_category }}</h4>
          <AnalysisMarkdown :text="o.selective_code.relationships" />
          <AnalysisMarkdown v-if="o.selective_code.interpretation" :text="o.selective_code.interpretation" />
        </article>
        <figure v-if="o.selective_code.relations?.length">
          <figcaption>初步理论关系图 · 箭头表示待核验的联系，不代表因果。点击主范畴查看依据。</figcaption>
          <div class="qa-edge" v-for="(r,i) in o.selective_code.relations" :key="i">
            <button :disabled="!groups.has(r.source)" @click="jump('axial',r.source)">{{ r.source }}</button>
            <span>{{ r.label }}</span>
            <button :disabled="!groups.has(r.target)" @click="jump('axial',r.target)">{{ r.target }}</button>
          </div>
        </figure>
      </template>
      <div v-if="tab === 'matrix'" class="qa-table">
        <table><thead><tr><th>案例资料</th><th>框架维度</th><th>摘要与依据</th></tr></thead>
          <tbody><tr v-for="row in o.framework_matrix" :key="row.code_id">
            <td>{{ row.case }}</td><td>{{ row.dimension }}</td><td>{{ row.summary }} <button @click="jump('open',row.code_id)">{{ row.code_id }}</button></td>
          </tr></tbody>
        </table>
      </div>
      <template v-if="tab === 'themes'">
        <article v-for="theme in o.themes" :key="theme.theme_key">
          <h4>{{ theme.name || theme.theme }}</h4><AnalysisMarkdown :text="theme.thick_description || theme.summary" />
          <div class="qa-links"><button v-for="c in codes.filter(c=>theme.supporting_codes?.includes(c.code_key))" :key="c.code_id" @click="jump('open',c.code_id)">{{ c.code_id }} {{ c.initial_concept }}</button></div>
        </article>
      </template>
      <template v-if="tab === 'sources'">
        <details class="qa-source" v-for="e in evidence" :key="e.evidence_id" :data-ref="e.evidence_id" :class="{highlight:current===e.evidence_id}">
          <summary>{{ locate(e) }}</summary>
          <p>{{ e.quote }}</p>
          <div class="qa-links">
            <button v-if="e.source_id" @click="$emit('locate',e)">定位资料 ↗</button>
            <button v-for="c in linked(e.evidence_id)" :key="c.code_id" @click="jump('open',c.code_id)">{{ c.code_id }} {{ c.initial_concept }}</button>
          </div>
        </details>
        <p v-if="!evidence.length">暂无可定位的原文。</p>
      </template>
      <template v-if="tab === 'limits'">
        <p v-if="scope.speaker_counts && scope.valid_answer_count != null">已区分采访者 {{ scope.speaker_counts.interviewer }} 段、说话人不确定 {{ scope.speaker_counts.unknown }} 段、脱敏占位 {{ scope.speaker_counts.redacted }} 段、纯应答 {{ scope.speaker_counts.filler || 0 }} 段和摘要区 {{ scope.speaker_counts.summary }} 段。仅明确的有效回答参与编码。</p>
        <AnalysisMarkdown v-for="(limit,i) in o.limitations" :key="i" :text="limit" />
      </template>
    </div>
  </section>
</template>

<style scoped>
.qa { font-size:15px; line-height:1.7; color:var(--text); min-width:0; overflow-wrap:anywhere; }
.qa-stats,.qa-links,.qa nav { display:flex; flex-wrap:wrap; gap:8px; }
.qa-stats { background:#f3f8f5; padding:14px 6px; border-radius:12px; }
.qa-stats div { flex:1 0 76px; color:#567166; text-align:center; font-size:14px; }
.qa-stats strong { display:block; font-size:22px; line-height:1.35; color:#155a42; }
.qa-note, .qa small { color:#587166; font-size:14px; }
.qa nav { border-bottom:1px solid #ddebe4; margin:16px 0; gap:2px; }
.qa button,.qa summary { background:none; border:none; cursor:pointer; text-align:left; font-size:14px; font-weight:500; color:#176449; line-height:1.7; padding:3px 0; white-space:normal; overflow-wrap:anywhere; }
.qa button:hover { text-decoration:underline; }
.qa nav button { padding:9px 12px; border-bottom:3px solid transparent; border-radius:0; }
.qa nav button[aria-pressed=true] { font-weight:650; border-color:#22805a; }
.qa article, .qa-source { border:1px solid #dce9e1; border-radius:10px; padding:15px 18px; margin-bottom:12px; }
.qa h4 { font-size:16px; margin:0 0 8px; color:#164e3b; }
.qa-source p { white-space:pre-wrap; }
.qa-links { margin-top:10px; }
.qa-links button { background:#eff7f2; padding:4px 9px; border-radius:6px; }
.decisions { display:flex; flex-direction:column; gap:3px; align-items:start; color:#176449; }
.decisions button:last-child { color:#a65637 }
.qa-table { overflow-x:auto; }
.qa table { width:100%; min-width:580px; table-layout:fixed; border-collapse:collapse; font-size:14px; }
.qa :is(td,th) { border-bottom:1px solid #dfebe5; padding:12px; text-align:left; vertical-align:top; white-space:normal; }
.qa th,.qa-edge button { background:#eff7f2; color:#18533f; }
.qa .highlight { background:#fff7df; }
.qa figure { margin:18px 0; }
.qa-edge { display:grid; grid-template-columns:1fr 1fr 1fr; align-items:center; text-align:center; margin-top:14px; font-size:14px; }
.qa-edge button { padding:10px; border-radius:9px; text-align:center; }
.qa-edge button:disabled { background:#175640; color:#fff; cursor:default; }
.qa-edge span { position:relative; border-bottom:2px solid #83bca3; padding:0 6px 4px; }
.qa-edge span::after { content:''; position:absolute; right:0; bottom:-5px; border-left:8px solid #83bca3; border-top:4px solid transparent; border-bottom:4px solid transparent; }
</style>
