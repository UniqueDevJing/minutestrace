<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Download, Eye, Radio, RefreshCw, Search, ShieldCheck, SlidersHorizontal, UserRound } from '@lucide/vue'
import { api, downloadExport } from '../api'
import DataTable from '../components/DataTable.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { confirmAction } from '../design/confirm'
import { useJobStream } from '../design/job-stream'
import { assetKindLabel, purposeLabel, statusLabel } from '../design/status'
import type { DataTableColumn } from '../design/table'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const route = useRoute()
const router = useRouter()

const mode = computed(() => String(route.meta.module || 'minutes'))
// Message keys, not finished titles: the map is built once, so a title
// translated here would stay in one language for the whole session.
const titleMap: Record<string, string> = {
  minutes: 'AI会议纪要',
  materials: '会议资料',
  transcription: '转写任务',
  review: '纪要自检',
  observability: '运行观测',
  models: 'AI模型配置',
  prompts: 'Prompt模板',
  departments: '部门管理',
  employees: '员工账号管理',
}
const title = computed(() => translate(titleMap[mode.value] || '会议中心'))
const subtitle = computed(() => ({
  minutes: translate('每一份纪要都带版本、状态和证据引用。'),
  materials: translate('上传的录音、文档与转写文本，按会议归集。'),
  transcription: translate('转写任务的排队、执行与重试情况。'),
  review: translate('Agent 审校运行的轮次、评分与问题清单。'),
  observability: translate('后台任务与模型调用的真实耗时。'),
  models: translate('各用途的模型与接口配置。'),
  prompts: translate('提示词模板的版本历史。'),
  departments: translate('组织结构与部门编码。'),
  employees: translate('账号、职位与部门归属。'),
}[mode.value] || ''))

const query = ref('')
const status = ref('')
const items = ref<any[]>([])
const loading = ref(false)
const error = ref('')
const modelItems = ref<any[]>([])
const promptItems = ref<any[]>([])
const orgItems = ref<any[]>([])
const deadLetters = ref<any[]>([])
const auditEntries = ref<any[]>([])
const page = ref(1)
const pages = ref(1)
const total = ref(0)
const pageSize = 20
const busyKey = ref('')

const listModes = ['minutes', 'materials', 'transcription', 'review', 'observability']
const isPaged = computed(() => ['minutes', 'materials', 'transcription', 'review'].includes(mode.value))
const variablesLabel = (vars: string[]) => (vars || []).map((v) => `{{${v}}}`).join(' · ') || translate('无变量')

/* Each list mode has its own status vocabulary.  The filter only appears
   where the backend can actually answer it. */
const statusOptions = computed<{ value: string; label: string }[] | null>(() => {
  if (mode.value === 'minutes') {
    return [
      { value: '', label: translate('全部状态') },
      { value: 'draft', label: translate('待生成') },
      { value: 'waiting_human', label: translate('待人工确认') },
      { value: 'approved', label: translate('已确认') },
    ]
  }
  if (mode.value === 'transcription') {
    return [
      { value: '', label: translate('全部状态') },
      { value: 'queued', label: translate('排队中') },
      { value: 'running', label: translate('处理中') },
      { value: 'succeeded', label: translate('已完成') },
      { value: 'failed', label: translate('失败') },
    ]
  }
  if (mode.value === 'review') {
    return [
      { value: '', label: translate('全部状态') },
      { value: 'queued', label: translate('排队中') },
      { value: 'running', label: translate('复核中') },
      { value: 'waiting_human', label: translate('待人工确认') },
      { value: 'approved', label: translate('已批准') },
      { value: 'rejected', label: translate('已驳回') },
      { value: 'failed', label: translate('运行失败') },
    ]
  }
  return null
})

const supportsSearch = computed(() => ['minutes', 'materials', 'transcription', 'review'].includes(mode.value))

const columns = computed<DataTableColumn[]>(() => {
  switch (mode.value) {
    case 'materials':
      return [
        { key: 'title', label: translate('资料名称'), sortable: true },
        { key: 'meeting', label: translate('所属会议') },
        { key: 'kind', label: translate('类型') },
        { key: 'size', label: translate('大小'), align: 'right' },
        { key: 'created', label: translate('上传时间') },
        { key: 'actions', label: translate('操作') },
      ]
    case 'transcription':
      return [
        { key: 'title', label: translate('任务'), sortable: true },
        { key: 'meeting', label: translate('会议') },
        { key: 'status', label: translate('状态'), sortable: true },
        { key: 'progress', label: translate('进度') },
        { key: 'attempt', label: translate('尝试'), align: 'right' },
        { key: 'updated', label: translate('更新时间') },
      ]
    case 'review':
      return [
        { key: 'title', label: translate('会议'), sortable: true },
        { key: 'status', label: translate('状态'), sortable: true },
        { key: 'round', label: translate('轮次'), align: 'right' },
        { key: 'score', label: translate('评分'), align: 'right' },
        { key: 'issues', label: translate('问题数'), align: 'right' },
        { key: 'actions', label: translate('操作') },
      ]
    case 'observability':
      return [
        { key: 'type', label: translate('类型') },
        { key: 'target', label: translate('模型 / 任务') },
        { key: 'status', label: translate('状态') },
        { key: 'duration', label: translate('耗时'), align: 'right' },
        { key: 'tokens', label: 'Token', align: 'right' },
        { key: 'time', label: translate('时间') },
      ]
    case 'departments':
    case 'employees':
      return [
        { key: 'title', label: translate('名称') },
        { key: 'code', label: translate('编码 / 账号') },
        { key: 'role', label: translate('角色 / 职位') },
        { key: 'department', label: translate('部门') },
        { key: 'status', label: translate('状态') },
      ]
    default:
      return [
        { key: 'title', label: translate('会议主题'), sortable: true },
        { key: 'media', label: translate('音视频资料') },
        { key: 'status', label: translate('状态'), sortable: true },
        { key: 'progress', label: translate('生成进度') },
        { key: 'model', label: translate('生成模型') },
        { key: 'creator', label: translate('创建人') },
        { key: 'actions', label: translate('操作') },
      ]
  }
})

const modeEndpoint: Record<string, string> = {
  minutes: '/meeting-center/minutes',
  materials: '/meeting-center/materials',
  transcription: '/meeting-center/transcription',
  review: '/assistant/runs',
  observability: '/assistant/observability',
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    if (modeEndpoint[mode.value]) {
      const params = new URLSearchParams()
      if (supportsSearch.value && query.value.trim()) params.set('query', query.value.trim())
      if (statusOptions.value && status.value) params.set('status', status.value)
      if (isPaged.value) {
        params.set('page', String(page.value))
        params.set('page_size', String(pageSize))
      }
      const suffix = params.toString()
      const result: any = await api(modeEndpoint[mode.value] + (suffix ? `?${suffix}` : ''))
      items.value = result.items || result.jobs || []
      if (isPaged.value) {
        pages.value = result.pages || 1
        total.value = result.total || 0
      } else {
        pages.value = 1
        total.value = 0
      }
      if (mode.value === 'observability') {
        items.value = (result.jobs || [])
          .map((x: any) => ({ ...x, row_type: 'job' }))
          .concat((result.ai_calls || []).map((x: any) => ({ ...x, row_type: 'ai' })))
        const [dlRes, auditRes] = await Promise.all([
          api<any>('/meeting-center/dead-letters?limit=10').catch(() => ({ items: [] })),
          api<any>('/audit?page=1&page_size=10').catch(() => ({ items: [] })),
        ])
        deadLetters.value = dlRes.items || []
        auditEntries.value = auditRes.items || []
      }
    } else if (mode.value === 'models') {
      modelItems.value = (await api('/admin/models')).items || []
    } else if (mode.value === 'prompts') {
      promptItems.value = (await api('/admin/prompts')).items || []
    } else if (mode.value === 'departments') {
      orgItems.value = (await api('/admin/departments')).items || []
    } else if (mode.value === 'employees') {
      orgItems.value = (await api('/admin/employees')).items || []
    }
  } catch (e: any) {
    error.value = e.message || translate('加载失败')
    toast.error(translate('加载失败'), e.message || translate('加载失败'))
  } finally {
    loading.value = false
  }
}

async function selfCheck(row: any) {
  busyKey.value = `review-${row.meeting_id}`
  try {
    await api(`/meetings/${row.meeting_id}/review-runs`, { method: 'POST' })
    toast.success(translate('已提交自检'), translate('会议 #{p0} 的审校任务已进入队列', { p0: row.meeting_id }))
    await load()
  } catch (e: any) {
    toast.error(translate('提交自检失败'), e.message)
  } finally {
    busyKey.value = ''
  }
}

async function archive(row: any) {
  const confirmed = await confirmAction({
    title: translate('归档这场会议？'),
    message: translate('「{p0}」将变为已归档状态。归档后它不再出现在默认视图里，资料与纪要仍然保留。', { p0: row.title }),
    confirmLabel: translate('归档'),
    danger: true,
  })
  if (!confirmed) return
  busyKey.value = `archive-${row.meeting_id}`
  try {
    await api(`/meetings/${row.meeting_id}`, {
      method: 'PATCH',
      body: JSON.stringify({ status: 'archived' }),
    })
    toast.success(translate('已归档'), row.title)
    await load()
  } catch (e: any) {
    toast.error(translate('归档失败'), e.message)
  } finally {
    busyKey.value = ''
  }
}

async function saveModel(row: any) {
  busyKey.value = `model-${row.purpose}`
  try {
    await api(`/admin/models/${row.purpose}`, {
      method: 'PUT',
      body: JSON.stringify({
        model: row.model, base_url: row.base_url, provider: row.provider, enabled: row.enabled,
      }),
    })
    toast.success(translate('配置已保存'), purposeLabel(row.purpose))
    await load()
  } catch (e: any) {
    toast.error(translate('保存失败'), e.message)
  } finally {
    busyKey.value = ''
  }
}

async function exportFile(row: any, format: 'docx' | 'pdf') {
  busyKey.value = `export-${row.meeting_id}-${format}`
  try {
    await downloadExport(row.meeting_id, format)
    toast.success(translate('导出完成'), translate('{p0} 已开始下载', { p0: format.toUpperCase() }))
  } catch (e: any) {
    toast.error(translate('导出失败'), e.message)
  } finally {
    busyKey.value = ''
  }
}

function refresh() {
  void load()
}

/* --- the live job state ------------------------------------------------ */

/**
 * The table is refreshed from the stream, not from a poll.
 *
 * The stream sends only the jobs whose state changed, so the row that is
 * already on screen is patched in place: a status that flips is visible in
 * well under a second, and the rest of the page is not re-rendered.
 */
const stream = useJobStream((jobs) => {
  if (!jobs.length || !items.value.length) return
  const byId = new Map<number, any>()
  for (const row of items.value) {
    if (row.row_type === 'ai') continue
    byId.set(row.id, row)
  }
  let touched = false
  for (const job of jobs) {
    const row = byId.get(job.id)
    if (!row) continue
    if (row.status !== job.status || row.progress !== job.progress) touched = true
    row.status = job.status
    row.progress = job.progress
    row.attempt = job.attempt
    row.error = job.error
    row.updated_at = job.updated_at
  }
  if (touched) items.value = [...items.value]
})

const needsJobStream = (m: string) => m === 'transcription' || m === 'observability'

watch([mode, query, status], () => {
  page.value = 1
  void load()
})
watch(mode, (m) => {
  if (needsJobStream(m)) void stream.connect()
  else stream.stop()
})
watch(page, load)
onMounted(() => {
  void load()
  if (needsJobStream(mode.value)) void stream.connect()
})
onUnmounted(() => stream.stop())

const fmtSize = (bytes: number) => (bytes > 1048576
  ? `${(bytes / 1048576).toFixed(1)} MB`
  : `${Math.ceil((bytes || 0) / 1024)} KB`)
const fmtTime = (value?: string) => (value ? value.slice(0, 16).replace('T', ' ') : '—')
</script>

<template>
  <section class="module-page">
    <header class="module-heading">
      <div>
        <div class="eyebrow">{{ mode === 'observability' ? 'OPERATIONS / OBSERVABILITY' : 'MEETING CENTER / CONTROL' }}</div>
        <h1>{{ title }}</h1>
        <p>{{ subtitle }}</p>
      </div>
      <div class="module-heading-actions">
        <span
          class="live-indicator"
          :data-live="stream.connected.value"
          :title="stream.connected.value ? $t('实时状态已连接') : $t('实时状态未连接')"
        >
          <Radio :size="15"/>{{ stream.connected.value ? $t('实时') : $t('重连中') }}
        </span>
        <button class="button" @click="refresh"><RefreshCw :size="16"/>{{ $t('刷新') }}</button>
      </div>
    </header>

    <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>

    <section v-if="listModes.includes(mode)" class="module-card">
      <div v-if="supportsSearch || statusOptions" class="module-toolbar">
        <label v-if="supportsSearch" class="module-search">
          <Search :size="16"/>
          <input v-model="query" :placeholder="$t('按会议名称或主题搜索')" :aria-label="$t('搜索')"/>
        </label>
        <select v-if="statusOptions" v-model="status" :aria-label="$t('状态筛选')">
          <option v-for="option in statusOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
        <button v-if="supportsSearch || statusOptions" class="button compact" @click="query = ''; status = ''">
          <SlidersHorizontal :size="15"/>{{ $t('重置') }}</button>
      </div>

      <DataTable
        :columns="columns"
        :rows="items"
        :row-key="(row) => row.meeting_id ?? row.id ?? `${row.row_type}-${row.id}`"
        :loading="loading"
        :page="page"
        :pages="pages"
        :total="total"
        :page-size="pageSize"
        :caption="$t('{p0}列表', { p0: title })"
        :empty-title="$t('暂无数据')"
        :empty-hint="$t('当前筛选条件下没有记录。')"
        @page="page = $event"
      >
        <!-- minutes -->
        <template #cell-title="{ row }">
          <strong>{{ row.title }}</strong>
          <small>#{{ row.meeting_id }} · {{ statusLabel(row.meeting_status) }}</small>
        </template>
        <template #cell-media="{ row }">
          {{ row.audio_file }}
          <small>{{ $t('{p0} 个资料', { p0:  row.asset_count  }) }}</small>
        </template>
        <template #cell-status="{ row }">
          <StatusBadge :status="row.status" />
        </template>
        <template #cell-progress="{ row }">
          <div class="progress-cell">
            <i :style="{ '--value': `${row.progress || 0}%` }"/>
            <span>{{ row.progress || 0 }}%</span>
          </div>
        </template>
        <template #cell-model="{ row }">{{ row.model }}</template>
        <template #cell-creator="{ row }">
          {{ row.creator }}
          <small>{{ fmtTime(row.created_at) }}</small>
        </template>
        <template #cell-actions="{ row }">
          <div class="module-actions">
            <button @click="router.push(`/meetings/${row.meeting_id}`)"><Eye :size="14"/>{{ $t('详情') }}</button>
            <button @click="router.push(`/meetings/${row.meeting_id}/minutes`)">{{ $t('修订') }}</button>
            <button :disabled="busyKey === `review-${row.meeting_id}`" @click="selfCheck(row)">
              <ShieldCheck :size="14"/>{{ $t('Agent自检') }}</button>
            <button :disabled="busyKey.startsWith('export')" @click="exportFile(row, 'docx')"><Download :size="14"/>Word</button>
            <button :disabled="busyKey.startsWith('export')" @click="exportFile(row, 'pdf')">PDF</button>
            <button class="danger" :disabled="busyKey === `archive-${row.meeting_id}`" @click="archive(row)">{{ $t('归档') }}</button>
          </div>
        </template>

        <!-- materials -->
        <template #cell-meeting="{ row }">{{ row.meeting_title || '—' }}</template>
        <template #cell-kind="{ row }">{{ assetKindLabel(row.kind) }}</template>
        <template #cell-size="{ row }">{{ fmtSize(row.size_bytes) }}</template>
        <template #cell-created="{ row }">{{ fmtTime(row.created_at) }}</template>

        <!-- transcription -->
        <template #cell-attempt="{ row }">{{ row.attempt }}/{{ row.max_attempts }}</template>
        <template #cell-updated="{ row }">{{ fmtTime(row.updated_at) }}</template>

        <!-- review -->
        <template #cell-round="{ row }">{{ row.current_round }}/{{ row.max_rounds }}</template>
        <template #cell-score="{ row }">{{ Math.round(row.score || 0) }}</template>
        <template #cell-issues="{ row }">{{ row.issues?.length || 0 }}</template>

        <!-- observability -->
        <template #cell-type="{ row }">{{  row.row_type === 'ai' ? $t('AI调用') : $t('后台任务')  }}</template>
        <template #cell-target="{ row }">
          {{ row.row_type === 'ai' ? `${purposeLabel(row.purpose)} · ${row.model}` : row.kind }}
        </template>
        <template #cell-duration="{ row }">{{ row.duration_ms || 0 }} ms</template>
        <template #cell-tokens="{ row }">{{ (row.prompt_tokens || 0) + (row.completion_tokens || 0) }}</template>
        <template #cell-time="{ row }">{{ fmtTime(row.created_at || row.updated_at) }}</template>

        <!-- organization -->
        <template #cell-code="{ row }">{{ row.code || row.username || '—' }}</template>
        <template #cell-role="{ row }">{{ row.title || row.role || '—' }}</template>
        <template #cell-department="{ row }">{{ row.department_name || '—' }}</template>
      </DataTable>
      <div v-if="mode === 'observability' && (deadLetters.length || auditEntries.length)" class="wb-gov-grid">
        <div v-if="deadLetters.length" class="card">
          <header class="card-header">
            <h3>{{ $t('死信队列') }}</h3>
            <span class="kicker">{{ deadLetters.length }}</span>
          </header>
          <ul class="wb-gov-list">
            <li v-for="dl in deadLetters" :key="dl.id">
              <strong>#{{ dl.id }} · {{ dl.kind }}</strong>
              <small>{{ dl.error || '—' }}</small>
            </li>
          </ul>
        </div>
        <div v-if="auditEntries.length" class="card">
          <header class="card-header">
            <h3>{{ $t('安全审计日志') }}</h3>
            <span class="kicker">{{ auditEntries.length }}</span>
          </header>
          <ul class="wb-gov-list">
            <li v-for="au in auditEntries" :key="au.id">
              <strong>{{ au.action }} · {{ au.target_type }}#{{ au.target_id }}</strong>
              <small>{{ fmtTime(au.occurred_at) }} · {{ au.outcome }}</small>
            </li>
          </ul>
        </div>
      </div>
    </section>

    <section v-else-if="mode === 'models'" class="module-grid">
      <article v-for="row in modelItems" :key="row.purpose" class="module-card config-card">
        <header>
          <div><div class="eyebrow">{{ purposeLabel(row.purpose) }}</div><h2>{{ row.model }}</h2></div>
          <StatusBadge :label="row.enabled ? $t('启用') : $t('停用')" :tone="row.enabled ? 'success' : 'danger'"/>
        </header>
        <label>{{ $t('服务商') }}<input v-model="row.provider"/></label>
        <label>{{ $t('接口地址') }}<input v-model="row.base_url"/></label>
        <footer>
          <button class="button primary compact" :disabled="busyKey === `model-${row.purpose}`" @click="saveModel(row)">{{ $t('保存配置') }}</button>
          <span class="mono">{{ $t('更新于 {p0}', { p0:  fmtTime(row.updated_at)  }) }}</span>
        </footer>
      </article>
    </section>

    <section v-else-if="mode === 'prompts'" class="module-grid">
      <article v-for="row in promptItems" :key="row.id" class="module-card prompt-card">
        <header>
          <div><div class="eyebrow">{{ purposeLabel(row.purpose) }} · V{{ row.version }}</div><h2>{{ row.name }}</h2></div>
          <StatusBadge :label="row.enabled ? $t('当前版本') : $t('历史版本')" :tone="row.enabled ? 'success' : 'neutral'"/>
        </header>
        <textarea v-model="row.template" rows="8" :aria-label="$t('{p0} 模板内容', { p0: row.name })"/>
        <footer>
          <span>{{ variablesLabel(row.variables) }}</span>
          <button class="button compact" @click="router.push('/admin')">{{ $t('进入版本管理') }}</button>
        </footer>
      </article>
    </section>

    <section v-else class="module-card">
      <div class="module-toolbar">
        <span class="eyebrow">{{ mode === 'departments' ? 'ORGANIZATION / DEPARTMENTS' : 'ORGANIZATION / EMPLOYEES' }}</span>
        <span>{{ $t('{p0} 条记录', { p0:  orgItems.length  }) }}</span>
      </div>
      <DataTable
        :columns="columns"
        :rows="orgItems"
        :row-key="(row) => row.id"
        :loading="loading"
        :caption="mode === 'departments' ? $t('部门列表') : $t('员工列表')"
        :empty-title="$t('暂无记录')"
      >
        <template #cell-title="{ row }">
          <UserRound :size="15" style="display:inline"/>
          {{ row.name || row.display_name }}
        </template>
        <template #cell-status="{ row }">
          <StatusBadge :label="row.enabled ? $t('启用') : $t('停用')" :tone="row.enabled ? 'success' : 'danger'"/>
        </template>
      </DataTable>
      <div v-if="mode === 'observability' && (deadLetters.length || auditEntries.length)" class="wb-gov-grid">
        <div v-if="deadLetters.length" class="card">
          <header class="card-header">
            <h3>{{ $t('死信队列') }}</h3>
            <span class="kicker">{{ deadLetters.length }}</span>
          </header>
          <ul class="wb-gov-list">
            <li v-for="dl in deadLetters" :key="dl.id">
              <strong>#{{ dl.id }} · {{ dl.kind }}</strong>
              <small>{{ dl.error || '—' }}</small>
            </li>
          </ul>
        </div>
        <div v-if="auditEntries.length" class="card">
          <header class="card-header">
            <h3>{{ $t('安全审计日志') }}</h3>
            <span class="kicker">{{ auditEntries.length }}</span>
          </header>
          <ul class="wb-gov-list">
            <li v-for="au in auditEntries" :key="au.id">
              <strong>{{ au.action }} · {{ au.target_type }}#{{ au.target_id }}</strong>
              <small>{{ fmtTime(au.occurred_at) }} · {{ au.outcome }}</small>
            </li>
          </ul>
        </div>
      </div>
    </section>
  </section>
</template>
