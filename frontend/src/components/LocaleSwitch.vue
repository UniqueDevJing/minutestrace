<script setup lang="ts">
import { computed } from 'vue'
import { Languages } from '@lucide/vue'
import { localeLabel, setLocale, translate, useI18n } from '../design/i18n'

const { locale } = useI18n()

// The label follows the language that is in effect, so the button always
// names the language the interface is currently in.
const label = computed(() => localeLabel(locale.value))

/*
 * The accessible name has to contain the visible text (WCAG 2.5.3, Label in
 * Name): a button that shows "简体中文" must not be announced as something
 * else, or a voice-control user cannot say what they see.  So the name is
 * the action plus the label, and it is rebuilt whenever the language
 * changes.
 */
const accessibleName = computed(() => translate('切换语言：{p0}', { p0: label.value }))

function toggle() {
  setLocale(locale.value === 'zh-CN' ? 'en' : 'zh-CN')
}
</script>

<template>
  <button
    type="button"
    class="icon-btn locale-switch"
    :aria-label="accessibleName"
    :title="label"
    @click="toggle"
  >
    <Languages :size="16" />
    <span class="locale-switch-text">{{ label }}</span>
  </button>
</template>
