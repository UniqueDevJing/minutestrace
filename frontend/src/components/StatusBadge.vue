<script setup lang="ts">
import { computed } from 'vue'
import { resolveStatus, type Tone } from '../design/status'

const props = defineProps<{
  status?: string | null
  tone?: Tone
  label?: string
}>()

const descriptor = computed(() =>
  props.label
    ? { label: props.label, tone: props.tone ?? ('neutral' as Tone) }
    : resolveStatus(props.status),
)
</script>

<template>
  <span class="status-badge" :data-tone="descriptor.tone">{{ descriptor.label }}</span>
</template>
