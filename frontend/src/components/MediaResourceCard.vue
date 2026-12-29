<script setup>
import { computed, ref, watch } from 'vue'
import { Document, Grid, Headset, VideoPlay } from '@element-plus/icons-vue'

const props = defineProps({
  item: { type: Object, required: true },
  busy: Boolean,
  mediaUrl: String,
  thumbnailUrl: String,
  size: String,
  duration: String,
})
const emit = defineEmits(['preview', 'transcribe', 'transcript', 'metadata', 'cloud', 'display', 'remove'])
const kind = computed(() => props.item.media_category)
const av = computed(() => ['audio', 'video'].includes(kind.value))
const playable = computed(() => av.value || kind.value === 'image')
const name = computed(() => props.item.title || props.item.file_name)
const icon = computed(() => kind.value === 'audio' ? Headset : kind.value === 'table' || props.item.source_type === 'questionnaire' ? Grid : Document)
const status = computed(() => {
  const { process_status, probe_engine } = props.item
  if (process_status === 'READY' && probe_engine) {
    return probe_engine === 'unavailable' ? '媒体信息未解析' : '媒体信息已解析'
  }
  return { READY: '已就绪', UPLOADED: '已上传', PROCESSING: '处理中', FAILED: '处理失败', DELETED: '已删除' }[process_status] || '待处理'
})

// 旧图片可能没有派生版本。仅在允许展示且没有缩略图时使用受控原图，
// 已有缩略图请求失败时明确报错，不绕过访问限制。
const original = computed(() => kind.value === 'image' && !props.thumbnailUrl)
const imageUrl = computed(() => props.item.allow_display && ['video', 'image'].includes(kind.value)
  ? props.thumbnailUrl || (original.value ? props.mediaUrl : '') : '')
const state = ref('loading')
const retry = ref(0)
watch(imageUrl, () => { state.value = 'loading' })
const missing = computed(() => props.item.thumbnail_error ? '缩略图生成失败' : '缩略图尚未生成')
</script>

<template>
  <li class="ml-card" :data-kind="kind">
    <div class="ml-thumb">
      <span v-if="playable && !item.allow_display">展示已关闭</span>
      <template v-else-if="imageUrl">
        <img :key="imageUrl + ':' + retry" :src="imageUrl" :alt="name" loading="lazy"
          v-show="state !== 'failed'" @load="state = 'ready'" @error="state = 'failed'" />
        <span v-if="state === 'loading'" class="preview-note">{{ original ? '原图' : '缩略图' }}加载中…</span>
        <button v-if="state === 'failed'" type="button" class="retry" @click="state = 'loading'; retry++">
          {{ original ? '原图' : '缩略图' }}加载失败 · 重试
        </button>
        <button v-if="kind === 'video' && state === 'ready'" class="play" aria-label="预览视频" type="button" @click="emit('preview')">
          <VideoPlay />
        </button>
      </template>
      <span v-else-if="kind === 'video' || kind === 'image'">{{ missing }}</span>
      <component :is="icon" v-else class="file-icon" aria-hidden="true" />
      <span v-if="av && duration" class="ml-duration">{{ duration }}</span>
    </div>
    <div class="ml-card-body">
      <h3 class="ml-card-title" :title="item.file_name && item.file_name !== name ? name + '\n' + item.file_name : name">{{ name }}</h3>
      <div class="ml-card-meta" :title="item.width && item.height ? item.width + ' × ' + item.height : undefined">
        <span>{{ item.category_label }}{{ item.file_suffix ? ' · ' + item.file_suffix.slice(1).toUpperCase() : '' }}</span>
        <span>{{ size }}</span>
      </div>
      <div class="ml-card-flags">
        <span :class="{ bad: item.process_status === 'FAILED' }">{{ status }}</span>
        <span v-if="playable" :class="{ muted: !item.allow_display }">{{ item.allow_display ? (av ? '可播放' : '可预览') : '展示已关闭' }}</span>
        <span :class="{ muted: !item.allow_cloud }">{{ item.allow_cloud ? '已授权出域' : '未授权出域' }}</span>
        <span v-if="item.transcript_count">{{ item.transcript_count }} 版转写</span>
      </div>
      <small v-if="original && imageUrl && state === 'ready'">{{ missing }}，使用原图预览</small>
    </div>
    <div class="ml-card-actions">
      <button v-if="playable" type="button" :disabled="!item.allow_display || !mediaUrl" @click="emit('preview')">{{ kind === 'audio' ? '播放' : '预览' }}</button>
      <button v-else type="button" @click="emit('metadata')">查看元数据</button>
      <button v-if="av" type="button" :disabled="busy" @click="emit('transcribe')">转写</button>
      <button v-if="item.transcript_count" type="button" @click="emit('transcript')">转写稿</button>
      <el-dropdown trigger="click" placement="bottom-end">
        <button type="button" class="more" aria-label="更多操作" title="更多操作">···</button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item v-if="playable" @click="emit('metadata')">元数据</el-dropdown-item>
            <el-dropdown-item :disabled="busy" @click="emit('cloud')">{{ item.allow_cloud ? '撤回出域' : '授权出域' }}</el-dropdown-item>
            <el-dropdown-item :disabled="busy" @click="emit('display')">
              {{ av ? (item.allow_display ? '关闭播放' : '恢复播放') : (item.allow_display ? '关闭展示' : '恢复展示') }}
            </el-dropdown-item>
            <el-dropdown-item divided :disabled="busy" @click="emit('remove')"><span class="delete">删除</span></el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </li>
</template>

<style scoped>
.ml-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: #fff;
  border: 1px solid #E1E8E5;
  border-radius: 10px;
  overflow: hidden;
  font-size: 13px;
}
.ml-thumb {
  position: relative;
  flex: none;
  display: grid;
  place-items: center;
  width: 100%;
  aspect-ratio: 4 / 3;
  overflow: hidden;
  background: #F0F4F2;
  color: var(--muted);
}
.ml-thumb img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }
.file-icon { width: 44px; color: var(--brand); }
.play { position: absolute; display: flex; padding: 0; width: 42px; color: white; border-radius: 50%; background: rgb(12 47 41 / 60%); }
.play svg { width: 100%; }
.ml-duration { position: absolute; bottom: 9px; right: 9px; border-radius: 4px; background: rgb(12 34 30 / 78%); color: white; padding: 2px 6px; font-size: 12px; font-variant-numeric: tabular-nums; }
.preview-note { position: relative; }
.retry { color: var(--brand); background: transparent; }
.ml-card-body { padding: 16px; flex: 1; }
.ml-card-title {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
  margin: 0;
  color: var(--brand-deep);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
  height: 2.9em;
}
.ml-card-meta { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin: 6px 0 12px; color: var(--muted); white-space: nowrap; }
.ml-card-meta span:first-child { overflow: hidden; text-overflow: ellipsis; }
.ml-card-flags { display: flex; flex-wrap: wrap; gap: 5px; }
.ml-card-flags span { padding: 3px 7px; border-radius: 999px; color: var(--brand); background: var(--brand-soft); font-size: 12px; }
.ml-card-flags .muted { background: #f2f5f4; color: #586961; }
.ml-card-flags .bad, .delete { color: #b42318; }
.ml-card-body small { display: block; color: var(--muted); margin-top: 7px; font-size: 12px; }
.ml-card-actions { display: flex; align-items: center; gap: 12px; border-top: 1px solid #E1E8E5; padding: 8px 16px; }
.ml-card-actions button { color: var(--brand); background: transparent; font-size: 13px; padding: 0; min-height: 32px; white-space: nowrap; }
.ml-card-actions button:hover { color: var(--brand-deep); text-decoration: underline; }
.ml-card-actions button:disabled { color: var(--muted-light); cursor: not-allowed; text-decoration: none; }
.ml-card-actions .el-dropdown { margin-left: auto; }
.ml-card-actions .more { width: 30px; font-weight: 700; font-size: 18px; }
.ml-card-actions .more:hover { background: #F0F4F2; border-radius: 6px; text-decoration: none; }
</style>
