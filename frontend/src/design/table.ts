/**
 * Data table contracts.
 *
 * These live outside the component because a generic interface cannot be
 * exported from a `<script setup>` block.
 */

export interface DataTableColumn {
  key: string
  label: string
  sortable?: boolean
  width?: string
  align?: 'left' | 'center' | 'right'
}

export interface BulkAction<T = any> {
  label: string
  danger?: boolean
  run: (rows: T[]) => void | Promise<void>
}
