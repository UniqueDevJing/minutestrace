<script setup lang="ts">
import { X } from '@lucide/vue'
import { dismissToast, useToasts } from '../design/toast'

const { toasts } = useToasts()
</script>

<template>
  <div class="toast-host" role="status" aria-live="polite">
    <div v-for="item in toasts" :key="item.id" class="toast" :data-tone="item.tone">
      <div class="toast-copy">
        <strong>{{ item.title }}</strong>
        <span v-if="item.detail">{{ item.detail }}</span>
      </div>
      <button type="button" :aria-label="$t('关闭提示')" @click="dismissToast(item.id)">
        <X :size="14" />
      </button>
    </div>
  </div>
</template>
