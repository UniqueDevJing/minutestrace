<script setup lang="ts" generic="T extends Record<string, any>">
import { translate } from '../design/i18n'

/**
 * The shared data table.
 *
 * Every list in the product renders through this component so that sorting,
 * bulk selection, the empty state and the loading skeleton behave the same
 * everywhere.  Server-backed tables pass `manualSort` and handle the
 * `sort` event themselves; small client-side tables sort in place.
 */
import { computed, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, ChevronsUpDown } from '@lucide/vue'
import PaginationBar from './PaginationBar.vue'
import type { BulkAction, DataTableColumn } from '../design/table'

const props = withDefaults(defineProps<{
  columns: DataTableColumn[]
  rows: T[]
  rowKey: (row: T) => string | number
  caption?: string
  loading?: boolean
  selectable?: boolean
  bulkActions?: BulkAction<T>[]
  emptyTitle?: string
  emptyHint?: string
  page?: number
  pages?: number
  total?: number
  pageSize?: number
  skeletonRows?: number
  manualSort?: boolean
  clickable?: boolean
}>(), {
  loading: false,
  selectable: false,
  emptyTitle: translate('暂无数据'),
  skeletonRows: 6,
  manualSort: false,
  clickable: false,
})

const emit = defineEmits<{
  (event: 'sort', key: string, direction: 'asc' | 'desc'): void
  (event: 'page', page: number): void
  (event: 'row-click', row: T): void
}>()

const sortKey = ref<string | null>(null)
const sortDirection = ref<'asc' | 'desc'>('asc')
const selected = ref<Set<string | number>>(new Set())

const collator = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })

function compare(left: unknown, right: unknown): number {
  if (left === right) return 0
  if (left === null || left === undefined) return -1
  if (right === null || right === undefined) return 1
  if (typeof left === 'number' && typeof right === 'number') return left - right
  return collator.compare(String(left), String(right))
}

const sortedRows = computed(() => {
  if (props.manualSort || !sortKey.value) return props.rows
  const key = sortKey.value
  const factor = sortDirection.value === 'asc' ? 1 : -1
  return [...props.rows].sort((a, b) => compare(a?.[key], b?.[key]) * factor)
})

function toggleSort(key: string) {
  if (sortKey.value === key) {
    sortDirection.value = sortDirection.value === 'asc' ? 'desc' : 'asc'
  } else {
    sortKey.value = key
    sortDirection.value = 'asc'
  }
  emit('sort', sortKey.value, sortDirection.value)
}

function ariaSort(column: DataTableColumn) {
  if (!column.sortable) return undefined
  if (sortKey.value !== column.key) return 'none' as const
  return sortDirection.value === 'asc' ? ('ascending' as const) : ('descending' as const)
}

const selectedRows = computed(() => props.rows.filter((row) => selected.value.has(props.rowKey(row))))
const allSelected = computed(
  () => props.rows.length > 0 && selectedRows.value.length === props.rows.length,
)
const someSelected = computed(
  () => selectedRows.value.length > 0 && selectedRows.value.length < props.rows.length,
)

function toggleRow(row: T) {
  const key = props.rowKey(row)
  const next = new Set(selected.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selected.value = next
}

function toggleAll() {
  selected.value = allSelected.value ? new Set() : new Set(props.rows.map(props.rowKey))
}

function clearSelection() {
  selected.value = new Set()
}

async function runBulk(action: BulkAction) {
  const rows = [...selectedRows.value]
  await action.run(rows)
  clearSelection()
}

// Selection must not survive a refresh that removed the selected rows.
watch(
  () => props.rows,
  (rows) => {
    const alive = new Set(rows.map(props.rowKey))
    const next = new Set([...selected.value].filter((key) => alive.has(key)))
    if (next.size !== selected.value.size) selected.value = next
  },
)
</script>

<template>
  <div class="data-table-wrapper">
    <div v-if="selectable || $slots.toolbar" class="data-table-toolbar">
      <slot name="toolbar" />
      <span class="toolbar-count">{{ $t('共 {p0} 条', { p0:  rows.length  }) }}</span>
    </div>

    <div v-if="selectedRows.length" class="data-table-bulk">
      <span>{{ $t('已选择 {p0} 项', { p0:  selectedRows.length  }) }}</span>
      <button
        v-for="action in bulkActions || []"
        :key="action.label"
        type="button"
        class="button compact"
        :class="{ danger: action.danger }"
        @click="runBulk(action)"
      >
        {{ action.label }}
      </button>
      <button type="button" class="button compact ghost" @click="clearSelection">{{ $t('取消选择') }}</button>
    </div>

    <div class="table-scroll">
      <table class="data-table">
        <caption v-if="caption" class="sr-only">{{ caption }}</caption>
        <thead>
          <tr>
            <th v-if="selectable" class="cell-check">
              <input
                type="checkbox"
                :checked="allSelected"
                :indeterminate="someSelected"
                :aria-label="$t('选择全部可见行')"
                @change="toggleAll"
              />
            </th>
            <th
              v-for="column in columns"
              :key="column.key"
              :style="{ width: column.width }"
              :aria-sort="ariaSort(column)"
              :class="{ sortable: column.sortable }"
            >
              <button v-if="column.sortable" type="button" class="sort-button" @click="toggleSort(column.key)">
                <span>{{ column.label }}</span>
                <ArrowUp v-if="sortKey === column.key && sortDirection === 'asc'" :size="12" />
                <ArrowDown v-else-if="sortKey === column.key && sortDirection === 'desc'" :size="12" />
                <ChevronsUpDown v-else :size="12" />
              </button>
              <template v-else>{{ column.label }}</template>
            </th>
          </tr>
        </thead>

        <tbody v-if="loading">
          <tr v-for="row in skeletonRows" :key="`skeleton-${row}`">
            <td v-if="selectable" class="cell-check">
              <span class="skeleton skeleton-box" />
            </td>
            <td v-for="column in columns" :key="column.key">
              <span class="skeleton skeleton-line" :style="{ width: `${45 + (row * 11) % 40}%` }" />
            </td>
          </tr>
        </tbody>

        <tbody v-else-if="!sortedRows.length">
          <tr>
            <td :colspan="columns.length + (selectable ? 1 : 0)">
              <div class="data-table-empty">
                <strong>{{ emptyTitle }}</strong>
                <span v-if="emptyHint">{{ emptyHint }}</span>
              </div>
            </td>
          </tr>
        </tbody>

        <tbody v-else>
          <tr
            v-for="(row, index) in sortedRows"
            :key="rowKey(row)"
            :data-selected="selected.has(rowKey(row))"
            :class="{ clickable }"
            @click="clickable && emit('row-click', row)"
          >
            <td v-if="selectable" class="cell-check">
              <input
                type="checkbox"
                :checked="selected.has(rowKey(row))"
                :aria-label="$t('选择第 {p0} 行', { p0: index + 1 })"
                @change="toggleRow(row)"
                @click.stop
              />
            </td>
            <td v-for="column in columns" :key="column.key" :style="{ textAlign: column.align }">
              <slot :name="`cell-${column.key}`" :row="row" :index="index" :value="row[column.key]">
                {{ row[column.key] }}
              </slot>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <PaginationBar
      v-if="total"
      :page="page ?? 1"
      :pages="pages ?? 1"
      :total="total"
      :page-size="pageSize"
      @change="emit('page', $event)"
    />
  </div>
</template>
