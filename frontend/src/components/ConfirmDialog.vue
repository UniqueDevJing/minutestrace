<script setup lang="ts">
import { resolveConfirm, useConfirmDialog } from '../design/confirm'

const { confirmState } = useConfirmDialog()
</script>

<template>
  <div
    v-if="confirmState"
    class="modal-backdrop"
    @click.self="resolveConfirm(false)"
    @keydown.esc="resolveConfirm(false)"
  >
    <div
      class="modal confirm-dialog"
      :data-danger="confirmState.danger ? 'true' : 'false'"
      role="alertdialog"
      aria-modal="true"
      :aria-label="confirmState.title"
    >
      <h2 class="confirm-title">{{ confirmState.title }}</h2>
      <p class="confirm-message">{{ confirmState.message }}</p>
      <div class="modal-actions">
        <button type="button" class="button" @click="resolveConfirm(false)">{{ $t('取消') }}</button>
        <button
          type="button"
          class="button"
          :class="confirmState.danger ? 'danger' : 'primary'"
          @click="resolveConfirm(true)"
        >
          {{  confirmState.confirmLabel || $t('确认')  }}
        </button>
      </div>
    </div>
  </div>
</template>
