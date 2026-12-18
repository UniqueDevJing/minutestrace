<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Check, Edit3, FileText, Users, WandSparkles } from '@lucide/vue'
import { api } from '../api'
import VirtualList from '../components/VirtualList.vue'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const route = useRoute()
const router = useRouter()
const id = Number(route.params.id)

const meeting = ref<any>(null)
const segments = ref<any[]>([])
const transcriptVersion = ref<number | null>(null)
const transcriptVersions = ref<any[]>([])
const suggestions = ref<any[]>([])
const editing = ref<number | null>(null)
const draft = ref('')
const segQuery = ref('')
const mergeSource = ref('')
const mergeTarget = ref('')
const error = ref('')
const suggesting = ref(false)

const filteredSegments = computed(() => {
  const q = segQuery.value.trim().toLowerCase()
  if (!q) return segments.value
  return segments.value.filter((item) =>
    `${item.speaker_name || item.speaker_label || ''} ${item.text || ''}`.toLowerCase().includes(q),
  )
})

const speakerLabels = computed(() =>
  Array.from(new Set(segments.value.map((s) => s.speaker_label).filter(Boolean))),
)

const fmt = (ms: number) => `${String(Math.floor(ms / 60000)).padStart(2, '0')}:${String(Math.floor((ms % 60000) / 1000)).padStart(2, '0')}`

async function load() {
  try {
    const [m, t, s] = await Promise.all([
      api(`/meetings/${id}`),
      api(`/meetings/${id}/transcript`),
      api(`/meetings/${id}/speaker-suggestions`, { method: 'POST' }),
    ])
    meeting.value = m
    segments.value = t.items || []
    transcriptVersion.value = t.version
    transcriptVersions.value = t.versions || []
    suggestions.value = s.items || []
  } catch (e: any) {
    error.value = e.message
  }
}

async function suggestWithAi() {
  suggesting.value = true
  error.value = ''
  try {
    suggestions.value = (await api(`/meetings/${id}/speaker-suggestions?use_ai=true`, { method: 'POST' })).items
    toast.success(translate('说话人建议已更新'), translate('采用前请先核对转写标注与模型理由'))
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('生成建议失败'), e.message)
  } finally {
    suggesting.value = false
  }
}

function edit(item: any) {
  editing.value = item.id
  draft.value = item.text
}

async function save(item: any) {
  try {
    await api(`/transcript-segments/${item.id}`, { method: 'PATCH', body: JSON.stringify({ text: draft.value }) })
    editing.value = null
    toast.success(translate('片段已保存'), translate('转写已生成新版本，旧版本仍然保留'))
    await load()
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('保存失败'), e.message)
  }
}

async function rename(label: string, name: string) {
  try {
    await api(`/meetings/${id}/speakers/rename`, {
      method: 'POST',
      body: JSON.stringify({ renames: [{ speaker_label: label, speaker_name: name }] }),
    })
    toast.success(translate('说话人已更新'), `${label} → ${name}`)
    await load()
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('更新失败'), e.message)
  }
}

async function mergeSpeakers() {
  if (!mergeSource.value || !mergeTarget.value || mergeSource.value === mergeTarget.value) return
  try {
    await api(`/meetings/${id}/speakers/merge`, {
      method: 'POST',
      body: JSON.stringify({ source_label: mergeSource.value, target_label: mergeTarget.value }),
    })
    toast.success(translate('说话人已合并'), `${mergeSource.value} → ${mergeTarget.value}`)
    mergeSource.value = ''
    mergeTarget.value = ''
    await load()
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('更新失败'), e.message)
  }
}

/* Evidence links point at #segment-<id>.  With a windowed list the target
   row may not be rendered yet, so the index is resolved and the list is
   asked to scroll to it. */
const anchorIndex = computed(() => {
  const match = /^#segment-(\d+)$/.exec(route.hash || '')
  if (!match) return null
  const target = Number(match[1])
  const index = segments.value.findIndex((item) => item.id === target)
  return index >= 0 ? index : null
})

onMounted(load)
</script>

<template>
  <div v-if="!meeting && !error" class="loading">{{ $t('正在加载转写…') }}</div>
  <div v-else-if="error && !meeting" class="notice error">{{ error }}</div>

  <div v-else>
    <section class="page-heading">
      <div>
        <button class="button compact" @click="router.push(`/meetings/${id}`)"><ArrowLeft :size="16"/>{{ $t('会议详情') }}</button>
        <div class="eyebrow" style="margin-top:24px">{{ $t('Transcript v{p0} / {p1} segments', { p0: transcriptVersion ?? '—', p1: segments.length }) }}</div>
        <h1>{{ meeting.title }}<br>{{ $t('逐字转写') }}</h1>
        <p>{{ $t('修正说话人和文本会生成新的转写版本（当前 v{p0}，共 {p1} 个版本）；旧版本片段保留，已引用证据仍可回溯原文。', { p0:  transcriptVersion ?? '—' , p1:  transcriptVersions.length  }) }}</p>
      </div>
      <div class="detail-actions">
        <button class="button" @click="suggestWithAi" :disabled="suggesting || !segments.length">
          <WandSparkles :size="16"/>{{  suggesting ? $t('正在分析…') : $t('AI 建议说话人')  }}
        </button>
        <button class="button primary" @click="router.push(`/meetings/${id}/minutes`)"><FileText :size="17"/>{{ $t('查看纪要') }}</button>
      </div>
    </section>

    <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>

    <div class="transcript-layout">
      <section class="card">
        <div class="wb-pane-toolbar" style="margin-bottom:10px">
          <input
            v-model="segQuery"
            type="search"
            class="inline-cell-input"
            :placeholder="$t('过滤逐字稿关键词或说话人…')"
            :aria-label="$t('过滤逐字稿关键词或说话人…')"
          />
          <span class="kicker">{{ filteredSegments.length }} / {{ segments.length }}</span>
        </div>
        <div v-if="!filteredSegments.length" class="empty">{{ $t('还没有转写片段。请先上传资料并提交转写任务。') }}</div>
        <VirtualList
          v-else
          :items="filteredSegments"
          :item-height="78"
          :scroll-to-index="anchorIndex"
          height="min(72vh, 720px)"
        >
          <template #default="{ item }">
            <article :id="`segment-${item.id}`" class="segment">
              <span class="time">{{ fmt(item.start_ms) }}</span>
              <span class="speaker">{{ item.speaker_name || item.speaker_label }}</span>
              <textarea
                v-if="editing === item.id"
                v-model="draft"
                :aria-label="$t('编辑转写文本')"
                style="width:100%;min-height:90px"
              />
              <p v-else>{{ item.text }}</p>
              <button v-if="editing === item.id" class="icon-btn" :aria-label="$t('保存')" @click="save(item)"><Check :size="16"/></button>
              <button v-else class="icon-btn" :aria-label="$t('编辑片段 {p0}', { p0: item.id })" @click="edit(item)"><Edit3 :size="15"/></button>
            </article>
          </template>
        </VirtualList>
      </section>

      <aside class="side-sticky">
        <div class="card">
          <header class="card-header">
            <div><div class="kicker">{{ $t('Speaker map') }}</div><h2>{{ $t('说话人') }}</h2></div>
            <Users :size="22"/>
          </header>
          <p>{{ $t('置信度来自转写标注占比或模型证据强度，无证据时标待确认；确认后才会批量更新。') }}</p>
          <div class="speaker-map">
            <label v-for="item in suggestions" :key="item.speaker_label">
              <span>
                <span class="mono" style="font-size:10px">{{ item.speaker_label }}</span>
                <strong style="display:block;margin-top:4px">{{  item.suggested_name || $t('待确认')  }}</strong>
                <small>{{  item.source === 'ai' ? $t('AI 建议') : item.source === 'transcript' ? $t('转写标注') : $t('无证据')  }} · {{  item.confidence == null ? $t('置信度未知') : Math.round(item.confidence * 100) + '%'  }} · {{ item.reason }}</small>
              </span>
              <button class="button compact" :disabled="!item.suggested_name" @click="rename(item.speaker_label, item.suggested_name)">{{ $t('采用') }}</button>
            </label>
          </div>
          <div v-if="speakerLabels.length >= 2" class="wb-merge-box" style="margin-top:14px;padding-top:12px;border-top:1px solid var(--color-border);display:grid;gap:8px">
            <div class="kicker">{{ $t('合并说话人') }}</div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px">
              <select v-model="mergeSource" class="inline-cell-select" :aria-label="$t('源说话人')">
                <option value="">{{ $t('源说话人') }}</option>
                <option v-for="lbl in speakerLabels" :key="lbl" :value="lbl">{{ lbl }}</option>
              </select>
              <select v-model="mergeTarget" class="inline-cell-select" :aria-label="$t('目标说话人')">
                <option value="">{{ $t('目标说话人') }}</option>
                <option v-for="lbl in speakerLabels" :key="lbl" :value="lbl">{{ lbl }}</option>
              </select>
            </div>
            <button class="button compact" :disabled="!mergeSource || !mergeTarget || mergeSource === mergeTarget" @click="mergeSpeakers">{{ $t('确认合并') }}</button>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>
