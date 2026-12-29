<script setup>
import { ref, computed, nextTick } from 'vue'
import BrandLogo from './BrandLogo.vue'
import AnalysisMarkdown from './AnalysisMarkdown.vue'
import ChatComposer from './ChatComposer.vue'
import AnalysisTaskStatus from './AnalysisTaskStatus.vue'

const draft = defineModel({type:String, required:true})
const props = defineProps({ messages:Array, sessions:Array, current:String, status:String, error:String, percent:Number, placeholder:String, assistantIcon:String, assistantName:String })
const emit = defineEmits(['session','send','open'])
const input = ref()
const expanded = ref(false)
const visible = computed(() => expanded.value ? props.messages : props.messages.slice(-4))
const end = ref()
const drawer = ref(false)
defineExpose({
  focus() { input.value?.focus() },
  async showMaterials() {
    drawer.value=true
    await nextTick()
    const pane=end.value?.closest('.split')?.querySelector('aside')
    const target=pane?.querySelector('.access-target') || pane?.querySelector('.chosen')
    if(target)target.scrollIntoView({block:'center'})
  },
  async scroll() { await nextTick(); end.value?.scrollIntoView({block:"end"}) }
})
</script>
<template>
  <section class="pro">
    <header>
      <strong>
        <img v-if="assistantIcon" class="assistant-icon" :src="assistantIcon" :alt="assistantName||'研究助手'" decoding="async" />
        <BrandLogo v-else icon class="pro-icon" />
        <slot name="title" />
      </strong>
      <button class="toggle secondary-button" @click="drawer=!drawer">资料与配置</button>
      <select :value="current" aria-label="历史会话" :disabled="!!status" @change="drawer=false; expanded=false; emit('session',$event.target.value)">
        <option value="">历史会话</option>
        <option v-for="s in sessions" :key="s.id" :value="s.id">{{ s.title }}</option>
      </select>
      <button class="primary-button" :disabled="!!status" @click="drawer=false; expanded=false; emit('session','')">＋ 新建会话</button>
    </header>
    <div class="split">
    <aside :class="{drawer}"><slot name="materials" /></aside>
    <div class="dialogue" @click="drawer=false">
    <div class="turns">

    <button v-if="messages.length>4" class="link" @click="expanded=!expanded">{{ expanded?'收起较早消息':'查看较早的 '+(messages.length-4)+' 条消息' }}</button>
    <slot v-if="!messages.length" name="empty" />
    <article v-for="m in visible" :key="m.id" :class="m.role">
      <div v-if="m.role==='user'" class="bubble">{{ m.content }}</div>
      <template v-else>
        <img v-if="assistantIcon" class="turn-avatar" :src="assistantIcon" :alt="assistantName||'研究助手'" decoding="async" />
        <div class="content">
          <AnalysisMarkdown v-if="!m.plan?.files" :text="m.content" />
          <button class="link" v-if="m.run_id && m.intent==='result'" :disabled="!!status" @click="emit('open',m.run_id)">查看本版结果 ↗</button>
          <slot name="message" :message="m" :last="m.id===messages.at(-1)?.id" />
        </div>
      </template>
    </article>
    <div ref="end"></div>
    <slot name="result" />
    </div>
    <div class="dock">
      <slot name="notice" />
      <AnalysisTaskStatus :percent="percent" :status="status" :error="error" />
      <ChatComposer ref="input" v-model="draft" :disabled="!!status" :placeholder="placeholder" @send="emit('send')">
        <slot name="tools" />
      </ChatComposer>
    </div>
    </div></div>
  </section>
</template>
<style scoped>
.pro { display:flex; flex-direction:column; flex:1; min-height:0; border:1px solid #d7e7df; border-radius:14px; padding:16px; container-type:inline-size; font-size:14px; line-height:1.7; color:#26463c }
header,header strong { min-width:0; display:flex; align-items:center; gap:10px; flex-wrap:wrap }
header { padding-bottom:14px }
header button { font-size:14px; padding:8px 14px }
header select { font-size:14px }
.turns :deep(.analysis-result-card) { margin-top:18px; padding:12px 0 0; border:0; border-top:1px solid #deebe5 }
header strong { min-width:0; font-size:20px; margin-right:auto; color:#144e3c; gap:12px }
header strong .pro-icon { width:28px; height:28px }
/* 访谈研究助手：透明背景卡通形象，1:1 展示，不裁切、不加底 */
.assistant-icon { display:block; flex:0 0 auto; width:48px; height:48px; object-fit:contain }
.turn-avatar { display:block; flex:0 0 auto; width:36px; height:36px; object-fit:contain; margin-top:2px }
select { border:1px solid #d2e5db; border-radius:7px; background:white; max-width:230px; padding:7px; color:inherit }
article { overflow-wrap:anywhere }
.assistant { display:flex; align-items:flex-start; gap:12px }
.assistant .content { flex:1; min-width:0; padding:8px 15px; border-left:3px solid #9ccbb5; border-radius:0 9px 9px 0; background:#f7fbf9 }
.bubble { margin-left:auto; max-width:85%; width:fit-content; padding:9px 15px; background:#e6f4eb; border-radius:12px 12px 2px 12px; white-space:pre-wrap }
.link { background:none; color:#18694f; font-size:14px; text-align:left; padding:3px 0 }
.pro :deep(.el-textarea__inner) { font-size:15px; line-height:1.7 }
.pro :deep(.composer-tools) { flex-wrap:wrap; gap:8px }
.pro :deep(.composer-tool) { font-size:13px }
.split { position:relative; display:grid; grid-template-columns:minmax(245px,28fr) minmax(0,72fr); gap:18px; min-height:0; flex:1 }
aside { padding:16px; background:#f2f8f5; border-radius:10px; overflow:auto; min-height:0 }
.dialogue { display:flex; flex-direction:column; min-height:0; min-width:0 }
.turns { overflow:auto; flex:1; min-height:0; padding:0 6px 12px 0; scroll-padding:8px; overscroll-behavior:contain }
.turns > * + * { margin-top:14px }
.dock { padding-top:10px }
.dock :deep(.composer) { border-radius:12px; border-color:#8ab7a7; padding:12px }
.dock :deep(.send-button) { width:36px; height:34px; border-radius:9px }
.toggle { display:none }
@container (max-width:800px) {
 .split { grid-template-columns:minmax(0,1fr) }
 aside { display:none }
 aside.drawer { display:block; position:absolute; inset:0 auto 0 0; z-index:3; width:min(330px,90%); box-shadow:6px 5px 30px #103f3026 }
 .toggle { display:block }
 header strong { font-size:16px }
 header select { max-width:120px }
}
</style>
