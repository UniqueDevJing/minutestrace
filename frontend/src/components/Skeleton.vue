<script setup lang="ts">
withDefaults(defineProps<{
  lines?: number
  block?: boolean
  label?: string
}>(), { lines: 3 })
</script>

<template>
  <div v-if="block" class="skeleton skeleton-block" role="status" :aria-label="label || $t('加载中')" />
  <div v-else class="skeleton-stack" role="status" :aria-label="label || $t('加载中')">
    <div
      v-for="index in lines"
      :key="index"
      class="skeleton skeleton-line"
      :class="{ short: index === lines }"
    />
  </div>
</template>
