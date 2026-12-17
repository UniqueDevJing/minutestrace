<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, downloadActionItems } from '../api'
import StatusBadge from '../components/StatusBadge.vue'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const props = defineProps<{ meetingId: number }>()
const items = ref<any[]>([])
const error = ref('')
const busy = ref(false)
const loading = ref(false)

async function load() {
  loading.value = true
  error.value = ''
  try {
    items.value = (await api(`/meetings/${props.meetingId}/action-items`)).items
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('行动项加载失败'), e.message)
  } finally {
    loading.value = false
  }
}

async function save(item: any) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api(`/meetings/${props.meetingId}/action-items/${item.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ owner_name: item.owner_name, due_text: item.due_text, status: item.status }),
    })
    toast.success(translate('行动项已保存'), item.title)
    await load()
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('保存失败'), e.message)
  } finally {
    busy.value = false
  }
}

async function exportItems() {
  try {
    await downloadActionItems(props.meetingId, 'csv')
    toast.success(translate('导出完成'), translate('CSV 含每条行动项的证据原文'))
  } catch (e: any) {
    error.value = e.message
    toast.error(translate('导出失败'), e.message)
  }
}

onMounted(load)
</script>

<template>
  <section class="card" style="margin-top:16px" :aria-label="$t('行动项跟踪')">
    <header class="card-header">
      <h2>{{ $t('行动项跟踪') }}</h2>
      <span style="display:flex;gap:8px">
        <button class="button compact" :disabled="!items.length" @click="exportItems">{{ $t('导出 CSV（含证据原文）') }}</button>
        <button class="button compact" :disabled="loading" @click="load">{{ $t('刷新行动项') }}</button>
      </span>
    </header>
    <p v-if="error" class="notice error">{{ error }}</p>
    <div v-if="loading && !items.length" class="loading">{{ $t('正在加载行动项…') }}</div>
    <p v-else-if="!items.length">{{ $t('批准纪要后，行动项会进入这里。') }}</p>
    <form v-for="item in items" :key="item.id" class="card" style="margin-top:12px" @submit.prevent="save(item)">
      <h3>{{ item.title }}</h3>
      <div class="form-grid">
        <label class="field">{{ $t('负责人') }}<input v-model="item.owner_name" required maxlength="80"/></label>
        <label class="field">{{ $t('截止时间') }}<input v-model="item.due_text" required maxlength="80"/></label>
        <label class="field">{{ $t('完成状态') }}<select v-model="item.status">
            <option value="open">{{ $t('待处理') }}</option>
            <option value="in_progress">{{ $t('进行中') }}</option>
            <option value="done">{{ $t('已完成') }}</option>
          </select>
        </label>
        <div class="field">
          <span class="eyebrow">{{ $t('当前状态') }}</span>
          <StatusBadge :status="item.status" />
        </div>
        <button class="button compact" :disabled="busy" type="submit">{{ $t('保存行动项') }}</button>
      </div>
    </form>
  </section>
</template>
