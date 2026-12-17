<script setup lang="ts">
import { translate } from '../design/i18n'

/**
 * Meeting rhythm trend.
 *
 * The previous hand-written SVG used preserveAspectRatio="none", which
 * stretched the polyline and flattened the data points into a shape that no
 * longer matched the numbers.  This chart measures its container and draws
 * in real pixels, so one unit on the axis is one pixel on the screen.
 *
 * It is written directly instead of pulling in a charting library: the
 * first-screen JavaScript budget is 120 kB gzip and the library core alone
 * is several times that.  Colours come from CSS custom properties, so the
 * chart follows the theme without any JavaScript involvement.
 */
import { computed, ref } from 'vue'
import { useElementSize } from '@vueuse/core'

const props = withDefaults(defineProps<{
  data: { label: string; value: number }[]
  height?: string
  seriesName?: string
  unit?: string
}>(), { height: '236px', seriesName: translate('会议数量'), unit: translate('场') })

const host = ref<HTMLElement | null>(null)
const { width } = useElementSize(host)
const activeIndex = ref<number | null>(null)

const PAD = { top: 16, right: 16, bottom: 26, left: 40 }

const heightPx = computed(() => {
  const parsed = Number.parseFloat(props.height)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 236
})
const innerWidth = computed(() => Math.max(40, width.value - PAD.left - PAD.right))
const innerHeight = computed(() => Math.max(40, heightPx.value - PAD.top - PAD.bottom))
const maxValue = computed(() => Math.max(1, ...props.data.map((item) => Number(item.value) || 0)))
const ticks = computed(() => [maxValue.value, Math.ceil(maxValue.value / 2), 0])

function xAt(index: number) {
  const count = props.data.length
  if (count <= 1) return PAD.left + innerWidth.value / 2
  return PAD.left + (index / (count - 1)) * innerWidth.value
}
function yAt(value: number) {
  return PAD.top + innerHeight.value - (value / maxValue.value) * innerHeight.value
}

const points = computed(() => props.data.map((item, index) => ({
  x: xAt(index),
  y: yAt(Number(item.value) || 0),
  label: item.label,
  value: Number(item.value) || 0,
})))

const linePath = computed(() => points.value.map((point, index) => `${index === 0 ? 'M' : 'L'} ${point.x} ${point.y}`).join(' '))
const areaPath = computed(() => {
  if (!points.value.length) return ''
  const first = points.value[0]
  const last = points.value[points.value.length - 1]
  const baseline = PAD.top + innerHeight.value
  return `${linePath.value} L ${last.x} ${baseline} L ${first.x} ${baseline} Z`
})

/* When the labels would collide, only every n-th one is drawn. */
const labelStep = computed(() => {
  const count = props.data.length
  const available = Math.max(1, Math.floor(innerWidth.value / 46))
  return Math.max(1, Math.ceil(count / available))
})

const summary = computed(() => props.data.map((item) => `${item.label} ${Number(item.value) || 0}${props.unit}`).join('，'))

function onPointerMove(event: PointerEvent) {
  const target = event.currentTarget as SVGElement
  const rect = target.getBoundingClientRect()
  const x = event.clientX - rect.left
  let best = 0
  let bestDistance = Number.POSITIVE_INFINITY
  points.value.forEach((point, index) => {
    const distance = Math.abs(point.x - x)
    if (distance < bestDistance) {
      bestDistance = distance
      best = index
    }
  })
  activeIndex.value = best
}

function onKeyDown(event: KeyboardEvent) {
  if (!points.value.length) return
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    event.preventDefault()
    const step = event.key === 'ArrowRight' ? 1 : -1
    const current = activeIndex.value ?? (step > 0 ? -1 : points.value.length)
    activeIndex.value = Math.min(points.value.length - 1, Math.max(0, current + step))
  } else if (event.key === 'Escape') {
    activeIndex.value = null
  }
}

const activePoint = computed(() => (activeIndex.value === null ? null : points.value[activeIndex.value]))
</script>

<template>
  <div ref="host" class="chart-host" :style="{ height }">
    <svg
      v-if="points.length"
      :width="width || 600"
      :height="heightPx"
      :viewBox="`0 0 ${width || 600} ${heightPx}`"
      role="img"
      :aria-label="$t('{p0}趋势：{p1}', { p0: seriesName, p1: summary })"
      tabindex="0"
      @pointermove="onPointerMove"
      @pointerleave="activeIndex = null"
      @keydown="onKeyDown"
    >
      <defs>
        <linearGradient id="trend-fill" x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stop-color="var(--color-primary)" stop-opacity="0.28" />
          <stop offset="100%" stop-color="var(--color-primary)" stop-opacity="0" />
        </linearGradient>
      </defs>

      <g class="chart-grid">
        <line
          v-for="(tick, index) in ticks"
          :key="`grid-${index}`"
          :x1="PAD.left"
          :x2="PAD.left + innerWidth"
          :y1="yAt(tick)"
          :y2="yAt(tick)"
          stroke="var(--color-border)"
          stroke-dasharray="4 4"
        />
      </g>

      <g class="chart-axis-text">
        <text
          v-for="(tick, index) in ticks"
          :key="`y-${index}`"
          :x="PAD.left - 8"
          :y="yAt(tick) + 3"
          text-anchor="end"
          fill="var(--color-text-muted)"
          font-size="10"
        >{{ tick }}</text>
        <text
          v-for="(point, index) in points"
          v-show="index % labelStep === 0 || index === points.length - 1"
          :key="`x-${index}`"
          :x="point.x"
          :y="heightPx - 8"
          text-anchor="middle"
          fill="var(--color-text-muted)"
          font-size="10"
        >{{ point.label }}</text>
      </g>

      <path v-if="areaPath" :d="areaPath" fill="url(#trend-fill)" />
      <path
        v-if="linePath"
        :d="linePath"
        fill="none"
        stroke="var(--color-primary)"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      />

      <g>
        <circle
          v-for="(point, index) in points"
          :key="`dot-${index}`"
          :cx="point.x"
          :cy="point.y"
          :r="activeIndex === index ? 5 : 3.5"
          fill="var(--color-surface)"
          stroke="var(--color-primary)"
          stroke-width="2"
        />
      </g>

      <line
        v-if="activePoint"
        :x1="activePoint.x"
        :x2="activePoint.x"
        :y1="PAD.top"
        :y2="PAD.top + innerHeight"
        stroke="var(--color-border-strong)"
      />
    </svg>

    <div v-else class="empty compact-empty">{{ $t('暂无趋势数据') }}</div>

    <div
      v-if="activePoint"
      class="chart-tooltip"
      :style="{ left: `${activePoint.x}px`, top: `${activePoint.y}px` }"
      role="status"
    >
      <strong>{{ activePoint.label }}</strong>
      <span>{{ seriesName }}：{{ activePoint.value }} {{ unit }}</span>
    </div>

    <!-- The numbers are also available to a screen reader, not only to the eye. -->
    <table class="sr-only">
      <caption>{{ seriesName }}</caption>
      <thead><tr><th scope="col">{{ $t('时间') }}</th><th scope="col">{{ seriesName }}</th></tr></thead>
      <tbody>
        <tr v-for="point in points" :key="`sr-${point.label}`">
          <th scope="row">{{ point.label }}</th>
          <td>{{ point.value }} {{ unit }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.chart-host { position: relative; }
.chart-host svg { display: block; width: 100%; outline: none; }
.chart-host svg:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
.chart-tooltip {
  position: absolute;
  transform: translate(-50%, calc(-100% - 12px));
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
</style>
