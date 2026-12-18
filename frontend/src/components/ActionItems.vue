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
      <span class="detail-actions">
        <button class="button compact" :disabled="!items.length" @click="exportItems">{{ $t('导出 CSV（含证据原文）') }}</button>
        <button class="button compact" :disabled="loading" @click="load">{{ $t('刷新行动项') }}</button>
      </span>
    </header>
    <p v-if="error" class="notice error">{{ error }}</p>
    <div v-if="loading && !items.length" class="loading">{{ $t('正在加载行动项…') }}</div>
    <p v-else-if="!items.length">{{ $t('批准纪要后，行动项会进入这里。') }}</p>
    <div v-else class="inline-table-wrap">
      <table class="inline-table">
        <thead>
          <tr>
            <th>{{ $t('任务') }}</th>
            <th>{{ $t('负责人') }}</th>
            <th>{{ $t('截止时间') }}</th>
            <th>{{ $t('完成状态') }}</th>
            <th>{{ $t('当前状态') }}</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.id">
            <td class="inline-table-title">{{ item.title }}</td>
            <td>
              <input
                v-model="item.owner_name"
                class="inline-cell-input"
                :aria-label="$t('负责人')"
                required
                maxlength="80"
              />
            </td>
            <td>
              <input
                v-model="item.due_text"
                class="inline-cell-input"
                :aria-label="$t('截止时间')"
                required
                maxlength="80"
              />
            </td>
            <td>
              <select v-model="item.status" class="inline-cell-select" :aria-label="$t('完成状态')">
                <option value="open">{{ $t('待处理') }}</option>
                <option value="in_progress">{{ $t('进行中') }}</option>
                <option value="done">{{ $t('已完成') }}</option>
              </select>
            </td>
            <td><StatusBadge :status="item.status" /></td>
            <td class="inline-table-act">
              <button class="button compact" :disabled="busy" type="button" @click="save(item)">
                {{ $t('保存行动项') }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
