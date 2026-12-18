<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { CalendarClock, CheckCheck, ClipboardList, PlayCircle, RotateCcw, Search } from '@lucide/vue'
import { api } from '../api'
import DataTable from '../components/DataTable.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { currentLocale, translate } from '../design/i18n'
import type { BulkAction, DataTableColumn } from '../design/table'
import { toast } from '../design/toast'

/**
 * "What do I still have to do", across every meeting.
 *
 * The per-meeting list answers "what did this meeting decide"; this view
 * answers "what is still open".  The filters are answered by the database,
 * so the pager counts the filtered set and never lies about the total.
 */

const router = useRouter()

const rows = ref<any[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const pages = ref(1)
const loading = ref(false)
const error = ref('')
const busy = ref(false)

const status = ref('')
const owner = ref('')
const due = ref('')
const query = ref('')

const STATUS_KEYS = [
  { value: '', label: '全部状态' },
  { value: 'open', label: '待处理' },
  { value: 'in_progress', label: '进行中' },
  { value: 'done', label: '已完成' },
]
const OWNER_KEYS = [
  { value: '', label: '全部负责人' },
  { value: 'me', label: '只看我的' },
]
const DUE_KEYS = [
  { value: '', label: '全部截止时间' },
  { value: 'overdue', label: '已逾期' },
  { value: 'week', label: '七日内到期' },
  { value: 'none', label: '无截止时间' },
]

const STATUS_OPTIONS = computed(() => STATUS_KEYS.map((item) => ({ value: item.value, label: translate(item.label) })))
const OWNER_OPTIONS = computed(() => OWNER_KEYS.map((item) => ({ value: item.value, label: translate(item.label) })))
const DUE_OPTIONS = computed(() => DUE_KEYS.map((item) => ({ value: item.value, label: translate(item.label) })))

const columns = computed<DataTableColumn[]>(() => [
  { key: 'title', label: translate('行动项'), sortable: false },
  { key: 'meeting_title', label: translate('所属会议'), sortable: false },
  { key: 'owner_name', label: translate('负责人'), sortable: false },
  { key: 'due_date', label: translate('截止时间'), sortable: false },
  { key: 'status', label: translate('状态'), sortable: false, align: 'right' },
])

const fmt = (value: string) =>
  value ? new Date(value).toLocaleDateString(currentLocale(), { month: '2-digit', day: '2-digit' }) : ''

async function load() {
  loading.value = true
  try {
    const params = new URLSearchParams()
    if (status.value) params.set('status', status.value)
    if (owner.value) params.set('owner', owner.value)
    if (due.value) params.set('due', due.value)
    if (query.value.trim()) params.set('query', query.value.trim())
    params.set('page', String(page.value))
    params.set('page_size', String(pageSize.value))
    const payload = await api<any>(`/action-items?${params.toString()}`)
    rows.value = payload.items || []
    total.value = payload.total || 0
    pages.value = payload.pages || 1
    error.value = ''
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('行动项加载失败'), e.message)
  } finally {
    loading.value = false
  }
}

/**
 * Apply one change to many rows.
 *
 * The backend refuses to touch a row outside the caller's visibility and
 * says so in the answer; those rows are reported here instead of being
 * swallowed, because a bulk action that quietly did half the work is worse
 * than one that admits it.
 */
async function applyBulk(nextStatus: string, selected: any[]) {
  const ids = selected.map((row) => row.id).filter((id) => Number.isFinite(id))
  if (!ids.length) return
  busy.value = true
  try {
    const result = await api<any>('/action-items/batch', {
      method: 'PATCH',
      body: JSON.stringify({ ids, status: nextStatus, confirm_fields: true }),
    })
    const updated = Number(result.updated_count || 0)
    const skipped = Number(result.skipped_count || 0)
    if (skipped) {
      toast.error(
        translate('批量完成只处理了 {p0} 项', { p0: updated }),
        translate('{p0} 项因为无权操作被跳过', { p0: skipped }),
      )
    } else {
      toast.success(translate('批量完成已更新 {p0} 项', { p0: updated }), translate('状态已更新'))
    }
    await load()
  } catch (e: any) {
    toast.error(translate('操作失败'), e.message)
  } finally {
    busy.value = false
  }
}

const bulkActions = computed<BulkAction<any>[]>(() => [
  { label: translate('标记为进行中'), run: (rows) => applyBulk('in_progress', rows) },
  { label: translate('标记为已完成'), run: (rows) => applyBulk('done', rows) },
  { label: translate('标记为待处理'), run: (rows) => applyBulk('open', rows) },
])

let queryTimer: number
watch(query, () => {
  window.clearTimeout(queryTimer)
  queryTimer = window.setTimeout(() => {
    page.value = 1
    void load()
  }, 250)
})

watch([status, owner, due], () => {
  page.value = 1
  void load()
})

onMounted(load)
</script>

<template>
  <div class="actions-page">
    <section class="page-heading">
      <div>
        <div class="eyebrow">{{ $t('Action items / across meetings') }}</div>
        <h1>{{ $t('我的行动项') }}</h1>
        <p>{{ $t('行动项只统计已保存、可回溯的记录，缺项会在数据总览单独列出。') }}</p>
      </div>
      <button class="button" @click="load"><RotateCcw :size="16"/>{{ $t('刷新行动项') }}</button>
    </section>

    <section class="dashboard-filter" :aria-label="$t('数据筛选')">
      <div class="filter-item">
        <ClipboardList :size="16"/><span>{{ $t('全部状态') }}</span>
        <select v-model="status" class="filter-select" :aria-label="$t('全部状态')">
          <option v-for="item in STATUS_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
      <div class="filter-item">
        <CheckCheck :size="16"/><span>{{ $t('负责人') }}</span>
        <select v-model="owner" class="filter-select" :aria-label="$t('负责人')">
          <option v-for="item in OWNER_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
      <div class="filter-item">
        <CalendarClock :size="16"/><span>{{ $t('截止时间') }}</span>
        <select v-model="due" class="filter-select" :aria-label="$t('截止时间')">
          <option v-for="item in DUE_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </div>
      <div class="filter-item">
        <Search :size="16"/>
        <input
          v-model="query"
          class="filter-select"
          type="search"
          :placeholder="$t('按会议名称或主题搜索')"
          :aria-label="$t('按会议名称或主题搜索')"
          @keydown.enter="page = 1; load()"
        />
      </div>
      <div class="filter-spacer"/>
    </section>

    <div v-if="error" class="notice error">{{ error }}</div>

    <DataTable
      :columns="columns"
      :rows="rows"
      :row-key="(row: any) => row.id"
      :loading="loading"
      selectable
      :bulk-actions="bulkActions"
      :page="page"
      :pages="pages"
      :total="total"
      :page-size="pageSize"
      :empty-title="$t('当前没有开放行动项')"
      :empty-hint="$t('换一个关键词，或创建一场新会议。')"
      @page="page = $event; load()"
    >
      <template #cell-title="{ row }">
        <div class="action-cell">
          <strong>{{ row.title }}</strong>
          <small v-if="row.needs_confirmation">{{ $t('需要确认') }}</small>
        </div>
      </template>
      <template #cell-meeting_title="{ row }">
        <button class="text-link" @click="router.push(`/meetings/${row.meeting_id}/minutes`)">
          {{ row.meeting_title }}
        </button>
      </template>
      <template #cell-owner_name="{ row }">
        {{ row.owner_name || $t('未分配') }}
      </template>
      <template #cell-due_date="{ row }">
        <span v-if="row.due_date">{{ fmt(row.due_date) }}</span>
        <span v-else>{{ row.due_text || $t('待确认') }}</span>
      </template>
      <template #cell-status="{ row }">
        <StatusBadge :status="row.status" />
      </template>
    </DataTable>
  </div>
</template>
