<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { CalendarClock, CornerDownLeft, FileText, Search, Settings2, Sparkles } from '@lucide/vue'
import { api } from '../api'
import { translate } from '../design/i18n'

const router = useRouter()
const open = ref(false)
const mode = ref<'search' | 'ask'>('search')
const query = ref('')
const active = ref(0)
const input = ref<HTMLInputElement | null>(null)
const meetings = ref<any[]>([])
const knowledgeHits = ref<any[]>([])
const askBusy = ref(false)
const askResult = ref<any | null>(null)
const askError = ref('')
let searchTimer: number | undefined
let requestToken = 0

interface Command {
  id: string
  label: string
  hint?: string
  icon: unknown
  run: () => void
}

const NAVIGATION: { path: string; label: string; icon: unknown }[] = [
  { path: '/', label: '系统首页', icon: Sparkles },
  { path: '/meetings', label: '会议管理', icon: FileText },
  { path: '/actions', label: '我的行动项', icon: CalendarClock },
  { path: '/assistant/review', label: '纪要自检', icon: Sparkles },
  { path: '/assistant/observability', label: '运行观测', icon: Settings2 },
]

const commands = computed<Command[]>(() => {
  const navigation: Command[] = NAVIGATION.map((item) => ({
    id: `nav:${item.path}`,
    label: translate(item.label),
    icon: item.icon,
    run: () => router.push(item.path),
  }))
  const foundMeetings: Command[] = meetings.value.map((meeting) => ({
    id: `meeting:${meeting.id}`,
    label: meeting.title,
    hint: translate('打开会议'),
    icon: FileText,
    run: () => router.push(`/meetings/${meeting.id}`),
  }))
  const foundHits: Command[] = knowledgeHits.value.map((hit, idx) => ({
    id: `hit:${hit.meeting_id}:${hit.segment_id || idx}`,
    label: hit.snippet || hit.text || hit.meeting_title || '',
    hint: hit.meeting_title || translate('查看纪要'),
    icon: Sparkles,
    run: () => {
      if (hit.segment_id) router.push(`/meetings/${hit.meeting_id}/transcript#segment-${hit.segment_id}`)
      else router.push(`/meetings/${hit.meeting_id}/minutes`)
    },
  }))
  const search = query.value.trim()
  if (!search) return navigation
  return [
    ...foundMeetings,
    ...foundHits,
    ...navigation.filter((item) => item.label.toLowerCase().includes(search.toLowerCase())),
  ]
})

const show = async () => {
  open.value = true
  query.value = ''
  active.value = 0
  meetings.value = []
  knowledgeHits.value = []
  askResult.value = null
  askError.value = ''
  await nextTick()
  input.value?.focus()
}

const hide = () => {
  open.value = false
}

async function searchAll() {
  if (mode.value !== 'search') return
  const term = query.value.trim()
  const token = ++requestToken
  if (!term) {
    meetings.value = []
    knowledgeHits.value = []
    return
  }
  try {
    const [meetingRes, knowRes] = await Promise.all([
      api<any>(`/meetings?query=${encodeURIComponent(term)}&page_size=5`).catch(() => ({ items: [] })),
      term.length >= 2
        ? api<any>(`/knowledge/search?q=${encodeURIComponent(term)}&limit=4`).catch(() => ({ hits: [] }))
        : Promise.resolve({ hits: [] }),
    ])
    if (token !== requestToken) return
    meetings.value = meetingRes.items || []
    knowledgeHits.value = knowRes.hits || []
  } catch {
    if (token === requestToken) {
      meetings.value = []
      knowledgeHits.value = []
    }
  }
}

async function runAsk() {
  const term = query.value.trim()
  if (term.length < 2 || askBusy.value) return
  askBusy.value = true
  askError.value = ''
  try {
    askResult.value = await api<any>('/knowledge/ask', {
      method: 'POST',
      body: JSON.stringify({ question: term, limit: 5 }),
    })
  } catch (e: any) {
    askError.value = e.message || translate('加载失败')
  } finally {
    askBusy.value = false
  }
}

watch(query, () => {
  if (mode.value !== 'search') return
  window.clearTimeout(searchTimer)
  searchTimer = window.setTimeout(() => { void searchAll() }, 180)
  active.value = 0
})

watch(mode, async () => {
  active.value = 0
  await nextTick()
  input.value?.focus()
  if (mode.value === 'search' && query.value.trim()) void searchAll()
})

function move(delta: number) {
  const total = commands.value.length
  if (!total) return
  active.value = (active.value + delta + total) % total
}

function runActive() {
  if (mode.value === 'ask') {
    void runAsk()
    return
  }
  const command = commands.value[active.value]
  if (!command) return
  hide()
  command.run()
}

function jumpCitation(cite: any) {
  hide()
  if (cite.segment_id) router.push(`/meetings/${cite.meeting_id}/transcript#segment-${cite.segment_id}`)
  else router.push(`/meetings/${cite.meeting_id}/minutes`)
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    hide()
    return
  }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    if (open.value) hide()
    else void show()
    return
  }
  if (!open.value) return
  if (mode.value === 'search' && event.key === 'ArrowDown') {
    event.preventDefault()
    move(1)
  } else if (mode.value === 'search' && event.key === 'ArrowUp') {
    event.preventDefault()
    move(-1)
  } else if (event.key === 'Enter') {
    event.preventDefault()
    runActive()
  }
}

onMounted(() => window.addEventListener('keydown', onKeyDown))
onUnmounted(() => {
  window.removeEventListener('keydown', onKeyDown)
  window.clearTimeout(searchTimer)
})

defineExpose({ show })
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="command-overlay" @click.self="hide">
      <div class="command-panel" role="dialog" aria-modal="true" :aria-label="$t('命令面板')">
        <div class="command-input">
          <Sparkles v-if="mode === 'ask'" :size="17" />
          <Search v-else :size="17" />
          <input
            ref="input"
            v-model="query"
            type="text"
            :placeholder="mode === 'ask' ? $t('跨已批准纪要提问，按回车检索…') : $t('搜索会议，或输入命令')"
            :aria-label="mode === 'ask' ? $t('跨已批准纪要提问，按回车检索…') : $t('搜索会议，或输入命令')"
            autocomplete="off"
            spellcheck="false"
          />
          <kbd>ESC</kbd>
        </div>

        <div class="command-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            :aria-selected="mode === 'search'"
            class="command-tab"
            :class="{ active: mode === 'search' }"
            @click="mode = 'search'"
          >{{ $t('搜索与导航') }}</button>
          <button
            type="button"
            role="tab"
            :aria-selected="mode === 'ask'"
            class="command-tab"
            :class="{ active: mode === 'ask' }"
            @click="mode = 'ask'"
          >Ask AI</button>
        </div>

        <ul v-if="mode === 'search'" class="command-list" role="listbox">
          <li
            v-for="(command, index) in commands"
            :key="command.id"
            role="option"
            :aria-selected="index === active"
            :class="{ active: index === active }"
            @mouseenter="active = index"
            @click="hide(); command.run()"
          >
            <component :is="command.icon" :size="16" />
            <span class="command-label">{{ command.label }}</span>
            <small v-if="command.hint">{{ command.hint }}</small>
            <CornerDownLeft v-if="index === active" :size="14" class="command-enter" />
          </li>
          <li v-if="!commands.length" class="command-empty">{{ $t('没有匹配的结果') }}</li>
        </ul>

        <div v-else class="command-ask-body">
          <div v-if="askBusy" class="command-empty">{{ $t('正在检索已批准纪要…') }}</div>
          <div v-else-if="askError" class="notice error">{{ askError }}</div>
          <template v-else-if="askResult">
            <p class="command-ask-answer">{{ askResult.answer || askResult.refusal_reason || $t('没有匹配的结果') }}</p>
            <div v-if="askResult.citations?.length" class="command-citations">
              <button
                v-for="(cite, idx) in askResult.citations"
                :key="idx"
                type="button"
                class="command-cite-pill"
                @click="jumpCitation(cite)"
              >
                <span>{{ cite.meeting_title || `#${cite.meeting_id}` }}</span>
                <span v-if="cite.segment_id">SEG {{ cite.segment_id }}</span>
              </button>
            </div>
          </template>
          <div v-else class="command-empty">{{ $t('输入问题后按回车，仅基于已批准纪要作答') }}</div>
        </div>

        <footer class="command-footer">
          <template v-if="mode === 'search'">
            <span>{{ $t('↑ ↓ 选择') }}</span><span>{{ $t('↵ 打开') }}</span><span>{{ $t('ESC 关闭') }}</span>
          </template>
          <template v-else>
            <span>{{ $t('↵ 提问') }}</span><span>{{ $t('ESC 关闭') }}</span>
          </template>
        </footer>
      </div>
    </div>
  </Teleport>
</template>
