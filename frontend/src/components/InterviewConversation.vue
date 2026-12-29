<script setup>
import { computed, ref, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import QualitativeCoding from './QualitativeCoding.vue'
import ProfessionalConversation from './ProfessionalConversation.vue'
// 访谈研究助手形象：由 Vite 以 ?url 方式引用 public 源文件，统一输出到 /assets，
// 本地 dev 与云端部署无需额外的静态目录映射即可加载。
import assistantIcon from '../../public/images/assistants/interview-assistant.png?url'

const props = defineProps({
  projectId:String, request:Function, waitForTask:Function, authorize:Function, options:Array, media:Array, methods:Object, run:Object
})
const selected = defineModel('selected',{type:Array,required:true})
const method = defineModel('method',{type:String,required:true})
const emit = defineEmits(['result','upload','refresh','jump'])
const base = '/projects/' + props.projectId + '/interview'
const sid = ref('')
const messages = ref([])
const sessions = ref([])
const draft = ref('')
const status = ref('')
const error = ref('')
const percent = ref(null)
const intent = ref('auto')
const chat = ref()
const config = ref()
const sources = ref(false)
const advanced = ref({coding_strategy:'auto', epistemological_stance:'',second_coder_available:false,window_max_chars:2200})
const qc = ref()
const transcript = ref(false)
const approved = ref([])
const mediaVersions = computed(()=>props.media.filter(r=>selected.value.includes(r.versionId)))
watch(()=>props.media.map(r=>r.versionId).join(','),async()=>{
  approved.value=[]
  for(const row of props.media) {
    try {
      const response=await props.request('/source-versions/'+row.versionId+'/transcripts')
      if(response.items?.some(t=>t.review_status==='APPROVED' && t.provider!=='mock')) approved.value.push(row.versionId)
    } catch(e){ error.value='读取转写状态失败 · '+e.message }
  }
},{immediate:true})
const live = computed(() => props.run?.output?.skill_run_id ? props.run : null)
const chosen = computed(() => props.options.filter(s => selected.value.includes(s.id)))
let mounted = true
onBeforeUnmount(() => mounted=false)
const post = (url,data) => props.request(url,{method:'POST',body:JSON.stringify(data)})
const readRun = id => props.request('/analysis-runs/'+id)
const refresh = async () => sessions.value = await props.request(base+'/sessions')
const read = id => props.request(base+'/sessions?session_id='+encodeURIComponent(id))
async function busy(text,fn) {
  if (status.value) return
  error.value=''
  status.value=text
  try { await fn() } catch (e) {
    if (e?.message) error.value=e.message
    chat.value?.scroll()
  } finally { status.value=''; percent.value=null }
}
async function load(id,restore=true) {
  const history = id ? await read(id) : []
  if (!mounted) return
  messages.value=history
  sid.value=id
  draft.value=''
  intent.value='auto'
  method.value='auto'
  if(config.value) config.value.open=false
  if (!restore) return
  transcript.value=false
  emit('result',null)
  const last = history.at(-1)
  if(last?.plan?.options) advanced.value={...last.plan.options}

  if(last?.plan && last.plan.parent_id) method.value=last.plan.method
  const entry = history.findLast(m=>m.run_id)
  selected.value = last?.plan?.source_version_ids || last?.source_version_ids || (id ? [] : props.options.map(s=>s.id))
  if (entry && last?.intent!=='clarify' && (!last?.plan || last.plan.parent_id)) await open(entry.run_id,false)
}
async function open(id,scroll=true,code='') {
  const run=await readRun(id)
  if (!mounted) return
  selected.value=[...run.input_versions]
  emit('result',run)
  if (scroll) {
    await nextTick()
    emit('jump',code)
  }
}
function fill(text, mode='auto') {
  draft.value=text
  intent.value=mode
  chat.value?.focus()
}
function send() {
  const message=draft.value.trim()
  if (!message) return
  busy(live.value?'正在核对当前版本与证据…':'正在筛选有效回答并审查方法…',async()=>{
    if(!selected.value.length && !live.value) throw Error('请先选择访谈资料或上传文件。')
    if(mediaVersions.value.length && mediaVersions.value.length!==selected.value.length) throw Error('已审核转写与文档请分开执行。')
    const result=await post(base+'/turns',{message,session_id:sid.value,method:method.value, options:advanced.value,
      transcript:!!mediaVersions.value.length,
      run_id:live.value?.analysis_run_id || '',source_version_ids:selected.value,intent:intent.value})
    if(!mounted) return
    sid.value=result.session_id
    messages.value=result.messages
    const last=result.messages.at(-1)
    if(last.plan) {
      sources.value=false
      selected.value=[...last.plan.source_version_ids]
      transcript.value=false
    }
    config.value.open=last.intent==='clarify'
    if(draft.value.trim()===message && last.intent!=='clarify') draft.value=''
    if(last.intent!=='clarify') intent.value='auto'
    await refresh()
    chat.value?.scroll()
  })
}
function execute(m) {
  const p=m.plan
  busy('正在核对授权…',async()=>{
    if (JSON.stringify(selected.value)!==JSON.stringify(p.source_version_ids)) throw Error('资料已变更，请重新发送分析要求。')
    if (!p.parent_id && method.value!=='auto' && method.value!==p.method) throw Error('分析方法已变更，请调整要求后重新发送。')
    if(p.options && Object.keys(p.options).some(k=>p.options[k]!==advanced.value[k])) throw Error('配置已变更，请调整计划后重新发送。')
    if (p.method!=='extract') await props.authorize()
    if(!mounted) return
    if(p.transcript) {
      transcript.value=true
      emit('result',null)
      await nextTick()
      status.value='正在执行转写分窗编码…'
      await qc.value.execute(p)
      chat.value.scroll()
      return
    }
    status.value='正在分段编码、比较概念并校验引文，完成后将自动保存。'
    let run=await post('/projects/'+props.projectId+'/analysis-runs',{analysis_type:'qualitative',
      research_question:p.question,method:p.method,source_version_ids:p.source_version_ids,parameters:{interview_plan_id:m.id}})
    if(run.task_id) {
      const task=await props.waitForTask(run.task_id,1800000,n=>{
        if(Number.isFinite(n)) {
          status.value='访谈分析'
          percent.value=n
        }
      })
      run=await readRun(task.result_id)
    }
    if(!mounted) return
    messages.value=await read(sid.value)
    emit('result',run)
    emit('refresh')
    await nextTick()
    emit('jump','')
  })
}
watch(()=>props.run, async run=>{
  if(!run?.output?.skill_run_id) return
  selected.value=[...run.input_versions]
  const id=run.output.session_id
  if(!id && sid.value && !messages.value.some(m=>m.run_id===run.analysis_run_id)) await load('',false)
  if(id && (id!==sid.value || !messages.value.some(m=>m.run_id===run.analysis_run_id))) {
    await load(id,false)
    await refresh()
  }
}, {immediate:true})
let pendingQuestion = ""
onMounted(async()=> { await busy('正在加载会话…',async()=>{
  await refresh()
  if(!props.run) {
    selected.value=selected.value.filter(id=>props.options.some(s=>s.id===id))
    if(!selected.value.length) selected.value=props.options.map(s=>s.id)
  }
})
  if(pendingQuestion) {fill(pendingQuestion, 'plan');send()}
})
defineExpose({ prepare(question){pendingQuestion=question}, getSession:()=>sid.value, focus(){chat.value?.focus()} })
</script>

<template>
  <ProfessionalConversation ref="chat" v-model="draft" :current="sid" :sessions="sessions" :messages="messages"
    :assistant-icon="assistantIcon" assistant-name="访谈研究助手"
    :placeholder="live?'继续追问，或输入「补充编码」并说明关注点…':'描述研究问题，例如「用程序化扎根理论分析传承困境」…'"
    :status="status" :percent="percent" :error="error" @send="send" @session="id=>busy('正在切换会话…',()=>load(id))"
    @open="id=>busy('正在读取版本…',()=>open(id))">
    <template #title>访谈研究助手</template>
    <template #materials>
      <div class="materials">
        <h3>当前分析资料</h3>
        <div class="strip"><button @click="sources=!sources">{{ sources?'完成选择':'选择资料' }}</button><button @click="emit('upload')">＋ 上传文件</button></div>
        <label v-for="s in sources?options:chosen" :key="s.id" class="file">
          <input v-model="selected" type="checkbox" :value="s.id" />
          <span>{{ s.label }}<small>已解析 · {{ s.segmentCount }} 片段</small></span>
        </label>
        <label v-for="r in media" :key="r.versionId" class="file">
          <input v-model="selected" type="checkbox" :value="r.versionId" :disabled="!approved.includes(r.versionId)" />
          <span>{{ r.fileName }}<small>{{ approved.includes(r.versionId)?'转写已审核':'请先完成转写、校订和审核' }}</small></span>
        </label>
        <p v-if="!selected.length">请选择已解析的访谈资料，或上传 Markdown、Word 等文档。</p>
        <details ref="config">
          <summary>高级分析配置</summary>
          <label>分析方法与取向<select v-model="method"><option v-for="(name,key) in methods" :key="key" :value="key">{{ name }}</option></select></label>
          <label>编码策略<select v-model="advanced.coding_strategy"><option value="auto">随方法匹配</option><option value="inductive">归纳</option><option value="deductive">演绎</option><option value="hybrid">混合</option></select></label>
          <label>认识论立场<input v-model="advanced.epistemological_stance" type="text" maxlength="180" placeholder="可选" /></label>
          <label><input type="checkbox" v-model="advanced.second_coder_available" /> 有独立第二编码者</label>
          <label v-if="mediaVersions.length || ['auto','procedural_grounded_theory'].includes(method)">分窗字符数（三级编码或转写）<input type="number" min="300" max="45000" v-model.number="advanced.window_max_chars" /></label>
        </details>
      </div>
    </template>
    <template #result>
      <slot name="result" />
      <QualitativeCoding v-if="transcript" ref="qc" embedded :project-id="projectId" :request="request" />
    </template>
    <template #empty>
      <div class="prompts" v-if="!live">
        <div>想从访谈中了解什么？我会先拟定计划，确认后再编码。</div>
        <button @click="fill('请用主题分析归纳反复出现的经验，并查找反例。')">访谈主题分析</button>
        <button @click="fill('请做程序化扎根理论三级编码，逐句比较行动、条件与变化。')">扎根理论编码</button>
        <button @click="fill('请做框架分析，按以下维度比较案例：')">框架分析</button>
      </div>
    </template>
    <template #message="{message:m,last}">
      <div class="plan" v-if="m.plan?.files">
        <strong>{{ m.plan.parent_id?'补充编码计划':'分析计划' }}</strong>
        <dl><dt>分析资料</dt><dd>{{ m.plan.files.join('、') }} · {{ m.plan.count }} 片段<span v-if="m.plan.answers"> · {{ m.plan.answers }} 条有效回答</span></dd>
          <dt>拟用方法</dt><dd>{{ methods[m.plan.method] }}</dd>
          <dt>执行步骤</dt><dd>语料筛选 → {{ m.plan.steps }} → 证据核验</dd>
          <dt>核验要求</dt><dd>逐条对照原文，保留人工审核{{ !m.plan.validated && m.plan.method!=='extract'?'，执行前需确认模型授权':'' }}</dd>
        </dl>
      </div>
      <div v-if="m.codes?.length" class="refs">
        <button v-for="c in m.codes" :key="c" @click="busy('正在定位…',()=>open(m.run_id,true,c))">{{ c }} ↗</button>
      </div>
      <div v-if="last && m.plan" class="actions">
        <button class="primary-button" :disabled="!!status" @click="execute(m)">确认并开始</button>
        <button @click="config.open=true; fill(m.plan.question,m.intent)">调整计划</button>
      </div>
    </template>
    <template #tools>
      <button class="composer-tool" @click="emit('upload')">＋ 上传文件</button>
      <template v-if="live">
        <span class="context">第 {{ live.output.coding_version || 1 }} 版</span>
        <select aria-label="本轮操作" v-model="intent">
          <option value="auto">自动识别</option><option value="question">追问</option>
          <option value="supplement">补充编码</option><option value="plan">重新分析</option>
        </select>
        <button class="composer-tool" @click="fill('请补充编码，重点检查遗漏的独立概念，并重新整合。','supplement')">补充编码</button>
      </template>
      <small v-else>Enter 发送 · Shift + Enter 换行</small>
    </template>
  </ProfessionalConversation>
</template>
<style scoped>
h3 { margin:0; font-size:16px; color:#134839 }
.strip,.refs,.actions { display:flex; flex-wrap:wrap; gap:8px; margin:10px 0 }
.strip button,.actions button:not(.primary-button) { color:#12634a; font-size:14px; background:white; border:1px solid #d0e3da; border-radius:7px; padding:6px 10px }
.file { display:flex; align-items:start; gap:8px; background:#e3f1ea; border-radius:8px; padding:10px; margin-bottom:7px; overflow-wrap:anywhere }
input { accent-color:#087154 }
.file input { margin-top:5px }
small,.context { color:#5b726a; font-size:13px }
.file small,details label { display:block }
details { border-top:1px solid #d7e6df; margin-top:18px; padding:16px 0 }
summary { cursor:pointer; font-size:15px; color:#153f33; font-weight:600 }
details label { margin-top:10px }
select,input:not([type=checkbox]) { background:white; border:1px solid #ccded5; border-radius:7px; padding:7px; max-width:100%; color:#245344 }
details select,input:not([type=checkbox]) { width:100% }
.prompts { padding:20px 18px; background:#f5f8f7; border-radius:12px; font-size:15px }
.prompts button,.refs button { color:#095d43; background:#e1f2e9; padding:8px 13px; margin:14px 8px 0 0; border-radius:8px; font-size:14px }
.plan strong { font-size:17px; color:#145c44 }
dl { display:grid; grid-template-columns:5em 1fr; gap:8px; margin:10px 0 }
dt { color:#557369 }
dd { margin:0; overflow-wrap:anywhere }
</style>
