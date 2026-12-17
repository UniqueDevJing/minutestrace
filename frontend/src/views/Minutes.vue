<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Bot, Download, ExternalLink, FileCheck2 } from '@lucide/vue'
import { api, downloadExport } from '../api'
import StatusBadge from '../components/StatusBadge.vue'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const route = useRoute()
const router = useRouter()
const id = Number(route.params.id)

const meeting = ref<any>(null)
const minutes = ref<any>(null)
/** The decisions of this meeting that a later meeting replaced, keyed by
 *  the wording of the original decision. */
const decisionUpdates = ref<Record<string, any>>({})
const busy = ref(false)
const error = ref('')

async function load() {
  try {
    const [meetingData, minutesData] = await Promise.all([
      api(`/meetings/${id}`),
      api(`/meetings/${id}/minutes`),
    ])
    meeting.value = meetingData
    minutes.value = minutesData.current
    decisionUpdates.value = minutesData.decision_updates || {}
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

function evidencePreview(segmentId: number) {
  const segment = evidenceById.value.get(segmentId)
  return segment ? `${segment.speaker_name || segment.speaker_label}：${segment.text}` : translate('片段已不存在，请人工复核')
}

/** The update of this decision, if a later meeting replaced it. */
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
          <ArrowLeft :size="16" />{{ $t('会议详情') }}</button>
        <div class="eyebrow" style="margin-top:24px">Minutes / {{ minutes ? `V${minutes.version}` : 'none' }}</div>
        <h1>{{ $t('结论旁边，') }}<br>{{ $t('就是它的证据。') }}</h1>
        <p>{{ meeting.title }}</p>
      </div>
      <div style="display:flex;gap:9px;flex-wrap:wrap">
        <button class="button" :disabled="!minutes" @click="exportFile('docx')"><Download :size="16" />Word</button>
        <button class="button" :disabled="!minutes" @click="exportFile('pdf')"><Download :size="16" />PDF</button>
        <button class="button" :disabled="!minutes" @click="exportFile('md')"><Download :size="16" />{{ $t('Markdown（含证据原文）') }}</button>
      </div>
    </section>

    <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>
    <div v-if="!minutes" class="empty">{{ $t('还没有会议纪要。请先在会议详情生成。') }}</div>

    <div v-else class="minutes-layout">
      <article class="minutes-document">
        <header>
          <div class="kicker">{{ meeting.starts_at.slice(0, 10) }} · Version {{ minutes.version }}</div>
          <h2 style="font-size:clamp(28px,3.4vw,48px);margin-top:12px">{{ meeting.title }}</h2>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <StatusBadge :status="minutes.status" />
            <StatusBadge :label="sourceLabel" :tone="sourceTone" />
            <StatusBadge
              v-if="generationMeta.provider_status && generationMeta.provider_status !== 'success'"
              :label="generationMeta.provider_status === 'unavailable' ? $t('模型未配置或不可用') : $t('模型调用失败')"
              tone="warning"
            />
          </div>
        </header>

        <section>
          <h3>{{ $t('会议摘要') }}</h3>
          <p style="font-size:18px;color:var(--color-text)">{{ minutes.content.summary }}</p>
          <p v-if="generationMeta.generation_source !== 'model'" class="notice warning" style="margin-top:12px">{{ $t('本版本由规则流程生成，不代表模型已完成理解；请在人工确认前核对原始转写。') }}</p>
        </section>

        <section v-for="section in sections(minutes.content)" :key="section.key">
          <h3>{{ section.title }}</h3>
          <div v-if="!section.items.length" class="notice">{{ $t('暂无{p0}', { p0:  section.title  }) }}</div>
          <article v-for="(item, index) in section.items" :key="index" class="minutes-item">
            <p v-if="section.key === 'topics'"><strong>{{ item.title }}</strong><br>{{ item.summary }}</p>
            <p v-else>{{ item.text || item.title || item.summary }}</p>
            <p v-if="section.key === 'action_items'" style="font-size:12px;margin-top:7px">{{ $t('负责人 {p0} · 截止 {p1}', { p0:  item.owner || $t('待确认') , p1:  item.due || $t('待确认')  }) }}</p>
            <p v-if="section.key === 'decisions' && decisionUpdate(item)" class="minutes-update">
              {{ $t('⚠ 该决策已于 {p0} 被《{p1}》更新为：{p2}', {
                p0: decisionUpdate(item).superseded_on,
                p1: decisionUpdate(item).meeting_title,
                p2: decisionUpdate(item).text,
              }) }}
            </p>
            <div class="evidence-links">
              <RouterLink
                v-for="segmentId in item.evidence_segment_ids"
                :key="segmentId"
                :title="evidencePreview(segmentId)"
                :to="`/meetings/${id}/transcript#segment-${segmentId}`"
              >
                SEG {{ segmentId }} <ExternalLink :size="9" />
              </RouterLink>
            </div>
          </article>
        </section>
      </article>

      <aside class="side-sticky">
        <article class="card review-cta">
          <Bot :size="28" />
          <h2 style="margin-top:28px">{{ $t('让 Agent 找出遗漏，不替你做决定。') }}</h2>
          <p>{{ $t('审校会检查无证据结论、缺少负责人的行动项和内容完整性。修订稿需人工批准。') }}</p>
          <button class="button" :disabled="busy" @click="review">
            <FileCheck2 :size="17" />{{  busy ? $t('正在创建运行…') : $t('启动智能复核')  }}
          </button>
        </article>
        <article class="card" style="margin-top:16px">
          <div class="kicker">{{ $t('Trace contract') }}</div>
          <h3 style="margin-top:12px">{{ $t('证据引用不可伪造') }}</h3>
          <p>{{ $t('每条结论都带有可回到转写的片段链接；生成阶段发现无效引用时会进入人工复核，不会静默通过。') }}</p>
        </article>
      </aside>
    </div>
  </div>
</template>
