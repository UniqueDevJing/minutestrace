<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { CalendarClock, CornerDownLeft, FileText, Search, Settings2, Sparkles } from '@lucide/vue'
import { api } from '../api'
import { translate } from '../design/i18n'

/**
 * The command palette.
 *
 * Two kinds of entry: the places you can go, and the meetings you can open.
 * The meeting search runs against the same endpoint as the meeting list, so
 * it finds exactly the meetings the list would -- no second index, no
 * client-side approximation.
 */

const router = useRouter()
const open = ref(false)
const query = ref('')
const active = ref(0)
const input = ref<HTMLInputElement | null>(null)
const meetings = ref<any[]>([])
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
  const found: Command[] = meetings.value.map((meeting) => ({
    id: `meeting:${meeting.id}`,
    label: meeting.title,
    hint: translate('打开会议'),
    icon: FileText,
    run: () => router.push(`/meetings/${meeting.id}`),
  }))
  const search = query.value.trim()
  if (!search) return navigation
  return [...found, ...navigation.filter((item) => item.label.toLowerCase().includes(search.toLowerCase()))]
})

const show = async () => {
  open.value = true
  query.value = ''
  active.value = 0
  meetings.value = []
  await nextTick()
  input.value?.focus()
}

const hide = () => {
  open.value = false
}

async function searchMeetings() {
  const term = query.value.trim()
  const token = ++requestToken
  if (!term) {
    meetings.value = []
    return
  }
  try {
    const payload = await api<any>(`/meetings?query=${encodeURIComponent(term)}&page_size=8`)
    // A slow answer for an old term must not overwrite a newer one.
    if (token !== requestToken) return
    meetings.value = payload.items || []
  } catch {
    if (token === requestToken) meetings.value = []
  }
}

watch(query, () => {
  window.clearTimeout(searchTimer)
  searchTimer = window.setTimeout(() => { void searchMeetings() }, 180)
  active.value = 0
})

function move(delta: number) {
  const total = commands.value.length
  if (!total) return
  active.value = (active.value + delta + total) % total
}

function runActive() {
  const command = commands.value[active.value]
  if (!command) return
  hide()
  command.run()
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
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    move(1)
  } else if (event.key === 'ArrowUp') {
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
          <Search :size="17"/>
          <input
            ref="input"
            v-model="query"
            type="text"
            :placeholder="$t('搜索会议，或输入命令')"
            :aria-label="$t('搜索会议，或输入命令')"
            autocomplete="off"
            spellcheck="false"
          />
          <kbd>ESC</kbd>
        </div>
        <ul class="command-list" role="listbox">
          <li
            v-for="(command, index) in commands"
            :key="command.id"
            role="option"
            :aria-selected="index === active"
            :class="{ active: index === active }"
            @mouseenter="active = index"
            @click="hide(); command.run()"
          >
            <component :is="command.icon" :size="16"/>
            <span class="command-label">{{ command.label }}</span>
            <small v-if="command.hint">{{ command.hint }}</small>
            <CornerDownLeft v-if="index === active" :size="14" class="command-enter"/>
          </li>
          <li v-if="!commands.length" class="command-empty">{{ $t('没有匹配的结果') }}</li>
        </ul>
        <footer class="command-footer">
          <span>{{ $t('↑ ↓ 选择') }}</span><span>{{ $t('↵ 打开') }}</span><span>{{ $t('ESC 关闭') }}</span>
        </footer>
      </div>
    </div>
  </Teleport>
</template>
