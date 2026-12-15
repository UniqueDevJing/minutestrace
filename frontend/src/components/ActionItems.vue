<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, downloadActionItems } from '../api'
const props = defineProps<{ meetingId: number }>()
const items = ref<any[]>([]); const error = ref(''); const busy = ref(false)
async function load() {
  try { items.value = (await api(`/meetings/${props.meetingId}/action-items`)).items }
  catch (e:any) { error.value = e.message }
}
async function save(item:any) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await api(`/meetings/${props.meetingId}/action-items/${item.id}`, { method: 'PATCH', body: JSON.stringify({ owner_name:item.owner_name, due_text:item.due_text, status:item.status }) }); await load() }
  catch (e:any) { error.value = e.message } finally { busy.value = false }
}
async function exportItems() {
  try { await downloadActionItems(props.meetingId, 'csv') }
  catch (e:any) { error.value = e.message }
}
onMounted(load)
</script>
<template>
  <section class="card" style="margin-top:16px" aria-label="行动项跟踪">
    <header class="card-header"><h2>行动项跟踪</h2><span style="display:flex;gap:8px"><button class="button compact" :disabled="!items.length" @click="exportItems">导出 CSV（含证据原文）</button><button class="button compact" :disabled="busy" @click="load">刷新行动项</button></span></header>
    <p v-if="error" class="notice error">{{ error }}</p>
    <p v-if="!items.length">批准纪要后，行动项会进入这里。</p>
    <form v-for="item in items" :key="item.id" class="card paper" @submit.prevent="save(item)">
      <h3>{{ item.title }}</h3>
      <div class="form-grid">
        <label>负责人<input v-model="item.owner_name" required maxlength="80"></label>
        <label>截止时间<input v-model="item.due_text" required maxlength="80"></label>
        <label>完成状态<select v-model="item.status"><option value="open">待处理</option><option value="in_progress">进行中</option><option value="done">已完成</option></select></label>
        <button class="button compact" :disabled="busy" type="submit">保存行动项</button>
      </div>
    </form>
  </section>
</template>
