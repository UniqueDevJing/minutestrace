<script setup lang="ts">
/**
 * Distribution donut.
 *
 * The previous implementation painted a conic-gradient, which cannot be read by
 * assistive technology and offered no interaction.  This one is a real chart:
 * it exposes the same numbers to a screen reader, highlights a segment on
 * hover and shows a tooltip.
 *
 * Like TrendChart it is drawn directly instead of with a charting library:
 * the first-screen JavaScript budget is 120 kB gzip and the library core alone
 * is several times that.  Every segment takes its colour from a CSS custom
 * property, so the donut follows the theme without any JavaScript involvement.
 */
import { computed, ref } from 'vue'

const props = withDefaults(defineProps<{
  data: { label: string; value: number }[]
  height?: string
  centerValue?: string | number
  centerLabel?: string
}>(), { height: '196px' })

const activeIndex = ref<number | null>(null)

const heightPx = computed(() => {
  const parsed = Number.parseFloat(props.height)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 196
})

/* Only segments that actually carry a number are drawn. */
const segments = computed(() => props.data
  .map((item) => ({ label: item.label, value: Number(item.value) || 0 }))
  .filter((item) => item.value > 0))

const total = computed(() => segments.value.reduce((sum, item) => sum + item.value, 0))

const STROKE = 26
const RADIUS = computed(() => Math.max(24, heightPx.value / 2 - STROKE / 2 - 4))
const SIZE = computed(() => (RADIUS.value + STROKE / 2) * 2)
const CIRCUMFERENCE = computed(() => 2 * Math.PI * RADIUS.value)

/**
 * Each segment is a circle whose stroke is a dash of the right length.  The
 * dashes are laid end to end by moving the dash offset back by the length of
 * every preceding segment, and the whole ring is rotated so the first segment
 * starts at twelve o'clock.
 */
const arcs = computed(() => {
  let consumed = 0
  const gap = segments.value.length > 1 ? 3 : 0
  return segments.value.map((item, index) => {
    const fraction = total.value > 0 ? item.value / total.value : 0
    const length = Math.max(0, fraction * CIRCUMFERENCE.value - gap)
    const arc = {
      key: `${item.label}-${index}`,
      label: item.label,
      value: item.value,
      percent: total.value > 0 ? (item.value / total.value) * 100 : 0,
      color: `var(--color-chart-${(index % 8) + 1})`,
      dash: `${length} ${Math.max(0, CIRCUMFERENCE.value - length)}`,
      offset: -consumed,
    }
    consumed += fraction * CIRCUMFERENCE.value
    return arc
  })
})

const summary = computed(() => segments.value.map((item) => `${item.label} ${item.value}`).join('，'))

const activeArc = computed(() => (activeIndex.value === null ? null : arcs.value[activeIndex.value] ?? null))

function percentText(value: number): string {
  const rounded = Math.round(value * 10) / 10
  return `${Number.isInteger(rounded) ? rounded : rounded.toFixed(1)}%`
}

function onKeyDown(event: KeyboardEvent) {
  if (!arcs.value.length) return
  if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
    event.preventDefault()
    const current = activeIndex.value ?? -1
    activeIndex.value = (current + 1) % arcs.value.length
  } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
    event.preventDefault()
    const current = activeIndex.value ?? arcs.value.length
    activeIndex.value = (current - 1 + arcs.value.length) % arcs.value.length
  } else if (event.key === 'Escape') {
    activeIndex.value = null
  }
}
</script>

<template>
  <div class="donut">
    <div class="donut-figure">
      <svg
        v-if="arcs.length"
        :width="SIZE"
        :height="SIZE"
        :viewBox="`0 0 ${SIZE} ${SIZE}`"
        role="img"
        :aria-label="$t('分布：{p0}', { p0: summary })"
        tabindex="0"
        @keydown="onKeyDown"
        @pointerleave="activeIndex = null"
      >
        <g :transform="`rotate(-90 ${SIZE / 2} ${SIZE / 2})`">
          <circle
            class="donut-track"
            :cx="SIZE / 2"
            :cy="SIZE / 2"
            :r="RADIUS"
            fill="none"
            :stroke-width="STROKE"
          />
          <circle
            v-for="(arc, index) in arcs"
            :key="arc.key"
            class="donut-segment"
            :class="{ dimmed: activeIndex !== null && activeIndex !== index }"
            :cx="SIZE / 2"
            :cy="SIZE / 2"
            :r="RADIUS"
            fill="none"
            :stroke="arc.color"
            :stroke-width="activeIndex === index ? STROKE + 6 : STROKE"
            :stroke-dasharray="arc.dash"
            :stroke-dashoffset="arc.offset"
            stroke-linecap="butt"
            @pointerenter="activeIndex = index"
            @focus="activeIndex = index"
          />
        </g>

        <text
          v-if="centerValue !== undefined && centerValue !== ''"
          class="donut-center-value"
          :x="SIZE / 2"
          :y="SIZE / 2"
          text-anchor="middle"
        >{{ centerValue }}</text>
        <text
          v-if="centerLabel"
          class="donut-center-label"
          :x="SIZE / 2"
          :y="SIZE / 2 + 16"
          text-anchor="middle"
        >{{ centerLabel }}</text>
      </svg>

      <div v-else class="empty compact-empty">{{ $t('暂无分布数据') }}</div>

      <div
        v-if="activeArc"
        class="chart-tooltip"
        role="status"
      >
        <strong>{{ activeArc.label }}</strong>
        <span>{{ activeArc.value }}（{{ percentText(activeArc.percent) }}）</span>
      </div>
    </div>

    <ul v-if="arcs.length" class="donut-legend">
      <li
        v-for="(arc, index) in arcs"
        :key="`legend-${arc.key}`"
        class="donut-legend-item"
        :class="{ active: activeIndex === index }"
        @pointerenter="activeIndex = index"
        @pointerleave="activeIndex = null"
      >
        <i class="donut-swatch" :style="{ background: arc.color }" />
        <span class="donut-legend-label">{{ arc.label }}</span>
        <span class="donut-legend-value">{{ arc.value }}</span>
        <span class="donut-legend-percent">{{ percentText(arc.percent) }}</span>
      </li>
    </ul>

    <!-- The numbers are also available to a screen reader, not only to the eye. -->
    <table class="sr-only">
      <caption>{{ $t('分布') }}</caption>
      <thead><tr><th scope="col">{{ $t('类别') }}</th><th scope="col">{{ $t('数量') }}</th><th scope="col">{{ $t('占比') }}</th></tr></thead>
      <tbody>
        <tr v-for="arc in arcs" :key="`sr-${arc.key}`">
          <th scope="row">{{ arc.label }}</th>
          <td>{{ arc.value }}</td>
          <td>{{ percentText(arc.percent) }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.donut {
  display: grid;
  gap: 14px;
  justify-items: center;
}
.donut-figure {
  position: relative;
  display: grid;
  place-items: center;
}
.donut-figure svg {
  display: block;
  outline: none;
}
.donut-figure svg:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 3px;
  border-radius: var(--radius-full);
}
.donut-track {
  stroke: var(--color-surface-sunken);
}
.donut-segment {
  cursor: pointer;
  transition: stroke-width var(--duration-fast) var(--ease-out), opacity var(--duration-fast) var(--ease-out);
}
.donut-segment.dimmed {
  opacity: 0.35;
}
.donut-center-value {
  fill: var(--color-text);
  font-size: 20px;
  font-weight: 600;
}
.donut-center-label {
  fill: var(--color-text-muted);
  font-size: 11px;
}
.chart-tooltip {
  position: absolute;
  top: -4px;
  left: 50%;
  transform: translate(-50%, -100%);
  display: grid;
  gap: 2px;
  padding: 7px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-raised);
  box-shadow: var(--shadow-md);
  font-size: 12px;
  pointer-events: none;
  white-space: nowrap;
}
.chart-tooltip strong { color: var(--color-text); }
.chart-tooltip span { color: var(--color-text-secondary); }
.donut-legend {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px 16px;
  margin: 0;
  padding: 0;
  list-style: none;
  width: 100%;
}
.donut-legend-item {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--color-text-secondary);
  border-radius: var(--radius-sm);
  padding: 2px 4px;
  cursor: default;
}
.donut-legend-item.active {
  background: var(--color-surface-sunken);
  color: var(--color-text);
}
.donut-swatch {
  width: 9px;
  height: 9px;
  border-radius: var(--radius-full);
  flex: none;
}
.donut-legend-label { color: inherit; }
.donut-legend-value {
  color: var(--color-text);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}
.donut-legend-percent {
  color: var(--color-text-muted);
  font-variant-numeric: tabular-nums;
}
</style>
