<script setup>
import AnalysisMarkdown from './AnalysisMarkdown.vue'
defineProps({title:String, method:String, review:String, question:String, version:Number})
</script>
<template>
  <div class="analysis-result-card">
    <div class="result-head"><div><span class="header-eyebrow">{{ method }}<template v-if="version"> · 第 {{ version }} 版</template></span><h3>{{ title }}</h3></div><span class="status-pill pending">{{ review }}</span></div>
    <details class="run-question"><summary>{{ question?.slice(0,64) || '未填写研究问题' }}{{ question?.length > 64 ? '…' : '' }}</summary><AnalysisMarkdown :text="question" /></details>
    <slot />
    <div class="analysis-result-actions"><slot name="actions"/></div>
  </div>
</template>
