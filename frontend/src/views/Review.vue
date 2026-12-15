<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Check, X, StopCircle, ShieldCheck, Bot } from '@lucide/vue'
import { api } from '../api'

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
  busy.value = action
  try {
    run.value = await api(`/review-runs/${id}/${action}`, {
      method: 'POST',
      body: JSON.stringify({
        reason: action === 'approve' ? '人工确认修订稿' : action === 'resume' ? '继续未完成的审校' : '人工要求保留原版本',
      }),
    })
    if (action === 'resume') void connect()
  } catch (e: any) { error.value = e.message } finally { busy.value = '' }
}

const statusText = (v: string) => ({
  queued: '排队中', running: 'Agent 正在复核', waiting_human: '等待人工确认',
  approved: '已批准', rejected: '已驳回', cancelled: '已取消', failed: '运行失败',
} as any)[v] || v

// Approval must never be blind: render the full candidate (summary, topics,
// decisions, action items, open questions, risks), the item-level diff
// against the source version, and the original evidence wording for every
// cited segment before the approve button is reachable.
const candidate = computed(() => {
  const revised = run.value?.revised
  return revised && Object.keys(revised).length ? revised : run.value?.source || {}
})
const sections = computed(() => [
  { key: 'topics', title: '议题' },
  { key: 'decisions', title: '会议决策' },
  { key: 'action_items', title: '行动项' },
  { key: 'open_questions', title: '待确认' },
  { key: 'risks', title: '风险' },
].map((section) => ({ ...section, items: candidate.value?.[section.key] || [] })))
const evidenceById = computed<Map<number, any>>(
  () => new Map<number, any>((run.value?.evidence || []).map((item: any) => [item.id, item])),
)
const diffSections = computed(() => sections.value
  .map((section) => ({ ...section, diff: run.value?.diff?.[section.key] || { added: [], removed: [] } }))
  .filter((section) => section.diff.added.length || section.diff.removed.length))
const fmt = (ms: number) =>
  `${String(Math.floor(ms / 60000)).padStart(2, '0')}:${String(Math.floor((ms % 60000) / 1000)).padStart(2, '0')}`

onMounted(async () => { await load(); void connect() })
onUnmounted(() => { disposed = true; clearTimeout(timer); events?.close() })
</script>

<template>
  <div v-if="!run && !error" class="loading">CONNECTING AGENT RUN…</div>
  <div v-else-if="error && !run" class="notice error">{{ error }}</div>
  <div v-else>
    <section class="page-heading">
      <div>
        <button class="button compact" @click="router.push(`/meetings/${run.meeting_id}/minutes`)">
          <ArrowLeft :size="16" />返回纪要
        </button>
        <div class="eyebrow" style="margin-top:24px">Agent run / {{ run.id }}</div>
        <h1>先审查，再修订。<br>最后由你确认。</h1>
      </div>
      <span :class="['status', run.status === 'failed' ? 'failed' : run.status === 'waiting_human' ? 'warning' : '']">
        {{ statusText(run.status) }}
      </span>
    </section>
    <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>
    <div class="run-layout">
      <aside>
        <article class="card">
          <div class="kicker">Quality score</div>
          <div class="run-score">{{ Math.round(run.score) }}</div>
          <p>基于证据完整性、行动项可落实性和结构缺失计算。</p>
        </article>
        <article class="card dark" style="margin-top:16px">
          <ShieldCheck :size="26" />
          <h3 style="margin-top:20px">人类控制边界</h3>
          <p>Agent 只生成候选修订稿。批准前请核对右侧全文、变更差异与每条证据原文；批准操作才会创建新的正式版本。</p>
        </article>
      </aside>
      <main>
        <article class="card paper">
          <header class="card-header">
            <div><div class="kicker">Execution trace / SSE</div><h2>运行轨迹</h2></div>
            <Bot :size="25" />
          </header>
          <div v-if="!run.steps.length" class="notice">运行已进入队列，等待工作进程领取。</div>
          <div v-else class="timeline">
            <div v-for="step in run.steps" :key="step.id" class="timeline-step">
              <h3>{{ step.node === 'audit' ? '审查纪要' : '生成修订稿' }}</h3>
              <p>{{ step.summary }} · {{ step.duration_ms }} ms</p>
            </div>
          </div>
        </article>

        <article v-if="candidate.summary" class="card paper" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">Candidate revision · full text</div><h2>候选修订全文</h2></div>
            <span class="tag">仅供人工确认</span>
          </header>
          <h3>会议摘要</h3>
          <p>{{ candidate.summary }}</p>
          <p v-if="run.diff?.summary_changed" class="notice warning">摘要与原版本不同，请与下方差异一并核对。</p>
          <section v-for="section in sections" :key="section.key">
            <h3>{{ section.title }}</h3>
            <div v-if="!section.items.length" class="notice">暂无{{ section.title }}</div>
            <article v-for="(item, index) in section.items" :key="index" class="minutes-item">
              <p v-if="section.key === 'topics'"><strong>{{ item.title }}</strong><br>{{ item.summary }}</p>
              <p v-else>{{ item.text }}</p>
              <p v-if="section.key === 'action_items'" style="font-size:12px;margin-top:7px">
                负责人 {{ item.owner || '待确认' }} · 截止 {{ item.due || '待确认' }}
              </p>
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
                <template v-if="evidenceById.get(segmentId)">
                  {{ fmt(evidenceById.get(segmentId).start_ms) }} ·
                  {{ evidenceById.get(segmentId).speaker_name || evidenceById.get(segmentId).speaker_label }}
                  （转写 v{{ evidenceById.get(segmentId).version }}）：{{ evidenceById.get(segmentId).text }}
                </template>
                <template v-else>证据片段 {{ segmentId }} 不存在，请勿批准，先重新审校。</template>
              </blockquote>
              <p v-if="!item.evidence_segment_ids?.length" class="notice error" style="margin-top:8px">
                本条缺少证据引用。
              </p>
            </article>
          </section>
        </article>

        <article v-if="diffSections.length || run.diff?.summary_changed" class="card paper" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">Diff vs source version</div><h2>与原版本的差异</h2></div>
          </header>
          <p v-if="run.diff?.summary_changed"><strong>摘要已变更</strong></p>
          <section v-for="section in diffSections" :key="section.key">
            <h3>{{ section.title }}</h3>
            <p v-for="(text, index) in section.diff.added" :key="`a-${index}`" class="notice">＋ 新增：{{ text }}</p>
            <p v-for="(text, index) in section.diff.removed" :key="`r-${index}`" class="notice error">－ 删除：{{ text }}</p>
          </section>
        </article>

        <article class="card" style="margin-top:16px">
          <header class="card-header">
            <div><div class="kicker">Findings</div><h2>问题清单</h2></div>
            <span class="tag">{{ run.issues.length }} issues</span>
          </header>
          <div v-if="!run.issues.length" class="notice">暂未发现结构化问题。</div>
          <div v-else class="issue-list">
            <div v-for="(issue, index) in run.issues" :key="index" class="issue">
              <strong>{{ issue.field }} / {{ issue.severity }}</strong><span>{{ issue.message }}</span>
            </div>
          </div>
        </article>

        <div v-if="['queued', 'running'].includes(run.status)" class="decision-bar">
          <div><strong>Agent 正在运行</strong><p>状态通过 SSE 持久化推送，离开页面不会中断任务。</p></div>
          <div class="actions">
            <button class="button danger compact" :disabled="!!busy" @click="decide('cancel')">
              <StopCircle :size="15" />取消
            </button>
          </div>
        </div>
        <div v-else-if="run.status === 'waiting_human'" class="decision-bar">
          <div><strong>修订稿等待确认</strong><p>已核对全文、差异与证据原文后再批准；批准会创建新版本，驳回保留当前正式纪要。</p></div>
          <div class="actions">
            <button class="button compact" style="color:white" :disabled="!!busy" @click="decide('reject')">
              <X :size="15" />驳回
            </button>
            <button class="button primary compact" :disabled="!!busy" @click="decide('approve')">
              <Check :size="15" />批准修订
            </button>
          </div>
        </div>
        <div v-else-if="['cancelled', 'failed'].includes(run.status)" class="decision-bar">
          <div><strong>运行可以恢复</strong><p>系统会从已保存的轮次和候选修订继续。</p></div>
          <div class="actions">
            <button class="button primary compact" :disabled="!!busy" @click="decide('resume')">
              <Bot :size="15" />恢复运行
            </button>
          </div>
        </div>
      </main>
    </div>
  </div>
</template>
