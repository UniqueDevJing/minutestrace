<script setup lang="ts">
import { X } from '@lucide/vue'

import { translate } from '../design/i18n'

/**
 * Real help content: the shortcuts the product actually registers, and the
 * rules that govern the evidence chain.  It replaces a button that used to
 * navigate somewhere unrelated to what its label promised.
 */
const emit = defineEmits<{ (event: 'close'): void }>()

const shortcuts = [
  { keys: ['⌘', 'K'], description: translate('打开命令面板，搜索会议或跳转（Windows 为 Ctrl + K）') },
  { keys: ['Esc'], description: translate('关闭当前对话框') },
  { keys: ['Tab'], description: translate('在可操作元素之间移动，焦点环始终可见') },
]
</script>

<template>
  <div class="modal-backdrop" @click.self="emit('close')" @keydown.esc="emit('close')">
    <div class="modal" role="dialog" aria-modal="true" :aria-label="$t('快捷键与证据链')">
      <header class="card-header">
        <div>
          <div class="kicker">{{ $t('Shortcuts & contract') }}</div>
          <h2>{{ $t('快捷键与证据链') }}</h2>
        </div>
        <button type="button" class="icon-btn" :aria-label="$t('关闭')" @click="emit('close')"><X :size="18"/></button>
      </header>

      <h3>{{ $t('键盘快捷键') }}</h3>
      <ul class="shortcut-list">
        <li v-for="item in shortcuts" :key="item.description">
          <span class="shortcut-keys"><kbd v-for="key in item.keys" :key="key">{{ key }}</kbd></span>
          <span>{{ item.description }}</span>
        </li>
      </ul>

      <h3 style="margin-top:24px">{{ $t('证据链规则') }}</h3>
      <ul class="shortcut-list">
        <li><span class="shortcut-keys"><kbd>1</kbd></span><span>{{ $t('模型只生成候选修订稿，正式纪要必须由人批准后才会生效。') }}</span></li>
        <li><span class="shortcut-keys"><kbd>2</kbd></span><span>{{ $t('每条结论都带可回到原始转写的片段编号，失效引用会阻断批准。') }}</span></li>
        <li><span class="shortcut-keys"><kbd>3</kbd></span><span>{{ $t('缺少负责人或截止时间的内容会被标为待确认，而不是被猜测补齐。') }}</span></li>
        <li><span class="shortcut-keys"><kbd>4</kbd></span><span>{{ $t('行动项只统计已保存、可回溯的记录，缺项会在数据总览单独列出。') }}</span></li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.shortcut-list { display: grid; gap: 10px; margin-top: 12px; }
.shortcut-list li { display: grid; grid-template-columns: 92px 1fr; gap: 12px; align-items: start; font-size: 13px; color: var(--color-text-secondary); }
.shortcut-keys { display: inline-flex; gap: 4px; }
.shortcut-keys kbd {
  display: inline-grid;
  place-items: center;
  min-width: 26px;
  height: 24px;
  padding: 0 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface-sunken);
  color: var(--color-text);
  font-family: var(--font-mono);
  font-size: 11px;
}
</style>
