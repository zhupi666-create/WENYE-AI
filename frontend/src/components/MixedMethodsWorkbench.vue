<script setup>
import { ref, reactive, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import ProfessionalConversation from './ProfessionalConversation.vue'
import MixedResults from './MixedResults.vue'
import assistantIcon from '../../public/images/assistants/comprehensive-research-assistant-icon.png?url'

const props = defineProps({ projectId:String, request:Function, waitForTask:Function, sources:Array, runs:Array, datasets:Array, run:Object })
const emit = defineEmits(['result','refresh','review','report','export','delete','open','locate','upload','supplement'])
const base='/projects/'+props.projectId+'/mixed-methods'
const chat=ref(), results=ref(), status=ref(''), error=ref(''), percent=ref(null)
const sessions=ref([]), messages=ref([]), coding=ref([]), sid=ref(''), draft=ref('')
const upload=ref('interview'), adjusting=ref(false), dictionary=ref('')
const raw=reactive({qualitative:null,statistical:null})
const rawKey=s=>s.kind==='report'?'statistical':s.kind
const quick=['定性与定量证据整合','多源证据联合展示','证据一致性与差异分析','综合研究发现提炼']
const defaults=()=>({qualitative_session_id:'', quantitative_analysis_run_id:'', supplements:[],
  design_type:'convergent', integration_strategy:'merging', match:'construct', qual_priority:'equal'})
const opt=reactive(defaults())
const access=ref([]), permissionsOpen=ref(false), accessError=ref(''), saving=ref(false)
const selection=computed(()=>JSON.stringify({
  qualitative_session_id:opt.qualitative_session_id, quantitative_analysis_run_id:opt.quantitative_analysis_run_id,
  supplements:opt.supplements
}))
const ready=computed(()=>!!opt.qualitative_session_id&&!!opt.quantitative_analysis_run_id)
const missing=p=>[...p.internal_missing,...(p.model?[]:['模型处理许可'])]
const blocked=computed(()=>access.value.filter(p=>missing(p).length))
let checkId=0
async function recheck(){
  const id=++checkId, key=selection.value
  if(!ready.value){access.value=[];accessError.value='';return}
  try{
    const items=await props.request(base+'/permissions',{method:'POST',body:key})
    if(id!==checkId||selection.value!==key)return
    access.value=items
    accessError.value=''
  }catch(e){
    if(id===checkId&&selection.value===key){access.value=[];accessError.value=e.message==='Failed to fetch'?'无法读取授权，请检查本地服务与网络连接。':e.message}
  }
}
watch(selection,()=>{access.value=[];error.value='';recheck()})
function refreshAccess(){if(!document.hidden&&!saving.value&&!status.value)recheck()}
let timer
onMounted(()=>{
  window.addEventListener('focus',refreshAccess)
  timer=setInterval(()=>{if(permissionsOpen.value||blocked.value.length||accessError.value)refreshAccess()},15000)
})
onBeforeUnmount(()=>{clearInterval(timer);window.removeEventListener('focus',refreshAccess);checkId++})
function adjustMaterials(){
  permissionsOpen.value=false
  chat.value?.showMaterials()
}
async function grant(item,purpose){
  const model=purpose==='model'
  const scope=model?'模型处理（适用于该资料后续模型任务）':'对外展示及正式导出'
  try{
    await ElMessageBox.confirm('请确认已取得《'+item.file_name+'》的资料使用授权和'+scope+'许可。仅在有权登记该许可时继续。其他权限保持不变。', '确认单份资料授权',
      {confirmButtonText:model?'确认模型授权':'确认展示授权',cancelButtonText:'取消',type:'warning'})
  }catch{return}
  saving.value=true
  try{
    await props.request('/projects/'+props.projectId+'/sources/'+item.source_id+'/policy',{
      method:'PATCH',body:JSON.stringify({purpose,confirmed:true})
    })
    await recheck()
    if(!accessError.value&&!blocked.value.length){
      error.value=''
      ElMessage.success(model?'模型处理校验已通过，可在当前会话继续。':'已登记该资料的对外展示许可。')
    }
  }catch(e){ElMessage.error(e.message)}
  finally{saving.value=false}
}
const fields={qualitative:'qualitative_session_id',statistical:'quantitative_analysis_run_id'}
const current=computed(()=>props.run?.analysis_type==='mixed_methods'?props.run:null)
const approved=r=>r.session_id?r.approved_theme_count>0:r.analysis_type==='qualitative'?r.review_status==='APPROVED':r.review_status==='ACCEPTED'
const outcomes=computed(()=>[...props.runs.filter(r=>r.analysis_type==='statistical'||(r.analysis_type==='qualitative'&&r.output.skill_run_id)),
  ...coding.value.map(c=>({...c,analysis_type:'qualitative',analysis_run_id:c.session_id,input_versions:c.source_version_ids,
    output:{name:'转写稿编码 · '+c.method_orientation}}))].sort((a,b)=>Number(approved(b))-Number(approved(a))||new Date(b.created_at)-new Date(a.created_at)))
function prefer(){
  for(const [type,field] of Object.entries(fields)){
    if(!opt[field]&&!raw[type]) opt[field]=outcomes.value.find(r=>r.analysis_type===type&&approved(r))?.analysis_run_id||''
  }
}
const selected=computed(()=>outcomes.value.filter(r=>opt[fields[r.analysis_type]]===r.analysis_run_id))
const groups=computed(()=>{
  const g={'质性资料':[],'定量资料':[],'已有研究成果':outcomes.value,'补充资料':[]}
  for(const s of props.sources){
    const dataset=props.datasets.find(d=>d.source_id===s.source_id||d.source_version_id===s.versionId)
    const kind=/字典|dictionary/i.test(s.fileName)?'dictionary':dataset?'statistical':
      s.source_type==='questionnaire'?'report':/interview|observation/.test(s.source_type)?'qualitative':'background'
    g[kind==='qualitative'?'质性资料':kind==='background'?'补充资料':'定量资料'].push({...s,kind,dataset})
  }
  return g
})
function covers(r,s){
  return r.input_versions?.includes(s.versionId)||!!s.dataset&&(
    r.input_versions?.includes(s.dataset.dataset_version_id)||r.output.dataset_version_id===s.dataset.dataset_version_id)
}
function checked(s){
  if(s.analysis_type) return selected.value.includes(s)
  if(s.kind==='dictionary') return dictionary.value===s.versionId
  return raw[rawKey(s)]?.versionId===s.versionId||opt.supplements.includes(s.versionId)||
    (ready.value?access.value.some(p=>p.version_id===s.versionId):selected.value.some(r=>covers(r,s)))
}
function choose(s){
  if(!s) return
  if(s.analysis_type){
    if(!approved(s)) return emit('open',s)
    raw[s.analysis_type]=null
    opt[fields[s.analysis_type]]=checked(s)?'':s.analysis_run_id
  }else if(s.kind==='background'){
    opt.supplements=checked(s)?opt.supplements.filter(k=>k!==s.versionId):[...opt.supplements,s.versionId]
  }else if(s.kind==='dictionary'){
    dictionary.value=checked(s)?'':s.versionId
  }else{
    const match=selected.value.find(r=>covers(r,s))||outcomes.value.find(r=>approved(r)&&covers(r,s))
    if(match&&(!dictionary.value||s.kind==='qualitative')) return choose(match)
    raw[rawKey(s)]=checked(s)?null:s
    opt[fields[rawKey(s)]]=''
  }
  if(current.value) adjusting.value=true
}
function supplement(s){
  emit('supplement',{kind:s.kind,id:s.dataset?.dataset_version_id||s.versionId,dictionary:dictionary.value,
    question:(s.kind==='qualitative'?'开展主题分析，提炼可核验主题':'开展描述统计，核对有效样本和缺失')+
      (draft.value.trim()?'，研究问题为'+draft.value.trim():'')})
}
function selectFile(id){
  const file=Object.values(groups.value).flat().find(s=>s.versionId===id)
  if(file&&!checked(file)) choose(file)
}
defineExpose({selectFile})
const date=r=>new Date(r.created_at).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})
async function busy(label,fn){
  if(status.value) return
  error.value=''
  status.value=label
  try {await fn()} catch(e){
    await recheck()
    if(accessError.value!==e.message&&!(blocked.value.length&&e.message.includes('授权未通过')))error.value=e.message
  }
  finally{status.value='';percent.value=null}
}
const post=(path,data)=>props.request(base+path,{method:'POST',body:JSON.stringify(data)})
async function load(id){
  const items=id?await props.request(base+'/sessions?session_id='+encodeURIComponent(id)):[]
  sid.value=id
  messages.value=items
  sessions.value=await props.request(base+'/sessions')
  const plan=items.findLast(m=>m.plan)?.plan
  if(plan) for(const k in opt) opt[k]=plan.options[k]
  await chat.value?.scroll()
}
async function open(id){
  try { emit('result',await props.request('/mixed-methods/'+id)) }
  catch(e){ error.value=e.message }
}
function change(id){
  busy('正在读取会话…', async()=>{
    draft.value='';dictionary.value='';adjusting.value=false
    raw.qualitative=null;raw.statistical=null
    Object.assign(opt,defaults());prefer()
    await load(id)
    const last=messages.value.at(-1)
    if(last?.run_id) {await open(last.run_id);await chat.value?.scroll()}
    else emit('result',null)
  })
}
watch(()=>current.value?.analysis_run_id,async id=>{
  if(!id)return
  raw.qualitative=null;raw.statistical=null;dictionary.value=''
  const o=current.value.output
  if((o.session_id||'')!==sid.value){
    try{await load(o.session_id||'')}catch(e){error.value=e.message}
  }
  restoreOptions(o)
  await chat.value?.scroll()
})
function restoreOptions(o){
  Object.assign(opt,{qualitative_session_id:o.qualitative.session_id, quantitative_analysis_run_id:o.quantitative.analysis_run_id,
    design_type:o.design_type,integration_strategy:o.integration_strategy,qual_priority:o.qual_priority||'equal',
    match:o.match||'construct',supplements:(o.supplements||[]).map(s=>s.source_version_id)})
}
function fill(text,adjust=true){
  adjusting.value=adjust
  draft.value=text
  chat.value.focus()
}
function toggleAdjustment(){
  if(adjusting.value&&current.value){
    const o=current.value.output
    raw.qualitative=null;raw.statistical=null;dictionary.value=''
    restoreOptions(o)
  }
  adjusting.value=!adjusting.value
}
function send(){
  let question=draft.value.trim()
  if(!question)return
  const planning=!current.value||adjusting.value||/重新整合|调整.{0,6}关系|补充证据|重新分析/.test(question)
  busy(planning?'正在审查分析方法与两侧证据…':'正在核验联合展示与追问依据…',async()=>{
    if(planning){
      if(raw.qualitative||raw.statistical)return supplement(raw.qualitative||raw.statistical)
      if(dictionary.value)throw Error('请在定量资料中选择问卷并确认绑定字典，完成统计和审核后再整合。')
      for(const [type,field] of Object.entries(fields)){
        if(opt[field])continue
        throw Error('请选择已审核的'+(type==='qualitative'?'质性编码':'统计结果')+'，或在左侧选择资料补做分析。')
      }
      if(/汇聚式/.test(question))opt.design_type='convergent'
      if(/嵌入式/.test(question))opt.integration_strategy='embedding'
      if(/严格匹配/.test(question))opt.match='strict'
      if(/解释性序列|先定量后定性/.test(question))opt.design_type='explanatory_sequential'
      if(/探索性序列|先定性后定量/.test(question))opt.design_type='exploratory_sequential'
    }
    await recheck()
    if(blocked.value.length||accessError.value)return
    if(planning&&current.value&&question!==current.value.output.research_question)
      question=current.value.output.research_question+'\n本轮调整：'+question
    const res=await post('/turns',{...opt,research_question:question,session_id:sid.value,
      parent_id:current.value?.analysis_run_id||messages.value.at(-1)?.plan?.options.parent_id||'',intent:planning?'plan':'question'})
    if(planning)emit('result',null)
    draft.value='';adjusting.value=false
    await load(res.session_id)
  })
}
function execute(msg){
  busy('正在匹配主题和统计证据…',async()=>{
    const plan=msg.plan.options
    if(Object.keys(opt).some(k=>JSON.stringify(opt[k])!==JSON.stringify(plan[k])))throw Error('资料或配置已变更，请调整并重新发送计划。')
    await recheck()
    if(blocked.value.length||accessError.value)return
    const task=await post('/integrate',{...plan,plan_id:msg.id,async_mode:true})
    const done=await props.waitForTask(task.task_id,1800000,n=>{percent.value=n})
    await load(sid.value)
    await open(done.result_id)
    emit('refresh')
  })
}
onMounted(()=>busy('正在识别项目资料…',async()=>{
  coding.value=await props.request('/projects/'+props.projectId+'/coding-sessions')
  prefer()
  await load(current.value?.output.session_id||'')
}))
watch(()=>props.runs,()=>{if(!sid.value&&!current.value)prefer()})
</script>

<template>
  <ProfessionalConversation ref="chat" class="mixed-assistant" v-model="draft" :status="status" :percent="percent" :error="error" :messages="messages"
    :assistant-icon="assistantIcon" assistant-name="综合研究助手"
    :sessions="sessions" :current="sid" @session="change" @open="open" @send="send"
    :placeholder="current&&!adjusting?'继续追问，例如哪些证据还不能相互印证？':'描述研究问题、研究对象和希望对照的证据…'">
    <template #title>综合研究助手</template>
    <template #materials>
      <div class="heading"><strong>当前分析资料</strong><button @click="emit('upload',upload)">＋ 上传</button></div>
      <select v-model="upload" aria-label="上传资料类型"><option value="interview">访谈与观察</option><option value="questionnaire">问卷与统计</option><option value="literature">文献及其他资料</option></select>
      <section v-for="(items,label) in groups" :key="label" class="group">
        <b>{{ label }} · {{ items.length }}</b>
        <small v-if="!items.length">暂无{{ label }}</small>
        <template v-for="s in items" :key="s.analysis_run_id||s.versionId">
          <label v-if="s.analysis_type" class="item" :class="{chosen:checked(s)}">
            <input type="checkbox" :checked="checked(s)" :disabled="!!status||!approved(s)" @change="choose(s)">
            <span>{{ s.output.name || (s.analysis_type==='statistical'?'问卷统计分析':'访谈编码') }}
              <small v-if="s.analysis_type==='statistical'">{{ s.output.research_question?.slice(0,32) }}</small>
              <small>{{ s.output.coding_version?'第 '+s.output.coding_version+' 版 · ':s.approved_theme_count!=null?s.approved_theme_count+' 个已审主题 · ':'版本 ' }}{{ date(s) }} · {{ approved(s)?'已审核':s.review_status==='REJECTED'?'已退回':'待核验' }}</small>
              <button v-if="!s.session_id" @click.prevent="emit('open',s)">查看{{ approved(s)?'':'与审核' }}</button>
            </span>
          </label>
          <label v-else class="item" :class="{chosen:checked(s),'access-target':blocked.some(p=>p.version_id===s.versionId)}">
            <input type="checkbox" :checked="checked(s)" :disabled="!!status||s.processStatus!=='READY'" @change="choose(s)">
            <span>{{ s.fileName }}<small>{{ s.processStatus==='READY'?'已解析':s.processStatus==='FAILED'?'解析失败':'待解析' }}
              {{ s.kind==='dictionary'?' · 数据字典':s.dataset?' · '+(s.dataset.dictionary_status||'问卷数据'):s.segmentCount?' · '+s.segmentCount+' 片段':'' }}</small>
              <button v-if="s.processStatus==='READY'&&['qualitative','statistical','report'].includes(s.kind)" @click.prevent="supplement(s)">
                {{ s.kind==='qualitative'?'补做编码':s.kind==='report'?'解读报告':'补做统计' }} ↗</button>
            </span>
          </label>
        </template>
      </section>
      <details class="group">
        <summary>高级分析配置</summary>
        <label>混合方法设计<select v-model="opt.design_type"><option value="convergent">汇聚式</option><option value="explanatory_sequential">解释性序列</option><option value="exploratory_sequential">探索性序列</option><option value="complex">多阶段</option></select></label>
        <label>证据匹配<select v-model="opt.match"><option value="construct">按构念匹配，允许互补</option><option value="strict">严格匹配构念与对象</option></select></label>
        <label>整合策略<select v-model="opt.integration_strategy"><option value="merging">结果层并置</option><option value="connecting">链间连接</option><option value="embedding">嵌入</option></select></label>
        <label>方法权重<select v-model="opt.qual_priority"><option value="equal">同等权重</option><option value="qualitative">质性优先</option><option value="quantitative">定量优先</option></select></label>
      </details>
    </template>
    <template #empty>
      <div class="welcome" v-if="!run">
        <strong>你想综合研究哪些问题？</strong>
        <p>我可以整合访谈、问卷及其他研究证据，帮助你形成可核验的综合研究发现。</p>
        <div class="choices"><button v-for="q in quick" :key="q" @click="fill(q)">{{ q }}</button></div>
        <small>优先使用已审核成果。缺少成果时，可选择原始资料补做分析。</small>
      </div>
    </template>
    <template #message="{message:m,last}">
      <div v-if="m.plan" class="plan">
        <strong>综合分析计划 · {{ m.plan.design }}</strong>
        <p>{{ m.plan.files.join('、') }}</p>
        <p>{{ m.plan.objective || "研究问题" }} · {{ m.plan.subject || m.plan.options.research_question }}</p>
        <p>{{ m.plan.options.match==='strict'?'严格匹配构念与对象':'按构念匹配，允许分群互补' }} · {{ ({equal:'同等权重',qualitative:'质性优先',quantitative:'定量优先'})[m.plan.options.qual_priority] }}</p>
        <p>{{ m.plan.themes }} 个质性主题 × {{ m.plan.statistics }} 项统计结果 · {{ m.plan.strategy }}</p>
        <details><summary>核对变量与口径</summary>
          <p v-for="note in m.plan.timing">{{ note }}</p>
          <div v-for="step in m.plan.samples">{{ step.label }} · {{ step.variables.join('、') }} · 有效样本 {{ step.effective_n }}</div>
          <p v-if="!m.plan.samples">{{ m.plan.variables.join('、') }}</p>
        </details>
        <small>按有效样本解释，不可比较的证据单列，冲突需人工核验。</small>
        <small v-if="m.plan.options.supplements.length">每份补充资料仅读取前四个片段，每段最多 400 字，仅作背景。</small>
        <p>核对样本 → 匹配构念 → 联合展示 → 检查分歧与局限</p>
        <div v-if="last&&!m.run_id" class="choices">
          <button class="primary-button" :disabled="!!status" @click="execute(m)">确认并开始</button>
          <button class="secondary-button" @click="fill(m.plan.options.research_question)">调整计划</button>
        </div>
        <button v-else-if="m.run_id" @click="open(m.run_id)">查看本版结果 ↗</button>
      </div>
      <button v-for="i in m.rows" :key="i" @click="async()=>{if(current?.analysis_run_id!==m.run_id)await open(m.run_id);await nextTick();results?.focus(i)}">查看依据 · 第 {{ i }} 行</button>
    </template>
    <template #result>
      <MixedResults v-if="current" ref="results" :key="current.analysis_run_id" :run="current" :sources="sources"
        @locate="emit('locate',$event)" @adjust="fill($event)" @review="emit('review',current)"
        @report="emit('report',current)" @export="emit('export',current)" @delete="emit('delete',current)"/>
      <slot v-else />
    </template>
    <template #notice>
      <div v-if="!status&&(blocked.length||accessError)" class="permission-note" role="alert">
        <div v-if="accessError">{{ accessError }}</div>
        <template v-else>
          <div>{{ blocked[0].role }}《{{ blocked[0].file_name }}》需核对{{ missing(blocked[0]).join('、') }}{{ blocked.length>1?'，共 '+blocked.length+' 份待核对':'' }}。</div>
        </template>
        <button @click="permissionsOpen=true;recheck()">查看授权</button>
        <button @click="adjustMaterials">调整资料</button>
      </div>
    </template>
    <template #tools>
      <button v-if="!status&&ready&&!blocked.length&&!accessError" class="composer-tool" @click="permissionsOpen=true;recheck()">查看授权</button>
      <button class="composer-tool" @click="emit('upload',upload)">＋ 上传文件</button>
      <button v-if="current" class="composer-tool" @click="toggleAdjustment">{{ adjusting?'取消重新整合':'补充证据 / 调整关系' }}</button>
    </template>
  </ProfessionalConversation>
  <el-dialog v-model="permissionsOpen" title="本次分析资料授权" width="min(590px,94vw)" append-to-body>
    <div class="access-list">
      <p>分析和追问需要资料使用授权与模型处理许可。问卷只使用统计汇总。对外展示许可仅用于正式导出。</p>
      <p v-if="accessError">{{ accessError }}</p>
      <p v-else-if="access.length&&!blocked.length">本次分析所需授权已通过。</p>
      <div class="access-row" v-for="p in [...blocked,...access.filter(a=>!missing(a).length)]" :key="p.version_id">
        <b>{{ p.file_name }} · {{ p.role }} · 第 {{ p.version }} 版</b>
        <span>{{ p.internal_missing.length?'待核对'+p.internal_missing.join('、'):'资料使用已授权' }} · 模型处理{{ p.model?'已许可':'未许可' }} · 对外展示{{ p.display?'已许可':'未许可' }}</span>
        <small v-if="p.internal_missing.includes('资料使用期限已过')">请联系管理员核对保留期限，或调整资料。</small>
        <template v-else>
          <button v-if="missing(p).length" :disabled="saving" @click="grant(p,'model')">登记模型处理许可</button>
          <button v-if="!p.display&&!p.internal_missing.length" :disabled="saving" @click="grant(p,'display')">登记对外展示许可</button>
        </template>
      </div>
    </div>
    <template #footer>
      <button v-if="accessError" class="secondary-button" @click="recheck">重新校验</button>
      <button class="secondary-button" @click="adjustMaterials">调整资料</button>
      <button class="primary-button" :disabled="saving" @click="permissionsOpen=false;chat.focus()">返回会话</button>
    </template>
  </el-dialog>
</template>
<style scoped>
.mixed-assistant :deep(.assistant-icon){width:40px;height:40px}
.mixed-assistant :deep(.turn-avatar){width:32px;height:32px}
.permission-note button+button,.access-row button+button{margin-left:8px}
.permission-note{font-size:14px;background:#fff5ec;color:#92460c;padding:8px 12px;border-radius:9px;margin-bottom:6px;overflow-wrap:anywhere}
.permission-note button,.access-row button{text-decoration:underline;margin-right:12px}
.access-list{max-height:55vh;overflow:auto;font-size:14px;color:#234e41;line-height:1.7;overflow-wrap:anywhere}
.access-row{border-top:1px solid #dfebe6;padding:10px 0}
.access-row span{display:block}
.access-target{outline:1px solid #ca823b}
.heading,.choices{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.heading{justify-content:space-between;font-size:16px}
select{width:100%;background:white;color:#255e4b;border:1px solid #cddfd7;border-radius:7px;padding:7px;margin:6px 0}
.group{margin-top:12px;padding-top:10px;border-top:1px solid #dbe9e1}
small{display:block;color:#637a70;font-size:12px}
.item{display:flex;align-items:flex-start;gap:8px;padding:6px;border-radius:7px;overflow-wrap:anywhere;line-height:1.5;margin-top:4px}
.item input{margin:4px 0;accent-color:#126849}
.chosen{background:#e0f0e8}
summary,button:not(.primary-button){cursor:pointer;background:none;color:#126448;font-size:14px;padding:3px}
summary{font-weight:600}
.welcome{margin:clamp(22px,8vh,90px) auto;max-width:620px;padding:0 14px;font-size:15px}
.welcome strong{font-size:23px;color:#134d3e}
.welcome p,.plan p{margin:8px 0 16px}
.welcome .choices{margin:22px 0;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr))}
.choices button{padding:9px 15px;border-radius:9px;font-size:14px}
.welcome button{text-align:left;background:#edf7f2;padding:15px}
.welcome button::after{content:'↗';float:right}
.welcome button:hover{background:#daeee4}
</style>
