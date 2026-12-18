<script setup lang="ts">
import { nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowUpRight, Plus, Search, X } from '@lucide/vue'
import { api } from '../api'
import DataTable from '../components/DataTable.vue'
import StatusBadge from '../components/StatusBadge.vue'
import type { DataTableColumn } from '../design/table'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const route = useRoute()
const router = useRouter()

const meetings = ref<any[]>([])
const query = ref('')
const busy = ref(false)
const error = ref('')
const page = ref(1)
const pages = ref(1)
const total = ref(0)
const pageSize = 20
const modal = ref(route.query.create === '1')
const creating = ref(false)
const searchInput = ref<HTMLInputElement | null>(null)

const form = reactive({
  title: '',
  starts_at: new Date(Date.now() + 3600000).toISOString().slice(0, 16),
  participants: '',
  agenda: '',
})

const columns: DataTableColumn[] = [
  { key: 'title', label: translate('会议'), sortable: true },
  { key: 'starts_at', label: translate('时间'), sortable: true },
  { key: 'participants', label: translate('参会人') },
  { key: 'segment_count', label: translate('证据片段'), sortable: true, align: 'right' },
  { key: 'minutes_version', label: translate('纪要'), sortable: true },
  { key: 'actions', label: '' },
]

async function load() {
  busy.value = true
  error.value = ''
  try {
    const result: any = await api(
      `/meetings?query=${encodeURIComponent(query.value)}&page=${page.value}&page_size=${pageSize}`,
    )
    meetings.value = result.items || []
    pages.value = result.pages || 1
    total.value = result.total || 0
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('会议列表加载失败'), e.message)
  } finally {
    busy.value = false
  }
}

async function create() {
  creating.value = true
  error.value = ''
  try {
    const item = await api('/meetings', {
      method: 'POST',
      body: JSON.stringify({
        title: form.title,
        starts_at: new Date(form.starts_at).toISOString(),
        participants: form.participants.split(/[，,]/).map((v) => v.trim()).filter(Boolean),
        agenda: form.agenda,
      }),
    })
    modal.value = false
    toast.success(translate('会议已创建'), form.title)
    router.push(`/meetings/${item.id}`)
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('创建会议失败'), e.message)
  } finally {
    creating.value = false
  }
}

let timer: number
watch(query, () => {
  window.clearTimeout(timer)
  timer = window.setTimeout(() => {
    if (page.value !== 1) {
      page.value = 1
      return
    }
    void load()
  }, 250)
})
watch(page, load)

watch(() => route.query.create, (val) => {
  if (val === '1') modal.value = true
})
watch(() => route.query.focus, async (val) => {
  if (val === 'search') {
    await nextTick()
    searchInput.value?.focus()
    searchInput.value?.select()
  }
})

onMounted(async () => {
  await load()
  // The ⌘K shortcut routes here with ?focus=search; the cursor has to
  // actually land in the field.
  if (route.query.focus === 'search') {
    await nextTick()
    searchInput.value?.focus()
    searchInput.value?.select()
  }
})

const fmt = (v: string) => new Date(v).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
})
</script>

<template>
  <section class="page-heading">
    <div>
      <div class="eyebrow">{{ $t('Meeting archive') }}</div>
      <h1>{{ $t('会议不是文件夹，') }}<br>{{ $t('是可以追溯的决定。') }}</h1>
      <p>{{ $t('从资料进入到正式纪要，每一步都有明确状态。') }}</p>
    </div>
    <button class="button primary" @click="modal = true"><Plus :size="18"/>{{ $t('创建会议') }}</button>
  </section>

  <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>

  <div class="card" style="margin-bottom:16px; padding:14px 18px; display:flex; align-items:center; gap:10px">
    <Search :size="18" style="color:var(--color-text-muted)"/>
    <input
      ref="searchInput"
      v-model="query"
      :placeholder="$t('按会议名称搜索')"
      :aria-label="$t('按会议名称搜索')"
      style="flex:1;border:0;background:transparent;outline:0;padding:0;min-height:24px"
    />
  </div>

  <DataTable
    :columns="columns"
    :rows="meetings"
    :row-key="(row) => row.id"
    :loading="busy"
    :page="page"
    :pages="pages"
    :total="total"
    :page-size="pageSize"
    :caption="$t('会议列表')"
    :empty-title="$t('没有匹配的会议')"
    :empty-hint="$t('换一个关键词，或创建一场新会议。')"
    clickable
    @page="page = $event"
    @row-click="router.push(`/meetings/${$event.id}`)"
  >
    <template #cell-title="{ row }">
      <strong>{{ row.title }}</strong>
      <small>#{{ row.id }}</small>
      <div style="margin-top:6px"><StatusBadge :status="row.status" /></div>
    </template>
    <template #cell-starts_at="{ row }">
      <span class="mono">{{ fmt(row.starts_at) }}</span>
    </template>
    <template #cell-participants="{ row }">
      {{ (row.participants || []).slice(0, 3).join(' · ') || '—' }}
    </template>
    <template #cell-segment_count="{ row }">
      {{ row.segment_count ?? 0 }}
    </template>
    <template #cell-minutes_version="{ row }">
      <template v-if="row.minutes_version">
        <span class="mono">V{{ row.minutes_version }}</span>
        <div style="margin-top:4px"><StatusBadge :status="row.minutes_status" /></div>
      </template>
      <span v-else style="color:var(--color-text-muted)">{{ $t('待生成') }}</span>
    </template>
    <template #cell-actions="{ row }">
      <button class="icon-btn" :aria-label="$t('打开会议 {p0}', { p0: row.title })" @click.stop="router.push(`/meetings/${row.id}`)">
        <ArrowUpRight :size="16"/>
      </button>
    </template>
  </DataTable>

  <div v-if="modal" class="modal-backdrop" @click.self="modal = false">
    <form class="modal" @submit.prevent="create">
      <header class="card-header">
        <div><div class="kicker">{{ $t('New meeting') }}</div><h2>{{ $t('创建会议') }}</h2></div>
        <button type="button" class="icon-btn" :aria-label="$t('关闭')" @click="modal = false"><X :size="18"/></button>
      </header>
      <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>
      <div class="form-grid">
        <div class="field full">
          <label for="meeting-title">{{ $t('会议名称') }}</label>
          <input id="meeting-title" v-model="form.title" required minlength="2" :placeholder="$t('例如：版本发布评审')"/>
        </div>
        <div class="field">
          <label for="meeting-start">{{ $t('开始时间') }}</label>
          <input id="meeting-start" v-model="form.starts_at" type="datetime-local" required/>
        </div>
        <div class="field">
          <label for="meeting-participants">{{ $t('参会人') }}</label>
          <input id="meeting-participants" v-model="form.participants" :placeholder="$t('林澄，周岚，陈舟')"/>
        </div>
        <div class="field full">
          <label for="meeting-agenda">{{ $t('议程') }}</label>
          <textarea id="meeting-agenda" v-model="form.agenda" :placeholder="$t('本次会议需要确认的问题')"/>
        </div>
      </div>
      <div class="form-actions">
        <button type="button" class="button" @click="modal = false">{{ $t('取消') }}</button>
        <button type="submit" class="button primary" :disabled="creating">{{  creating ? $t('正在创建…') : $t('创建并进入')  }}</button>
      </div>
    </form>
  </div>
</template>
