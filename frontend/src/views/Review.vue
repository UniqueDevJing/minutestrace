<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Bot, Check, GitCompareArrows, ShieldCheck, StopCircle, X } from '@lucide/vue'
import { api } from '../api'
import StatusBadge from '../components/StatusBadge.vue'
import { confirmAction } from '../design/confirm'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const route = useRoute()
const router = useRouter()
const id = Number(route.params.id)
const run = ref<any>(null)
const error = ref('')
const busy = ref('')
let timer: number
let events: EventSource | null = null
let disposed = false

async function load() {
  try { run.value = await api(`/review-runs/${id}`) } catch (e: any) { error.value = e.message }
}

async function connect() {
  if (disposed) return
  events?.close()
  if (!run.value || !['queued', 'running'].includes(run.value.status)) return
  try {
    const stream = await api<{ ticket: string }>(`/review-runs/${id}/events-ticket`, { method: 'POST' })
    if (disposed) return
    events = new EventSource(`/minutestrace/api/review-runs/${id}/events?ticket=${encodeURIComponent(stream.ticket)}`)
  } catch (e: any) { error.value = e.message; return }
  events.addEventListener('run', (event) => {
    try {
      run.value = JSON.parse((event as MessageEvent).data)
      if (!['queued', 'running'].includes(run.value.status)) events?.close()
    } catch { /* keep the last valid run */ }
  })
  events.onerror = () => {
    events?.close()
    if (!disposed) timer = window.setTimeout(async () => { await load(); void connect() }, 2000)
  }
}

async function decide(action: 'approve' | 'reject' | 'cancel' | 'resume') {
  // Approval creates a new official minutes version, so it must never be a
  // single unconfirmed click.
  if (action === 'approve') {
    const confirmed = await confirmAction({
      title: translate('批准这份修订稿？'),
      message: translate('批准后会成为新的正式纪要版本，原版本仍会保留在版本历史里。'),
      confirmLabel: translate('批准修订'),
    })
    if (!confirmed) return
  }
  if (action === 'reject' || action === 'cancel') {
    const confirmed = await confirmAction({
      title: action === 'reject' ? translate('驳回这份修订稿？') : translate('取消这次运行？'),
      message: action === 'reject'
        ? translate('驳回会保留当前正式纪要，候选修订稿会被丢弃。')
        : translate('取消会停止本次审校，已保存的轮次仍可用于恢复。'),
      confirmLabel: action === 'reject' ? translate('驳回') : translate('取消运行'),
      danger: true,
    })
    if (!confirmed) return
  }
  busy.value = action
  try {
    run.value = await api(`/review-runs/${id}/${action}`, {
      method: 'POST',
      body: JSON.stringify({
        reason: action === 'approve' ? translate('人工确认修订稿') : action === 'resume' ? translate('继续未完成的审校') : translate('人工要求保留原版本'),
      }),
    })
    toast.success(
      action === 'approve' ? translate('修订稿已批准') : action === 'reject' ? translate('修订稿已驳回') : action === 'cancel' ? translate('运行已取消') : translate('运行已恢复'),
      action === 'approve' ? translate('新的正式纪要版本已生效') : undefined,
    )
    if (action === 'resume') void connect()
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('操作失败'), e.message)
  } finally {
    busy.value = ''
  }
}

// Approval must never be blind: render the full candidate (summary, topics,
// decisions, action items, open questions, risks), the item-level diff
// against the source version, and the original evidence wording for every
// cited segment before the approve button is reachable.
const candidate = computed(() => {
  const revised = run.value?.revised
  return revised && Object.keys(revised).length ? revised : run.value?.source || {}
})
const sections = computed(() => [
  { key: 'topics', title: translate('议题') },
  { key: 'decisions', title: translate('会议决策') },
  { key: 'action_items', title: translate('行动项') },
  { key: 'open_questions', title: translate('待确认') },
  { key: 'risks', title: translate('风险') },
].map((section) => ({ ...section, items: candidate.value?.[section.key] || [] })))
const evidenceById = computed<Map<number, any>>(
  () => new Map<number, any>((run.value?.evidence || []).map((item: any) => [item.id, item])),
)
const diffSections = computed(() => sections.value
  .map((section) => ({ ...section, diff: run.value?.diff?.[section.key] || { added: [], removed: [] } }))
  .filter((section) => section.diff.added.length || section.diff.removed.length))
const fmt = (ms: number) =>
  `${String(Math.floor(ms / 60000)).padStart(2, '0')}:${String(Math.floor((ms % 60000) / 1000)).padStart(2, '0')}`

/* --- the score, broken down ------------------------------------------- */

/* The dimension names come from the backend so that both languages agree on
   what each dimension means; the labels are resolved here. */
const DIMENSION_LABEL: Record<string, string> = {
  evidence: '证据完整性',
  actionability: '行动项可落实性',
  structure: '结构完整性',
}

const scoreDetail = computed(() => run.value?.score_detail || null)
const scoreTotal = computed(() => {
  const total = scoreDetail.value?.total
  return typeof total === 'number' ? total : Number(run.value?.score ?? 0)
})
const scoreDimensions = computed(() => {
  const detail = scoreDetail.value
  if (!detail?.dimensions?.length) return []
  return detail.dimensions.map((key: string) => {
    const entry = detail[key] || {}
    return {
      key,
      label: translate(DIMENSION_LABEL[key] ?? key),
      score: Number(entry.score ?? 0),
      issues: Number(entry.issues ?? 0),
      weight: Number(entry.weight ?? 0),
      high: Number(entry.high ?? 0),
      medium: Number(entry.medium ?? 0),
      low: Number(entry.low ?? 0),
    }
  })
})

/* --- comparing a second model ----------------------------------------- */

const compareBusy = ref(false)
const comparison = ref<any>(null)
const compareError = ref('')

const DIFF_TYPE_LABEL: Record<string, string> = {
  missing: '对照模型遗漏',
  added: '对照模型新增',
  wording: '措辞差异',
  evidence: '证据差异',
}

const FIELD_LABEL: Record<string, string> = {
  topics: '议题',
  decisions: '会议决策',
  action_items: '行动项',
  open_questions: '待确认',
  risks: '风险',
  summary: '会议摘要',
}

const compareGroups = computed(() => (comparison.value?.diff?.groups || []).map((group: any) => ({
  ...group,
  label: translate(DIFF_TYPE_LABEL[group.type] ?? group.type),
  items: (group.items || []).map((item: any) => ({
    ...item,
    field_label: translate(FIELD_LABEL[item.field] ?? item.field),
  })),
})))

async function runComparison() {
  compareBusy.value = true
  compareError.value = ''
  try {
    comparison.value = await api(`/review-runs/${id}/compare`, { method: 'POST' })
  } catch (e: any) {
    comparison.value = null
    compareError.value = e.message
    toast.error(translate('对照失败'), e.message)
  } finally {
    compareBusy.value = false
  }
}

onMounted(async () => { await load(); void connect() })
onUnmounted(() => { disposed = true; clearTimeout(timer); events?.close() })
</script>

<template>
  <div v-if="!run && !error" class="loading">{{ $t('正在连接 Agent 运行…') }}</div>
  <div v-else-if="error && !run" class="notice error">{{ error }}</div>
  <div v-else>
    <section class="page-heading">
      <div>
        <button class="button compact" @click="router.push(`/meetings/${run.meeting_id}/minutes`)">
          <ArrowLeft :size="16" />{{ $t('返回纪要') }}</button>
        <div class="eyebrow" style="margin-top:24px">{{ $t('Agent run / {p0}', { p0: run.id }) }}</div>
        <h1>{{ $t('先审查，再修订。') }}<br>{{ $t('最后由你确认。') }}</h1>
      </div>
      <StatusBadge :status="run.status" />
    </section>
    <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>
    <div class="run-layout">
      <aside>
        <article class="card">
          <div class="kicker">{{ $t('Quality score') }}</div>
          <div class="run-score">{{ Math.round(scoreTotal) }}</div>
          <p>{{ $t('基于证据完整性、行动项可落实性和结构缺失计算。') }}</p>
          <ul v-if="scoreDimensions.length" class="score-dimensions">
            <li v-for="dimension in scoreDimensions" :key="dimension.key">
              <div class="score-dimension-head">
                <strong>{{ dimension.label }}</strong>
                <span>{{ dimension.score }}</span>
              </div>
              <div class="score-bar"><i :style="{ width: `${dimension.score}%` }"/></div>
              <small>{{ $t('权重 {p0} · 问题 {p1} 个', { p0: dimension.weight, p1: dimension.issues }) }}</small>
            </li>
          </ul>
        </article>
        <article class="card inverted" style="margin-top:16px">
          <ShieldCheck :size="26" />
          <h3 style="margin-top:20px">{{ $t('人类控制边界') }}</h3>
          <p>{{ $t('Agent 只生成候选修订稿。批准前请核对右侧全文、变更差异与每条证据原文；批准操作才会创建新的正式版本。') }}</p>
        </article>
      </aside>
      <main>
        <article class="card">
          <header class="card-header">
            <div><div class="kicker">{{ $t('Execution trace / SSE') }}</div><h2>{{ $t('运行轨迹') }}</h2></div>
            <Bot :size="25" />
          </header>
          <div v-if="!run.steps.length" class="notice">{{ $t('运行已进入队列，等待工作进程领取。') }}</div>
          <div v-else class="timeline">
            <div v-for="step in run.steps" :key="step.id" class="timeline-step">
              <h3>{{  step.node === 'audit' ? $t('审查纪要') : $t('生成修订稿')  }}</h3>
              <p>{{ step.summary }} · {{ step.duration_ms }} ms</p>
            </div>
          </div>
        </article>

        <article v-if="candidate.summary" class="card" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">{{ $t('Candidate revision · full text') }}</div><h2>{{ $t('候选修订全文') }}</h2></div>
            <span class="tag">{{ $t('仅供人工确认') }}</span>
          </header>
          <h3>{{ $t('会议摘要') }}</h3>
          <p>{{ candidate.summary }}</p>
          <p v-if="run.diff?.summary_changed" class="notice warning">{{ $t('摘要与原版本不同，请与下方差异一并核对。') }}</p>
          <section v-for="section in sections" :key="section.key">
            <h3>{{ section.title }}</h3>
            <div v-if="!section.items.length" class="notice">{{ $t('暂无{p0}', { p0:  section.title  }) }}</div>
            <article v-for="(item, index) in section.items" :key="index" class="minutes-item">
              <p v-if="section.key === 'topics'"><strong>{{ item.title }}</strong><br>{{ item.summary }}</p>
              <p v-else>{{ item.text }}</p>
              <p v-if="section.key === 'action_items'" style="font-size:12px;margin-top:7px">{{ $t('负责人 {p0} · 截止 {p1}', { p0:  item.owner || $t('待确认') , p1:  item.due || $t('待确认')  }) }}</p>
              <div v-if="item.evidence_segment_ids?.length" class="evidence-links">
                <RouterLink
                  v-for="segmentId in item.evidence_segment_ids"
                  :key="segmentId"
                  :to="`/meetings/${run.meeting_id}/transcript#segment-${segmentId}`"
                >SEG {{ segmentId }}</RouterLink>
              </div>
              <blockquote
                v-for="segmentId in item.evidence_segment_ids || []"
                :key="`ev-${segmentId}`"
                class="notice"
                style="margin-top:8px"
              >
                <template v-if="evidenceById.get(segmentId)">{{ $t('{p0} · {p1} （转写 v{p2}）：{p3}', { p0:  fmt(evidenceById.get(segmentId).start_ms) , p1:  evidenceById.get(segmentId).speaker_name || evidenceById.get(segmentId).speaker_label , p2:  evidenceById.get(segmentId).version , p3:  evidenceById.get(segmentId).text  }) }}</template>
                <template v-else>{{ $t('证据片段 {p0} 不存在，请勿批准，先重新审校。', { p0:  segmentId  }) }}</template>
              </blockquote>
              <p v-if="!item.evidence_segment_ids?.length" class="notice error" style="margin-top:8px">{{ $t('本条缺少证据引用。') }}</p>
            </article>
          </section>
        </article>

        <article v-if="diffSections.length || run.diff?.summary_changed" class="card" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">{{ $t('Diff vs source version') }}</div><h2>{{ $t('与原版本的差异') }}</h2></div>
          </header>
          <p v-if="run.diff?.summary_changed"><strong>{{ $t('摘要已变更') }}</strong></p>
          <section v-for="section in diffSections" :key="section.key">
            <h3>{{ section.title }}</h3>
            <p v-for="(text, index) in section.diff.added" :key="`a-${index}`" class="notice">{{ $t('＋ 新增：{p0}', { p0:  text  }) }}</p>
            <p v-for="(text, index) in section.diff.removed" :key="`r-${index}`" class="notice error">{{ $t('－ 删除：{p0}', { p0:  text  }) }}</p>
          </section>
        </article>

        <article class="card" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">{{ $t('Model comparison') }}</div><h2>{{ $t('多模型对照') }}</h2></div>
            <button class="button compact" :disabled="compareBusy" @click="runComparison">
              <GitCompareArrows :size="15"/>{{ compareBusy ? $t('正在对照…') : $t('与对照模型比较') }}
            </button>
          </header>
          <p class="notice">{{ $t('对照只做只读分析，不会改写正式纪要。') }}</p>
          <div v-if="compareError" class="notice error">{{ compareError }}</div>
          <template v-if="comparison">
            <div class="compare-models">
              <span>{{ $t('原审校模型') }}<b>{{ comparison.original_model }}</b></span>
              <span>{{ $t('对照模型') }}<b>{{ comparison.compared_model }}</b></span>
            </div>
            <div v-if="!comparison.diff?.total" class="notice">{{ $t('未发现差异') }}</div>
            <section v-for="group in compareGroups" :key="group.type" class="compare-group">
              <h3>{{ group.label }}<span class="tag">{{ group.count }}</span></h3>
              <article v-for="(item, index) in group.items" :key="`${group.type}-${index}`" class="compare-item">
                <div class="compare-item-field">{{ item.field_label }}</div>
                <div class="compare-item-pair">
                  <div>
                    <span class="compare-side">{{ $t('原版本') }}</span>
                    <p>{{ item.original || $t('（无）') }}</p>
                  </div>
                  <div>
                    <span class="compare-side">{{ $t('对照版本') }}</span>
                    <p>{{ item.compared || $t('（无）') }}</p>
                  </div>
                </div>
                <p v-if="item.evidence?.length" class="compare-evidence">
                  {{ $t('证据 {p0}', { p0: item.evidence.join('、') }) }}
                </p>
              </article>
            </section>
          </template>
        </article>

        <article class="card" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">Findings</div><h2>{{ $t('问题清单') }}</h2></div>
            <span class="tag">{{ run.issues.length }} issues</span>
          </header>
          <div v-if="!run.issues.length" class="notice">{{ $t('暂未发现结构化问题。') }}</div>
          <div v-else class="issue-list">
            <div v-for="(issue, index) in run.issues" :key="index" class="issue">
              <strong>{{ issue.field }} / {{ issue.severity }}</strong><span>{{ issue.message }}</span>
            </div>
          </div>
        </article>

        <div v-if="['queued', 'running'].includes(run.status)" class="decision-bar">
          <div><strong>{{ $t('Agent 正在运行') }}</strong><p>{{ $t('状态通过 SSE 持久化推送，离开页面不会中断任务。') }}</p></div>
          <div class="actions">
            <button class="button danger compact" :disabled="!!busy" @click="decide('cancel')">
              <StopCircle :size="15" />{{ $t('取消') }}</button>
          </div>
        </div>
        <div v-else-if="run.status === 'waiting_human'" class="decision-bar">
          <div><strong>{{ $t('修订稿等待确认') }}</strong><p>{{ $t('已核对全文、差异与证据原文后再批准；批准会创建新版本，驳回保留当前正式纪要。') }}</p></div>
          <div class="actions">
            <button class="button compact" :disabled="!!busy" @click="decide('reject')">
              <X :size="15" />{{ $t('驳回') }}</button>
            <button class="button primary compact" :disabled="!!busy" @click="decide('approve')">
              <Check :size="15" />{{ $t('批准修订') }}</button>
          </div>
        </div>
        <div v-else-if="['cancelled', 'failed'].includes(run.status)" class="decision-bar">
          <div><strong>{{ $t('运行可以恢复') }}</strong><p>{{ $t('系统会从已保存的轮次和候选修订继续。') }}</p></div>
          <div class="actions">
            <button class="button primary compact" :disabled="!!busy" @click="decide('resume')">
              <Bot :size="15" />{{ $t('恢复运行') }}</button>
          </div>
        </div>
      </main>
    </div>
  </div>
</template>
