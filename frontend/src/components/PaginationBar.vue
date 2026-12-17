<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue'

const props = defineProps<{
  page: number
  pages: number
  total: number
  pageSize?: number
}>()
const emit = defineEmits<{ (event: 'change', page: number): void }>()

function go(target: number) {
  const next = Math.max(1, Math.min(target, Math.max(1, props.pages)))
  if (next !== props.page) emit('change', next)
}
</script>

<template>
  <nav class="pagination-bar" :aria-label="$t('分页')" v-if="total > 0">
    <span class="pagination-summary">{{ $t('共') }}<strong>{{ total }}</strong>{{ $t('条') }}<template v-if="pageSize">{{ $t('· 每页 {p0} 条', { p0:  pageSize  }) }}</template>{{ $t('· 第 {p0} / {p1} 页', { p0:  page , p1:  Math.max(1, pages)  }) }}</span>
    <span class="pagination-actions">
      <button class="button compact" :disabled="page <= 1" @click="go(page - 1)"><ChevronLeft :size="14"/>{{ $t('上一页') }}</button>
      <button class="button compact" :disabled="page >= pages" @click="go(page + 1)">{{ $t('下一页') }}<ChevronRight :size="14"/></button>
    </span>
  </nav>
</template>
