<script setup>
import { computed } from 'vue'
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'

const props = defineProps({ text: [String, Array, Object, Number] })
const md = new MarkdownIt({ html: false, breaks: true, linkify: false })
md.disable('image')
const hidden = '此段为未解析的结构化数据，请重新分析或核对原始结果。'
const html = computed(() => {
  if (typeof props.text !== 'string' && typeof props.text !== 'number') return hidden
  let value = String(props.text).trim().replace(/\r\n?/g, '\n')
  if (/^\s*(?:\{|\[\s*[{"\[])/.test(value)) return hidden
  if (value.startsWith('[')) {
    try { if (Array.isArray(JSON.parse(value))) return hidden } catch { /* Markdown link or citation */ }
  }
  value = value.replace(/\\r\\n|\\n/g, '\n')
    .replace(/<(script|style|iframe|object)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, '')
    .replace(/<\/?(?:img|svg|embed|input|video|audio|canvas|math)\b[^>]*>/gi, '')
    .replace(/!?\[([^\]]*)\]\(\s*(?:javascript|data|vbscript):[^\n]*/gi, '$1')
    .replace(/^```(?:markdown|md)\s*\n([\s\S]*?)\n```$/i, '$1')
    .replace(/```(?:json)?\s*[\[{][\s\S]*?```/gi, hidden)
    .replace(/\{\s*"[^"]+"\s*:[\s\S]*?\}(?:\s*\])?/g, hidden)
    .replace(/\[?\b(?:ev|src|seg|sv|ar|ts|tr|prj|sr|tseg|dv|ds|cs)_[a-zA-Z0-9_-]+\b\]?/g, '')
    .replace(/`?(?:evidence_ids?|segment_id|source_version_id|source_id|content_hash|review_status|locator|views|open_code_ids|skill_run_id)`?/gi, '来源记录')
    .replace(/<br\s*\/?>/gi, (m, i, s) => s.slice(s.lastIndexOf('\n', i) + 1, i).includes('|') ? ' ' : '\n')
  return DOMPurify.sanitize(md.render(value), {
    ALLOWED_TAGS: 'p br strong b em s hr h1 h2 h3 h4 h5 h6 ol ul li blockquote table thead tbody tr th td a'.split(' '),
    ALLOWED_ATTR: ['href', 'start'],
  })
})
</script>

<template>
  <div class="analysis-md" v-html="html"></div>
</template>

<style scoped>
.analysis-md { line-height:1.7; font-size:15px; color:var(--text); overflow-wrap:anywhere; min-width:0; }
.analysis-md :deep(:is(h1,h2,h3,h4,h5,h6)) { margin:1.3em 0 .55em; font-size:16px; color:var(--brand-deep); line-height:1.5; }
.analysis-md :deep(:is(h1,h2)) { font-size:18px; }
.analysis-md :deep(p) { margin:.45em 0; font-size:inherit; line-height:inherit; }
.analysis-md :deep(:is(ul,ol)) { padding-left:1.6em; list-style:revert; }
.analysis-md :deep(blockquote) { border-left:3px solid #90c9b1; margin:12px 0; padding:6px 14px; background:#f4f9f6; }
.analysis-md :deep(table) { display:block; max-width:100%; overflow-x:auto; border-collapse:collapse; margin:14px 0; }
.analysis-md :deep(:is(td,th)) { min-width:88px; text-align:left; vertical-align:top; padding:9px 12px; border:1px solid #deebe5; white-space:normal; font-size:14px; }
.analysis-md :deep(th) { background:#f0f7f3; }
.analysis-md :deep(:first-child) { margin-top:0; }
</style>
