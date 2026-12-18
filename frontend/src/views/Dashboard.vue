<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { currentLocale, translate } from '../design/i18n'
import {
  AlarmClock, ArrowUpRight, CalendarClock, CalendarDays, CheckCircle2, ClipboardCheck, Clock3,
  FileCheck2, Filter, Link2, Plus, ShieldCheck, Sparkles, Timer, UserRound,
} from '@lucide/vue'
import { api } from '../api'
import DonutChart from '../components/DonutChart.vue'
import StatusBadge from '../components/StatusBadge.vue'
import TrendChart from '../components/TrendChart.vue'
import { relativeTime } from '../design/time'
import { toast } from '../design/toast'

const router = useRouter()
const data = ref<any>(null)
/** The decisions of the workspace that a later meeting replaced. */
const decisionUpdates = ref<any[]>([])
const error = ref('')
const loading = ref(false)
const range = ref('30d')
const status = ref('')
const syncedAt = ref<Date | null>(null)
const now = ref(Date.now())
let clockTimer: number | undefined

// The options carry message keys, not finished labels, so that they follow
// the language the reader picked.
const RANGE_KEYS = [
  { key: '7d', label: '近 7 天' },
  { key: '30d', label: '近 30 天' },
  { key: '90d', label: '近 90 天' },
  { key: 'all', label: '全部时间' },
]
const STATUS_KEYS = [
  { key: '', label: '全部状态' },
  { key: 'ended', label: '已完成' },
  { key: 'draft', label: '草稿' },
  { key: 'scheduled', label: '待开始' },
  { key: 'live', label: '进行中' },
  { key: 'archived', label: '已归档' },
]

const RANGE_OPTIONS = computed(() => RANGE_KEYS.map((item) => ({ key: item.key, label: translate(item.label) })))
const STATUS_OPTIONS = computed(() => STATUS_KEYS.map((item) => ({ key: item.key, label: translate(item.label) })))

const rangeLabel = computed(() => translate(RANGE_KEYS.find((item) => item.key === range.value)?.label ?? '近 30 天'))
const freshness = computed(() => relativeTime(syncedAt.value, now.value))

const load = async () => {
  loading.value = true
  try {
    data.value = await api(`/dashboard?range=${encodeURIComponent(range.value)}&status=${encodeURIComponent(status.value)}`)
    syncedAt.value = new Date()
    error.value = ''
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('数据加载失败'), e.message)
  } finally {
    loading.value = false
  }
}

/**
 * The decisions a later meeting replaced.
 *
 * A separate request on purpose: the panel answers a different question
 * than the dashboard summary, and a failure of one must not empty the
 * other.
 */
const loadDecisionUpdates = async () => {
  try {
    const payload = await api('/knowledge/decisions/updates?limit=8')
    decisionUpdates.value = payload.updates || []
  } catch {
    decisionUpdates.value = []
  }
}

onMounted(() => {
  void load()
  void loadDecisionUpdates()
  // The "同步于" label has to keep counting, otherwise it silently lies
  // after the first minute.
  clockTimer = window.setInterval(() => { now.value = Date.now() }, 30000)
})
onUnmounted(() => window.clearInterval(clockTimer))
watch([range, status], load)

const fmt = (value: string) => new Date(value).toLocaleDateString(currentLocale(), { month: '2-digit', day: '2-digit' })
const analytics = computed(() => data.value?.analytics || { meeting_trend: [], meeting_status: [], review_status: [], ai: {} })
const traceability = computed(() => analytics.value.traceability || {
  evidence_coverage: 100, action_items: 0, linked_actions: 0, missing_owner: 0,
  missing_due: 0, pending_review: 0, overdue_actions: 0, due_soon_actions: 0,
})
const coverageStyle = computed(() => ({
  background: `conic-gradient(var(--color-primary) ${traceability.value.evidence_coverage}%, color-mix(in srgb, var(--color-rail-text) 12%, transparent) 0)`,
}))
const trend = computed(() => (analytics.value.meeting_trend || []).map((item: any) => ({ label: item.label, value: Number(item.value) || 0 })))
const meetingStatus = computed(() => analytics.value.meeting_status || [])
const reviewStatus = computed(() => analytics.value.review_status || [])

/* --- the work that is waiting for a human ----------------------------- */

const pending = computed<any[]>(() => data.value?.pending_verification || [])
const pendingCount = computed(() => pending.value.length)

const KIND_LABEL: Record<string, string> = {
  review: '待审校',
  action: '待跟进行动',
  evidence: '待补证据',
}

/** The section a conclusion belongs to, for the evidence rows. */
const FIELD_LABEL: Record<string, string> = {
  decisions: '会议决策',
  topics: '议题',
  risks: '风险',
  open_questions: '待确认',
}

function kindLabel(kind: string) {
  return translate(KIND_LABEL[kind] ?? '待确认')
}

function fieldLabel(field: string) {
  return translate(FIELD_LABEL[field] ?? '待确认')
}

/**
 * The headline of a pending row.
 *
 * The backend sends the subject and the facts separately, so the sentence
 * is composed here in the language the reader picked.
 */
function pendingTitle(row: any) {
  if (row.kind === 'review') {
    return translate('《{p0}》的纪要等待人工确认', { p0: row.title })
  }
  return row.title
}

function pendingDetail(row: any) {
  if (row.kind === 'review') {
    return translate('审校已完成，共 {p0} 轮；确认后才会成为正式纪要', { p0: row.detail?.round ?? 0 })
  }
  if (row.kind === 'action') {
    return translate('《{p0}》：负责人{p1}，截止{p2}', {
      p0: row.detail?.meeting ?? row.meeting_title,
      p1: row.detail?.owner || translate('待确认'),
      p2: row.detail?.due || translate('待确认'),
    })
  }
  return translate('《{p0}》的这条{p1}没有可追溯的转写证据', {
    p0: row.detail?.meeting ?? row.meeting_title,
    p1: fieldLabel(row.detail?.field ?? ''),
  })
}

function openPending(row: any) {
  router.push(row.route)
}
</script>

<template>
  <div v-if="!data && !error" class="loading">{{ $t('正在加载工作区…') }}</div>
  <div v-else-if="error && !data" class="notice error">{{ error }}</div>
  <div v-else class="dashboard-page" :class="{ 'is-loading': loading }">
    <section class="dashboard-heading">
      <div>
        <div class="kicker">{{ $t('Meeting workspace / overview') }}</div>
        <h1>{{ $t('待核验的结论') }}</h1>
        <p>{{ $t('从资料、转写到正式纪要，所有决定都能回到原始片段。') }}</p>
      </div>
      <div class="dashboard-heading-actions">
        <button class="button" @click="router.push('/meetings')"><FileCheck2 :size="16"/>{{ $t('查看会议') }}</button>
        <button class="button primary" @click="router.push('/meetings?create=1')"><Plus :size="17"/>{{ $t('新建会议') }}</button>
      </div>
    </section>

    <!-- The first screen is the work only a person can unblock. -->
    <section class="pending-panel" :aria-label="$t('待核验清单')">
      <header class="pending-panel-header">
        <div>
          <span class="kicker">{{ $t('Needs a human') }}</span>
          <h2>{{ $t('待核验清单') }}</h2>
        </div>
        <span class="pending-count" :class="{ 'is-empty': !pendingCount }">{{ pendingCount }}</span>
      </header>
      <div v-if="!pendingCount" class="pending-empty">
        <ShieldCheck :size="22"/>
        <p>{{ $t('当前没有待核验的内容') }}</p>
      </div>
      <ul v-else class="pending-list">
        <li
          v-for="row in pending"
          :key="row.id"
          class="pending-row"
          :data-severity="row.severity"
        >
          <span class="pending-kind" :data-kind="row.kind">{{ kindLabel(row.kind) }}</span>
          <div class="pending-body">
            <strong>{{ pendingTitle(row) }}</strong>
            <small>{{ pendingDetail(row) }}</small>
          </div>
          <button class="button compact" @click="openPending(row)">
            {{ $t('去处理') }}<ArrowUpRight :size="14"/>
          </button>
        </li>
      </ul>
    </section>

    <section v-if="decisionUpdates.length" class="decision-panel" :aria-label="$t('决策更新')">
      <header class="pending-panel-header">
        <div>
          <span class="kicker">{{ $t('Decision currency') }}</span>
          <h2>{{ $t('已被更新的结论') }}</h2>
        </div>
        <span class="pending-count">{{ decisionUpdates.length }}</span>
      </header>
      <ul class="decision-list">
        <li
          v-for="row in decisionUpdates"
          :key="`${row.meeting_id}-${row.decided_on}-${row.decision_text}`"
          class="decision-row"
          role="button"
          tabindex="0"
          @click="router.push(`/meetings/${row.meeting_id}/minutes`)"
          @keydown.enter="router.push(`/meetings/${row.meeting_id}/minutes`)"
        >
          <div>
            <strong>{{ row.decision_text }}</strong>
            <small>{{ $t('{p0} 的结论已被《{p1}》更新', { p0: row.decided_on, p1: row.replacement_meeting_title }) }}</small>
            <div v-if="row.replacement_text" class="wb-lineage-diff">
              <span class="wb-diff-new">→ {{ row.replacement_text }}</span>
            </div>
          </div>
          <span class="decision-date">{{ row.superseded_on }}</span>
          <ArrowUpRight :size="16"/>
        </li>
      </ul>
    </section>

    <section class="dashboard-filter" :aria-label="$t('数据筛选')">
      <div class="filter-item">
        <CalendarDays :size="16"/><span>{{ $t('数据范围') }}</span>
        <select v-model="range" class="filter-select" :aria-label="$t('数据范围')">
          <option v-for="item in RANGE_OPTIONS" :key="item.key" :value="item.key">{{ item.label }}</option>
        </select>
      </div>
      <div class="filter-item">
        <Filter :size="16"/><span>{{ $t('会议状态') }}</span>
        <select v-model="status" class="filter-select" :aria-label="$t('会议状态')">
          <option v-for="item in STATUS_OPTIONS" :key="item.key" :value="item.key">{{ item.label }}</option>
        </select>
      </div>
      <div class="filter-spacer"/>
      <span class="data-freshness" :title="syncedAt ? syncedAt.toLocaleString(currentLocale()) : ''">
        <span class="pulse-dot"/>{{ $t('数据同步于 {p0}', { p0:  freshness  }) }}</span>
    </section>

    <section class="metric-grid">
      <article class="metric-card metric-blue">
        <div class="metric-icon"><CalendarDays :size="17"/></div>
        <div><span>{{ $t('会议总数') }}</span><strong>{{ data.stats.meetings }}</strong><small>{{ $t('{p0}内的会议', { p0:  rangeLabel  }) }}</small></div>
        <b>{{ Math.max(0, analytics.meeting_growth || 0) }}%</b>
      </article>
      <article class="metric-card metric-green">
        <div class="metric-icon"><CheckCircle2 :size="17"/></div>
        <div><span>{{ $t('纪要完成率') }}</span><strong>{{ analytics.minutes_completion_rate || 100 }}<em>%</em></strong><small>{{ $t('已生成结构化纪要') }}</small></div>
        <b>{{ $t('稳定') }}</b>
      </article>
      <article class="metric-card metric-orange">
        <div class="metric-icon"><Sparkles :size="17"/></div>
        <div><span>{{ $t('待确认纪要') }}</span><strong>{{ traceability.pending_review || 0 }}</strong><small>{{ $t('等待人工确认的版本') }}</small></div>
        <b>{{ $t('需要确认') }}</b>
      </article>
      <article class="metric-card metric-purple">
        <div class="metric-icon"><Clock3 :size="17"/></div>
        <div><span>{{ $t('待跟进行动') }}</span><strong>{{ data.stats.open_actions || 0 }}</strong><small>{{ $t('尚未完成的行动项') }}</small></div>
        <b>{{ $t('需要跟进') }}</b>
      </article>
    </section>

    <section class="traceability-panel">
      <div class="traceability-lead">
        <div class="kicker">{{ $t('Evidence pulse / 兑现状态') }}</div>
        <h2>{{ $t('让会议结论进入下一步，而不是停在纪要里。') }}</h2>
        <p>{{ $t('系统只统计已保存、可回到原始转写的行动项。缺负责人、缺截止时间或未完成人工确认的内容，会在这里留下明确的下一步。') }}</p>
        <button class="button primary" @click="router.push('/meeting-center/minutes')">{{ $t('处理待确认内容') }}<ArrowUpRight :size="15"/></button>
      </div>
      <div class="traceability-score" role="img" :aria-label="$t('行动项证据覆盖率 {p0}%', { p0: traceability.evidence_coverage })">
        <div class="coverage-ring" :style="coverageStyle">
          <div><strong>{{ traceability.evidence_coverage }}<em>%</em></strong><span>{{ $t('证据覆盖') }}</span></div>
        </div>
        <div class="coverage-caption">
          <ShieldCheck :size="16"/>
          <span>{{ $t('{p0} / {p1} 条行动项可回溯', { p0:  traceability.linked_actions , p1:  traceability.action_items  }) }}</span>
        </div>
      </div>
      <div class="traceability-checks">
        <div class="trace-check"><span class="trace-check-icon"><Link2 :size="15"/></span><div><strong>{{ $t('证据链') }}</strong><small>{{ $t('已绑定原始片段') }}</small></div><b>{{ traceability.linked_actions }}</b></div>
        <div class="trace-check"><span class="trace-check-icon warning"><UserRound :size="15"/></span><div><strong>{{ $t('负责人缺口') }}</strong><small>{{ $t('需要人工补齐') }}</small></div><b>{{ traceability.missing_owner }}</b></div>
        <div class="trace-check"><span class="trace-check-icon warning"><CalendarClock :size="15"/></span><div><strong>{{ $t('时间缺口') }}</strong><small>{{ $t('需要补充截止时间') }}</small></div><b>{{ traceability.missing_due }}</b></div>
        <div class="trace-check"><span class="trace-check-icon review"><FileCheck2 :size="15"/></span><div><strong>{{ $t('人工确认') }}</strong><small>{{ $t('修订稿尚未生效') }}</small></div><b>{{ traceability.pending_review }}</b></div>
        <div class="trace-check"><span class="trace-check-icon danger"><AlarmClock :size="15"/></span><div><strong>{{ $t('已逾期') }}</strong><small>{{ $t('截止时间已过') }}</small></div><b>{{ traceability.overdue_actions || 0 }}</b></div>
        <div class="trace-check"><span class="trace-check-icon warning"><Timer :size="15"/></span><div><strong>{{ $t('七日内到期') }}</strong><small>{{ $t('需要提前推进') }}</small></div><b>{{ traceability.due_soon_actions || 0 }}</b></div>
      </div>
    </section>

    <section class="analytics-grid">
      <article class="analytics-card trend-card">
        <header class="analytics-card-header">
          <div><span class="kicker">{{ $t('Meeting rhythm') }}</span><h2>{{ $t('会议节奏') }}</h2></div>
          <span class="chart-legend"><i class="legend-line"/>{{ $t('会议数量') }}</span>
        </header>
        <TrendChart :data="trend" :series-name="$t('会议数量')" :unit="$t('场')" />
      </article>

      <article class="analytics-card donut-card">
        <header class="analytics-card-header">
          <div><span class="kicker">{{ $t('Meeting mix') }}</span><h2>{{ $t('会议状态分布') }}</h2></div>
          <button class="icon-btn" :aria-label="$t('查看会议列表')" @click="router.push('/meetings')"><ArrowUpRight :size="17"/></button>
        </header>
        <DonutChart :data="meetingStatus" height="196px" />
      </article>

      <article class="analytics-card donut-card">
        <header class="analytics-card-header">
          <div><span class="kicker">{{ $t('Review pipeline') }}</span><h2>{{ $t('纪要审核状态') }}</h2></div>
          <button class="icon-btn" :aria-label="$t('查看纪要自检')" @click="router.push('/assistant/review')"><ArrowUpRight :size="17"/></button>
        </header>
        <DonutChart :data="reviewStatus" height="196px" />
      </article>
    </section>

    <section class="dashboard-bottom">
      <article class="analytics-card list-card">
        <header class="analytics-card-header">
          <div><span class="kicker">{{ $t('Recent meetings') }}</span><h2>{{ $t('最近会议') }}</h2></div>
          <button class="text-link" @click="router.push('/meetings')">{{ $t('查看全部') }}<ArrowUpRight :size="14"/></button>
        </header>
        <div class="meeting-list">
          <div
            v-for="meeting in data.meetings"
            :key="meeting.id"
            class="meeting-list-row"
            role="button"
            tabindex="0"
            @click="router.push(`/meetings/${meeting.id}`)"
            @keydown.enter="router.push(`/meetings/${meeting.id}`)"
          >
            <span class="meeting-index">{{ String(meeting.id).padStart(2, '0') }}</span>
            <div>
              <strong>{{ meeting.title }}</strong>
              <small>{{  meeting.participants.join(' · ') || $t('尚未添加参会人')  }}</small>
            </div>
            <span class="meeting-date">{{ fmt(meeting.starts_at) }}</span>
            <StatusBadge :status="meeting.status" />
            <ArrowUpRight :size="16"/>
          </div>
        </div>
      </article>

      <article class="analytics-card list-card action-card">
        <header class="analytics-card-header">
          <div><span class="kicker">{{ $t('Open actions') }}</span><h2>{{ $t('待跟进行动项') }}</h2></div>
          <CheckCircle2 :size="20" class="header-icon"/>
        </header>
        <div v-if="!data.actions.length" class="empty compact-empty">{{ $t('当前没有开放行动项') }}</div>
        <div v-else class="action-list">
          <div
            v-for="item in data.actions"
            :key="item.id"
            class="action-row"
            role="button"
            tabindex="0"
            @click="router.push(`/meetings/${item.meeting_id}/minutes`)"
            @keydown.enter="router.push(`/meetings/${item.meeting_id}/minutes`)"
          >
            <span class="action-check"/>
            <div>
              <strong>{{ item.title }}</strong>
              <small>{{  item.owner || $t('待确认')  }}</small>
            </div>
            <span class="action-due"><Clock3 :size="12"/>{{  item.due || $t('待确认')  }}</span>
          </div>
        </div>
      </article>
    </section>
  </div>
</template>
