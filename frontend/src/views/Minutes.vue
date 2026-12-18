<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Download, ExternalLink, FileCheck2, Search } from '@lucide/vue'
import { api, downloadExport } from '../api'
import StatusBadge from '../components/StatusBadge.vue'
import { toast } from '../design/toast'
import { translate } from '../design/i18n'

const route = useRoute()
const router = useRouter()
const id = Number(route.params.id)

const meeting = ref<any>(null)
const minutes = ref<any>(null)
const transcript = ref<any[]>([])
const evidenceMetrics = ref<any>(null)
const decisionUpdates = ref<Record<string, any>>({})
const activeSegmentId = ref<number | null>(null)
const evidenceFilter = ref('')
const busy = ref(false)
const error = ref('')

const fmtMs = (ms: number) => `${String(Math.floor(ms / 60000)).padStart(2, '0')}:${String(Math.floor((ms % 60000) / 1000)).padStart(2, '0')}`

async function load() {
  try {
    const [meetingData, minutesData, transcriptData, metricsData] = await Promise.all([
      api(`/meetings/${id}`),
      api(`/meetings/${id}/minutes`),
      api(`/meetings/${id}/transcript`).catch(() => ({ items: [] })),
      api(`/meetings/${id}/evidence-metrics`).catch(() => null),
    ])
    meeting.value = meetingData
    minutes.value = minutesData.current
    decisionUpdates.value = minutesData.decision_updates || {}
    transcript.value = transcriptData.items || []
    evidenceMetrics.value = metricsData
  } catch (exception: any) {
    error.value = exception.message
  }
}

async function review() {
  busy.value = true
  try {
    const run = await api(`/meetings/${id}/review-runs`, { method: 'POST' })
    toast.success(translate('审校任务已创建'), translate('运行轨迹会实时推送'))
    router.push(`/reviews/${run.id}`)
  } catch (exception: any) {
    error.value = exception.message
    toast.error(translate('创建审校运行失败'), exception.message)
  } finally {
    busy.value = false
  }
}

async function exportFile(format: 'docx' | 'pdf' | 'md') {
  try {
    await downloadExport(id, format)
    toast.success(translate('导出完成'), translate('{p0} 已开始下载', { p0: format.toUpperCase() }))
  } catch (exception: any) {
    error.value = exception.message
    toast.error(translate('导出失败'), exception.message)
  }
}

const sections = (content: any) => [
  { title: translate('议题'), key: 'topics' },
  { title: translate('会议决策'), key: 'decisions' },
  { title: translate('行动项'), key: 'action_items' },
  { title: translate('待确认'), key: 'open_questions' },
  { title: translate('风险'), key: 'risks' },
].map((section) => ({ ...section, items: content?.[section.key] || [] }))

const generationMeta = computed(() => minutes.value?.content?._meta || {})
const sourceLabel = computed(() => generationMeta.value.generation_source === 'model' ? translate('模型生成') : translate('规则回退'))
const sourceTone = computed(() => (generationMeta.value.generation_source === 'model' ? 'success' : 'warning') as 'success' | 'warning')
const evidenceById = computed<Map<number, any>>(() => new Map<number, any>((minutes.value?.evidence || []).map((item: any) => [item.id, item])))
const coverageLabel = computed(() => {
  const ratio = evidenceMetrics.value?.coverage_ratio
  if (typeof ratio !== 'number') return ''
  return translate('证据覆盖 {p0}%', { p0: Math.round(ratio * 100) })
})

const filteredTranscript = computed(() => {
  const q = evidenceFilter.value.trim().toLowerCase()
  const base = transcript.value.length ? transcript.value : (minutes.value?.evidence || [])
  if (!q) return base
  return base.filter((seg: any) =>
    `${seg.speaker_name || seg.speaker_label || ''} ${seg.text || ''}`.toLowerCase().includes(q),
  )
})

function evidencePreview(segmentId: number) {
  const segment = evidenceById.value.get(segmentId)
  return segment ? `${segment.speaker_name || segment.speaker_label}：${segment.text}` : translate('片段已不存在，请人工复核')
}

function focusSegment(segmentId: number) {
  activeSegmentId.value = segmentId
  evidenceFilter.value = ''
  const el = document.getElementById(`wb-seg-${segmentId}`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function decisionUpdate(item: any) {
  const text = String(item?.text || '').trim()
  return text ? decisionUpdates.value[text] : undefined
}

onMounted(load)
</script>

<template>
  <div v-if="!meeting && !error" class="loading">{{ $t('正在加载纪要…') }}</div>
  <div v-else-if="error && !meeting" class="notice error">{{ error }}</div>
  <div v-else>
    <section class="page-heading">
      <div>
        <button class="button compact" @click="router.push(`/meetings/${id}`)">
          <ArrowLeft :size="15" />{{ $t('会议详情') }}
        </button>
        <h1>{{ meeting.title }} · {{ minutes ? `V${minutes.version}` : '—' }}</h1>
      </div>
      <div class="detail-actions">
        <button class="button compact primary" :disabled="busy || !minutes" @click="review">
          <FileCheck2 :size="15" />{{ busy ? $t('正在创建运行…') : $t('启动智能复核') }}
        </button>
        <button class="button compact" :disabled="!minutes" @click="exportFile('docx')"><Download :size="14" />Word</button>
        <button class="button compact" :disabled="!minutes" @click="exportFile('pdf')"><Download :size="14" />PDF</button>
        <button class="button compact" :disabled="!minutes" @click="exportFile('md')"><Download :size="14" />Markdown</button>
      </div>
    </section>

    <div v-if="error" class="notice error" style="margin-bottom:12px">{{ error }}</div>
    <div v-if="!minutes" class="empty">{{ $t('还没有会议纪要。请先在会议详情生成。') }}</div>

    <div v-else class="workbench-split">
      <!-- Left Pane: Minutes & Decisions -->
      <article class="minutes-document workbench-pane">
        <header class="wb-doc-head">
          <div class="wb-meta-row">
            <span class="kicker">{{ meeting.starts_at.slice(0, 10) }} · V{{ minutes.version }}</span>
            <StatusBadge :status="minutes.status" />
            <StatusBadge :label="sourceLabel" :tone="sourceTone" />
            <StatusBadge v-if="coverageLabel" :label="coverageLabel" tone="success" />
            <StatusBadge
              v-if="generationMeta.provider_status && generationMeta.provider_status !== 'success'"
              :label="generationMeta.provider_status === 'unavailable' ? $t('模型未配置或不可用') : $t('模型调用失败')"
              tone="warning"
            />
          </div>
        </header>

        <section>
          <h3>{{ $t('会议摘要') }}</h3>
          <p class="wb-summary-text">{{ minutes.content.summary }}</p>
          <p v-if="generationMeta.generation_source !== 'model'" class="notice warning" style="margin-top:10px">
            {{ $t('本版本由规则流程生成，不代表模型已完成理解；请在人工确认前核对原始转写。') }}
          </p>
        </section>

        <section v-for="section in sections(minutes.content)" :key="section.key">
          <h3>{{ section.title }}</h3>
          <div v-if="!section.items.length" class="notice">{{ $t('暂无{p0}', { p0: section.title }) }}</div>
          <article v-for="(item, index) in section.items" :key="index" class="minutes-item">
            <p v-if="section.key === 'topics'"><strong>{{ item.title }}</strong><br>{{ item.summary }}</p>
            <p v-else>{{ item.text || item.title || item.summary }}</p>
            <p v-if="section.key === 'action_items'" class="wb-item-meta">
              {{ $t('负责人 {p0} · 截止 {p1}', { p0: item.owner || $t('待确认'), p1: item.due || $t('待确认') }) }}
            </p>
            <p v-if="section.key === 'decisions' && decisionUpdate(item)" class="minutes-update">
              {{ $t('⚠ 该决策已于 {p0} 被《{p1}》更新为：{p2}', {
                p0: decisionUpdate(item).superseded_on,
                p1: decisionUpdate(item).meeting_title,
                p2: decisionUpdate(item).text,
              }) }}
            </p>
            <div class="evidence-links">
              <button
                v-for="segmentId in item.evidence_segment_ids"
                :key="segmentId"
                type="button"
                class="wb-cite-btn"
                :title="evidencePreview(segmentId)"
                @click="focusSegment(segmentId)"
              >
                SEG {{ segmentId }}
              </button>
              <RouterLink
                v-if="item.evidence_segment_ids?.length"
                class="wb-open-transcript"
                :to="`/meetings/${id}/transcript#segment-${item.evidence_segment_ids[0]}`"
              >
                {{ $t('打开转写') }} <ExternalLink :size="10" />
              </RouterLink>
            </div>
          </article>
        </section>
      </article>

      <!-- Right Pane: Live Evidence Transcript -->
      <aside class="card workbench-transcript-pane">
        <header class="wb-pane-toolbar">
          <div class="wb-filter-box">
            <Search :size="14" />
            <input
              v-model="evidenceFilter"
              type="search"
              :placeholder="$t('过滤逐字稿关键词或说话人…')"
              :aria-label="$t('过滤逐字稿关键词或说话人…')"
            />
          </div>
          <RouterLink class="button compact" :to="`/meetings/${id}/transcript`">
            {{ $t('完整转写') }}
          </RouterLink>
        </header>

        <div class="wb-transcript-stream">
          <div
            v-for="seg in filteredTranscript"
            :id="`wb-seg-${seg.id}`"
            :key="seg.id"
            class="wb-seg-row"
            :class="{ active: activeSegmentId === seg.id }"
            @click="activeSegmentId = seg.id"
          >
            <div class="wb-seg-head">
              <strong>{{ seg.speaker_name || seg.speaker_label }}</strong>
              <span>{{ fmtMs(seg.start_ms || 0) }} · SEG {{ seg.id }}</span>
            </div>
            <p>{{ seg.text }}</p>
          </div>
          <div v-if="!filteredTranscript.length" class="empty">{{ $t('没有匹配的转写片段') }}</div>
        </div>
      </aside>
    </div>
  </div>
</template>
