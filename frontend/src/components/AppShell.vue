<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  Activity, Bot, Building2, ClipboardCheck, ClipboardList, FileAudio, FileText, HelpCircle, Home, Menu,
  MessagesSquare, Plus, Search, Settings2, SlidersHorizontal, Users, X,
} from '@lucide/vue'
import { logout as logoutSession, session } from '../api'
import ThemeSwitch from './ThemeSwitch.vue'
import LocaleSwitch from './LocaleSwitch.vue'
import CommandPalette from './CommandPalette.vue'
import HelpDialog from './HelpDialog.vue'
import { translate } from '../design/i18n'

const router = useRouter()
const mobileOpen = ref(false)
const helpOpen = ref(false)
const palette = ref<InstanceType<typeof CommandPalette> | null>(null)

// Message keys, not finished titles: the map is built once, so a title
// translated here would stay in one language for the whole session.
const sectionTitles: Record<string, string> = {
  '/meeting-center/management': '会议管理',
  '/meeting-center/materials': '会议资料',
  '/meeting-center/transcription': '转写任务',
  '/meeting-center/minutes': 'AI会议纪要',
  '/assistant/review': '纪要自检',
  '/assistant/observability': '运行观测',
  '/actions': '我的行动项',
  '/system/models': 'AI模型配置',
  '/system/prompts': 'Prompt模板',
  '/organization/departments': '部门管理',
  '/organization/employees': '员工账号管理',
  '/admin': '运行观测',
  '/meetings': '会议管理',
}

const currentSectionTitle = computed(
  () => translate(sectionTitles[router.currentRoute.value.path] ?? (
    router.currentRoute.value.path === '/' ? '数据总览' : '会议空间'
  )),
)

async function logout() {
  /* The logout has to reach the server: only there can the session be
     revoked, so that the token stops working immediately. */
  await logoutSession()
  router.push('/login')
}

/* The search pill advertised a "⌘ K" badge that nothing listened for.
   The command palette registers the shortcut itself and opens on it. */
</script>

<template>
  <div class="app-frame">
    <aside :class="['side-rail', { open: mobileOpen }]">
      <RouterLink class="brand" to="/">
        <span class="brand-mark"><i/><i/><i/><i/></span>
        <span class="brand-copy"><strong>MinutesTrace</strong><small>{{ $t('会议记录工作台') }}</small></span>
      </RouterLink>
      <div class="rail-caption">{{ $t('工作台') }}</div>
      <nav class="rail-nav" @click="mobileOpen = false">
        <RouterLink to="/"><Home :size="17"/>{{ $t('系统首页') }}</RouterLink>
        <RouterLink to="/meeting-center/management"><MessagesSquare :size="17"/>{{ $t('会议管理') }}</RouterLink>
      </nav>
      <div class="rail-caption">{{ $t('会议记录') }}</div>
      <nav class="rail-nav" @click="mobileOpen = false">
        <RouterLink to="/meeting-center/materials"><FileText :size="17"/>{{ $t('会议资料') }}</RouterLink>
        <RouterLink to="/meeting-center/transcription"><FileAudio :size="17"/>{{ $t('转写任务') }}</RouterLink>
        <RouterLink to="/meeting-center/minutes"><ClipboardCheck :size="17"/>{{ $t('正式纪要') }}</RouterLink>
      </nav>
      <div class="rail-caption">{{ $t('复核与运行') }}</div>
      <nav class="rail-nav" @click="mobileOpen = false">
        <RouterLink to="/actions"><ClipboardList :size="17"/>{{ $t('我的行动项') }}</RouterLink>
        <RouterLink to="/assistant/review"><Bot :size="17"/>{{ $t('纪要自检') }}</RouterLink>
        <RouterLink to="/assistant/observability"><Activity :size="17"/>{{ $t('运行观测') }}</RouterLink>
      </nav>
      <div class="rail-caption">{{ $t('工作区设置') }}</div>
      <nav class="rail-nav" @click="mobileOpen = false">
        <RouterLink to="/system/models"><Settings2 :size="17"/>{{ $t('模型设置') }}</RouterLink>
        <RouterLink to="/system/prompts"><SlidersHorizontal :size="17"/>{{ $t('提示模板') }}</RouterLink>
      </nav>
      <template v-if="session.user?.role === 'admin'">
        <div class="rail-caption">{{ $t('组织与员工') }}</div>
        <nav class="rail-nav" @click="mobileOpen = false">
          <RouterLink to="/organization/departments"><Building2 :size="17"/>{{ $t('部门管理') }}</RouterLink>
          <RouterLink to="/organization/employees"><Users :size="17"/>{{ $t('员工账号管理') }}</RouterLink>
        </nav>
      </template>
      <div class="rail-spacer"/>
      <button class="rail-support" @click="helpOpen = true"><HelpCircle :size="17"/><span>{{ $t('快捷键与证据链') }}</span></button>
      <button class="rail-user" @click="logout" :title="$t('{p0} · 退出登录', { p0: session.user?.display_name || $t('用户') })">
        <span class="avatar">{{ (session.user?.display_name || 'M').slice(0, 1) }}</span>
        <span class="rail-user-copy"><strong>{{  session.user?.display_name || $t('用户')  }}</strong><small>{{  session.user?.role === 'admin' ? $t('管理员') : $t('成员')  }}</small></span>
      </button>
    </aside>

    <div class="shell-main">
      <header class="topbar">
        <button class="mobile-menu icon-btn" @click="mobileOpen = !mobileOpen" :aria-label="mobileOpen ? $t('关闭菜单') : $t('打开菜单')">
          <X v-if="mobileOpen" :size="20"/><Menu v-else :size="20"/>
        </button>
        <div class="breadcrumb"><span>{{ $t('会议协作平台') }}</span><b>/</b><strong>{{ currentSectionTitle }}</strong></div>
        <div class="top-actions">
          <button class="search-pill" @click="palette?.show()">
            <Search :size="16"/><span>{{ $t('搜索会议') }}</span><kbd>⌘ K</kbd>
          </button>
          <ThemeSwitch />
          <LocaleSwitch />
          <button class="button primary compact" @click="router.push('/meetings?create=1')"><Plus :size="17"/>{{ $t('新建会议') }}</button>
        </div>
      </header>

      <main class="page-wrap"><slot/></main>

      <footer class="app-footer">
        <span>MinutesTrace <i/>{{ $t('会议记录留在团队里') }}</span><span>{{ $t('修订由人确认后生效') }}</span>
      </footer>
    </div>

    <HelpDialog v-if="helpOpen" @close="helpOpen = false" />
    <CommandPalette ref="palette" />
  </div>
</template>
