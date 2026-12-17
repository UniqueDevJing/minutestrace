<script setup lang="ts" generic="T">
/**
 * Windowed list.
 *
 * A 900-segment transcript rendered eagerly produced 900 DOM subtrees.  This
 * component keeps only the visible window plus a small overscan, so the
 * node count stays in the dozens no matter how long the transcript is.
 */
import { computed, ref, watch } from 'vue'
import { useVirtualizer } from '@tanstack/vue-virtual'

const props = withDefaults(defineProps<{
  items: T[]
  itemHeight?: number
  height?: string
  overscan?: number
  /** Scroll this row into view when it changes (e.g. an evidence anchor). */
  scrollToIndex?: number | null
}>(), { itemHeight: 74, height: '72vh', overscan: 8 })

const emit = defineEmits<{ (event: 'scroll-to', index: number): void }>()

const parent = ref<HTMLElement | null>(null)

const virtualizer = useVirtualizer(computed(() => ({
  count: props.items.length,
  getScrollElement: () => parent.value,
  estimateSize: () => props.itemHeight,
  overscan: props.overscan,
})))

const virtualItems = computed(() => virtualizer.value.getVirtualItems())
const totalSize = computed(() => virtualizer.value.getTotalSize())

watch(
  () => props.scrollToIndex,
  (index) => {
    if (index === null || index === undefined || index < 0) return
    virtualizer.value.scrollToIndex(index, { align: 'center' })
    emit('scroll-to', index)
  },
  { immediate: true },
)
</script>

<template>
  <div ref="parent" class="virtual-scroll" :style="{ height }">
    <div class="virtual-spacer" :style="{ height: `${totalSize}px` }">
      <div
        v-for="virtualRow in virtualItems"
        :key="String(virtualRow.key)"
        class="virtual-item"
        :data-index="virtualRow.index"
        :ref="(element) => element && virtualizer.measureElement(element as Element)"
        :style="{ transform: `translateY(${virtualRow.start}px)` }"
      >
        <slot :item="items[virtualRow.index]" :index="virtualRow.index" />
      </div>
    </div>
  </div>
</template>
