<script setup>
import { ref, computed, nextTick } from 'vue'
import AnalysisResultPanel from './AnalysisResultPanel.vue'
import AnalysisMarkdown from './AnalysisMarkdown.vue'
const props=defineProps({run:Object,sources:Array})
const emit=defineEmits(['locate','adjust','review','report','export','delete'])
const o=computed(()=>props.run.output)
const active=ref('联合展示'), selected=ref(null), panel=ref()
const labels={convergent:'一致',complementary:'互补',divergent:'矛盾',insufficient:'不可比较 / 证据不足'}
const sides=['qualitative','quantitative']
const sources=(row,side)=>row[side+'_refs'].map(k=>side==='qualitative'?
  o.value.qualitative.themes.find(t=>t.theme_key===k):o.value.quantitative.results.find(f=>f.stat_result_id===k)).filter(Boolean)
const rows=computed(()=>active.value==='综合发现'?o.value.meta_inferences:o.value.joint_display)
function locate(e){
  const s=props.sources.find(s=>s.versionId===e.source_version_id)
  selected.value=null
  emit('locate',{...e,source_id:s?.source_id,quote:e.raw_quote||e.text})
}
async function focus(i){
  active.value='联合展示'
  selected.value=o.value.joint_display[i-1]
  await nextTick()
  panel.value.querySelector('.highlight')?.scrollIntoView({block:'center'})
}
defineExpose({focus})
</script>
<template>
  <AnalysisResultPanel title="综合分析结果" :method="o.design_label+' · '+o.strategy_label" :version="o.integration_version"
    :question="o.research_question" :review="({ACCEPTED:'已审核',NEEDS_REVISION:'需修订',REJECTED:'已退回'})[run.review_status]||'待核验'">
    <section ref="panel" class="mixed-view">
      <p>{{ o.qualitative.themes.length }} 个主题 · {{ o.quantitative.results.length }} 项统计 · {{ o.joint_display.length }} 组对照 · {{ o.meta_inferences.length }} 条综合发现</p>
      <nav><button v-for="name in ['联合展示','证据关系图','综合发现','研究局限']" :class="{active:active===name}" @click="active=name;selected=null">{{ name }}</button></nav>
      <template v-if="active==='研究局限'">
        <section v-for="(title,key) in {conflicts:'未解决的分歧',gaps:'证据缺口',limitations:'解释边界',design_notes:'设计说明'}">
          <h4 v-if="o[key]?.length">{{ title }}</h4><AnalysisMarkdown v-for="text in o[key]" :text="text"/>
        </section>
        <details v-for="s in o.supplements"><summary>背景片段 · {{ s.file_name }}</summary>
          <p v-for="e in s.excerpts">{{ e.text }} <button @click="locate({...e,source_version_id:s.source_version_id})">定位资料</button></p>
        </details>
      </template>
      <template v-else-if="active==='综合发现'">
        <p v-if="!rows.length">当前证据不足以形成通过双侧核验的综合发现。</p>
        <article v-for="(r,i) in rows"><b>发现 {{ i+1 }} · {{ ({low:'低',moderate:'中',high:'高'})[r.confidence] }}置信度</b>
          <AnalysisMarkdown :text="r.statement"/>
          <button @click="selected=r">核对两侧依据 ↗</button>
        </article>
      </template>
      <template v-else-if="active==='证据关系图'">
        <div class="ribbon" v-for="r in rows">
          <button @click="selected=r">{{ sources(r,'qualitative').map(t=>t.name).join('、')||'缺少质性证据' }}</button>
          <span :class="r.relation">{{ labels[r.relation] }}</span>
          <button @click="selected=r">{{ sources(r,'quantitative').map(t=>t.variables?.join('、')||t.label).join('、')||'缺少定量证据' }}</button>
        </div>
      </template>
      <table v-else>
        <thead><tr><th>共同问题</th><th>质性主题</th><th>定量证据</th><th>关系与依据</th></tr></thead>
        <tbody><tr v-for="r in rows" :class="{highlight:selected===r}">
          <td><b>{{ r.joint_key }}</b></td>
          <td v-for="side in sides"><button v-for="t in sources(r,side)" @click="selected=r">{{ t.name||t.summary||t.label }}</button>
            <span v-if="!sources(r,side).length">暂无对应证据</span></td>
          <td><b :class="r.relation">{{ labels[r.relation] }}</b><br>
            <button @click="selected=r">查看依据 ↗</button>
            <button @click="emit('adjust','请重新核验「'+r.joint_key+'」的整合关系，重点考虑')">调整关系</button>
          </td>
        </tr></tbody>
      </table>
      <el-drawer :model-value="!!selected" @close="selected=null" title="证据追溯" size="min(620px,96vw)" append-to-body>
        <section v-if="selected" class="proof">
          <h3>{{ selected.joint_key||'综合发现' }}</h3>
          <AnalysisMarkdown :text="selected.statement||selected.comparison_note"/>
          <p v-if="selected.sample_relation">样本口径 · {{ selected.sample_relation }}</p>
          <h4>质性主题及原文</h4>
          <article v-for="t in sources(selected,'qualitative')">
            <b>{{ t.name }}</b><AnalysisMarkdown :text="t.summary"/>
            <details v-for="e in t.evidence"><summary>{{ e.file_name }} {{ e.locator?.page }} {{ e.locator?.row_id }} · {{ e.initial_concept }}</summary>
              <blockquote>{{ e.raw_quote }}</blockquote><button @click="locate(e)">定位资料 ↗</button></details>
          </article>
          <h4>统计依据</h4>
          <article v-for="t in sources(selected,'quantitative')">
            <b>{{ t.file_name }} · {{ t.label }}</b>
            <p>{{ t.summary||t.variables?.join('、') }}</p>
            <p>有效样本 {{ t.effective_n }} · {{ t.denominator }}</p>
            <button v-if="t.source_version_id" @click="locate(t)">定位资料 ↗</button>
          </article>
        </section>
      </el-drawer>
    </section>
    <template #actions>
      <button class="secondary-button" @click="emit('review')">人工审核</button>
      <button class="primary-button" @click="emit('report')">生成混合方法报告</button>
      <button class="secondary-button" @click="emit('export')">导出</button>
      <button class="secondary-button" @click="emit('delete')">删除</button>
    </template>
  </AnalysisResultPanel>
</template>
<style scoped>
.mixed-view,.proof{font-size:14px;line-height:1.7;color:#25463d;overflow-wrap:anywhere}
nav{display:flex;gap:6px;flex-wrap:wrap;margin:14px 0}
button:not(.primary-button,.secondary-button),summary{color:#136448;background:none;text-align:left;font-size:14px;line-height:1.6;cursor:pointer;padding:3px 0}
nav button:not(.primary-button){border-radius:7px;padding:6px 12px;background:#f1f6f4}
nav button.active:not(.primary-button){background:#136448;color:white}
table{border-collapse:collapse;width:100%;table-layout:fixed}
th,td{vertical-align:top;text-align:left;border-bottom:1px solid #e1ece6;padding:9px}
th{background:#edf6f1}
th:first-child{width:19%}th:nth-child(3){width:31%}th:last-child{width:19%}
.highlight,article{background:#f3f9f6}
td button{display:block;overflow-wrap:anywhere;max-width:100%}
article{padding:12px;margin:12px 0;border-radius:8px}
.ribbon{display:grid;align-items:center;grid-template-columns:1fr 27% 1fr;margin:12px 0}
.ribbon button:not(.primary-button){padding:10px;border:1px solid #cde8d8;background:#f4faf7;border-radius:8px;text-align:center;overflow-wrap:anywhere}
.ribbon span{display:flex;align-items:center;text-align:center;gap:6px}
.ribbon span::before,.ribbon span::after{content:'';flex:1;border-top:2px solid currentColor}
.divergent{color:#a63e34}.insufficient{color:#92632d}.ribbon span.insufficient::before,.ribbon span.insufficient::after{border-top-style:dashed}
@container(max-width:610px){thead{display:none}td,tr{display:block}td{border:none;padding:5px}tr{border-bottom:1px solid #cde8d8;padding:10px 0}}
</style>
