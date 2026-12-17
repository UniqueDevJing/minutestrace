<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Monitor, Moon, Sun } from '@lucide/vue'
import { themeLabel, useTheme, type ThemePreference } from '../design/theme'

const { preference, setPreference } = useTheme()
const open = ref(false)
const root = ref<HTMLElement | null>(null)

// A computed, not a constant: the labels have to follow the language.
const options = computed<{ value: ThemePreference; label: string }[]>(() => [
  { value: 'system', label: themeLabel('system') },
  { value: 'light', label: themeLabel('light') },
  { value: 'dark', label: themeLabel('dark') },
])

function choose(value: ThemePreference) {
  setPreference(value)
  open.value = false
}

function onPointerDown(event: PointerEvent) {
  if (root.value && !root.value.contains(event.target as Node)) open.value = false
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape') open.value = false
}

onMounted(() => {
  document.addEventListener('pointerdown', onPointerDown)
  document.addEventListener('keydown', onKeyDown)
})
onUnmounted(() => {
  document.removeEventListener('pointerdown', onPointerDown)
  document.removeEventListener('keydown', onKeyDown)
})
</script>

<template>
  <div ref="root" class="theme-switch">
    <button
      type="button"
      class="icon-btn"
      aria-haspopup="menu"
      :aria-expanded="open"
      :aria-label="$t('切换主题')"
      :title="$t('主题：{p0}', { p0: themeLabel(preference) })"
      @click="open = !open"
    >
      <Monitor v-if="preference === 'system'" :size="16" />
      <Sun v-else-if="preference === 'light'" :size="16" />
      <Moon v-else :size="16" />
    </button>
    <div v-if="open" class="theme-menu" role="menu" :aria-label="$t('主题')">
      <button
        v-for="option in options"
        :key="option.value"
        type="button"
        role="menuitemradio"
        :aria-checked="preference === option.value"
        :class="{ active: preference === option.value }"
        @click="choose(option.value)"
      >
        {{ option.label }}
      </button>
    </div>
  </div>
</template>
