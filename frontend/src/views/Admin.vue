<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { Activity, Cpu, Database, RefreshCw, Save, Users, WandSparkles } from '@lucide/vue'
import { api } from '../api'
import StatusBadge from '../components/StatusBadge.vue'
import { purposeLabel } from '../design/status'
import { toast } from '../design/toast'

import { translate } from '../design/i18n'

const section = ref<'observability' | 'models' | 'prompts' | 'organization'>('observability')
const data = ref<any>(null)
const models = ref<any[]>([])
const prompts = ref<any[]>([])
const departments = ref<any[]>([])
const employees = ref<any[]>([])
const error = ref('')
const saving = ref<number | string>('')
const newDepartment = reactive({ name: '', code: '' })
const newEmployee = reactive({ username: '', display_name: '', password: '', role: 'employee', department_id: '', title: '' })

async function load() {
  error.value = ''
  try {
    const [observability, modelData, promptData, departmentData, employeeData] = await Promise.all([
      api('/admin/observability'), api('/admin/models'), api('/admin/prompts'), api('/admin/departments'), api('/admin/employees'),
    ])
    data.value = observability; models.value = modelData.items; prompts.value = promptData.items
    departments.value = departmentData.items; employees.value = employeeData.items
  } catch (reason: any) {
    error.value = reason.message
    toast.error(translate('加载失败'), reason.message)
  }
}

async function saveModel(item: any) {
  saving.value = `model-${item.purpose}`
  try {
    Object.assign(item, await api(`/admin/models/${item.purpose}`, { method: 'PUT', body: JSON.stringify({ model: item.model, base_url: item.base_url, provider: item.provider, enabled: item.enabled }) }))
    toast.success(translate('模型配置已保存'), purposeLabel(item.purpose))
  } catch (reason: any) {
    error.value = reason.message
    toast.error(translate('保存模型配置失败'), reason.message)
  } finally { saving.value = '' }
}

async function savePrompt(item: any) {
  saving.value = `prompt-${item.id}`
  try {
    const created = await api('/admin/prompts', { method: 'POST', body: JSON.stringify({ purpose: item.purpose, name: item.name, template: item.template, variables: item.variables || [] }) })
    prompts.value.unshift(created)
    toast.success(translate('提示词版本已发布'), `${item.name} · V${created.version}`)
  } catch (reason: any) {
    error.value = reason.message
    toast.error(translate('发布提示词失败'), reason.message)
  } finally { saving.value = '' }
}

async function addDepartment() {
  if (!newDepartment.name || !newDepartment.code) return
  try {
    const created = await api('/admin/departments', { method: 'POST', body: JSON.stringify(newDepartment) })
    departments.value.push(created)
    newDepartment.name = ''; newDepartment.code = ''
    toast.success(translate('部门已创建'), created.name)
  } catch (reason: any) {
    error.value = reason.message
    toast.error(translate('创建部门失败'), reason.message)
  }
}

async function addEmployee() {
  try {
    const createdUsername = newEmployee.username
    await api('/admin/employees', { method: 'POST', body: JSON.stringify({ ...newEmployee, department_id: newEmployee.department_id ? Number(newEmployee.department_id) : null }) })
    Object.assign(newEmployee, { username: '', display_name: '', password: '', role: 'employee', department_id: '', title: '' })
    toast.success(translate('员工账号已创建'), createdUsername)
    await load()
  } catch (reason: any) {
    error.value = reason.message
    toast.error(translate('创建员工失败'), reason.message)
  }
}

const fmt = (value: string) => new Date(value).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
const purposeStats = computed(() => Object.entries(data.value?.summary?.by_purpose || {}).map(([purpose, value]: any) => ({ purpose, ...value })))
onMounted(load)
</script>

<template>
  <section class="page-heading admin-heading">
    <div><div class="eyebrow">{{ $t('Operations / Control room') }}</div><h1>{{ $t('看见模型如何工作，') }}<br>{{ $t('也能改它。') }}</h1><p>{{ $t('任务、模型、Prompt 和组织权限统一在一个低噪声控制舱。') }}</p></div>
    <button class="button" @click="load"><RefreshCw :size="17"/>{{ $t('刷新数据') }}</button>
  </section>
  <div v-if="error" class="notice error" style="margin-bottom:16px">{{ error }}</div>
  <nav class="admin-tabs" :aria-label="$t('管理员模块')">
    <button :class="{ active: section === 'observability' }" @click="section='observability'"><Activity :size="16"/>{{ $t('运行观测') }}</button>
    <button :class="{ active: section === 'models' }" @click="section='models'"><Cpu :size="16"/>{{ $t('模型配置') }}</button>
    <button :class="{ active: section === 'prompts' }" @click="section='prompts'"><WandSparkles :size="16"/>{{ $t('Prompt 版本') }}</button>
    <button :class="{ active: section === 'organization' }" @click="section='organization'"><Users :size="16"/>{{ $t('组织管理') }}</button>
  </nav>

  <div v-if="!data" class="loading">{{ $t('正在加载控制舱…') }}</div>
  <section v-else-if="section === 'observability'">
    <section class="grid four admin-stats">
      <article class="card stat-card"><Activity :size="20"/><div><span class="eyebrow">{{ $t('排队任务') }}</span><strong>{{data.summary.jobs_queued}}</strong></div></article>
      <article class="card stat-card"><Database :size="20"/><div><span class="eyebrow">{{ $t('失败任务') }}</span><strong>{{data.summary.jobs_failed}}</strong></div></article>
      <article class="card stat-card"><Cpu :size="20"/><div><span class="eyebrow">{{ $t('模型调用') }}</span><strong>{{data.summary.ai_calls}}</strong></div></article>
      <article class="card stat-card inverted"><Cpu :size="20"/><div><span class="eyebrow">{{ $t('模型失败') }}</span><strong>{{data.summary.ai_failures}}</strong></div></article>
    </section>
    <section class="grid two admin-grid">
      <article class="card"><header class="card-header"><div><div class="kicker">{{ $t('Job queue') }}</div><h2>{{ $t('任务队列') }}</h2></div></header><div class="list-stack"><div v-for="job in data.jobs.slice(0,12)" :key="job.id" class="list-row admin-row"><div><h3>{{job.kind}}</h3><p>{{ $t('#{p0} · meeting {p1} · 尝试 {p2}/{p3}', { p0: job.id, p1: job.meeting_id, p2: job.attempt, p3: job.max_attempts }) }}</p></div><StatusBadge :status="job.status" /><span class="mono">{{fmt(job.created_at)}}</span></div></div></article>
      <article class="card"><header class="card-header"><div><div class="kicker">{{ $t('AI calls') }}</div><h2>{{ $t('调用用途') }}</h2></div></header><div v-if="!purposeStats.length" class="empty">{{ $t('尚无真实模型调用。无 API Key 时系统使用确定性降级。') }}</div><div v-else class="purpose-bars"><div v-for="item in purposeStats" :key="item.purpose" class="purpose-bar"><div><strong>{{purposeLabel(item.purpose)}}</strong><span>{{ $t('{p0} 次 · {p1} 成功', { p0: item.calls, p1: item.success }) }}</span></div><i :style="{ '--bar': `${Math.max(8, item.success / item.calls * 100)}%` }"/></div></div></article>
    </section>
  </section>

  <section v-else-if="section === 'models'" class="admin-stack">
    <article v-for="item in models" :key="item.purpose" class="card config-row"><div class="config-title"><div class="kicker">{{item.purpose}}</div><h2>{{purposeLabel(item.purpose)}}</h2><p>Provider：{{item.provider}}</p></div><div class="config-fields"><label>{{ $t('模型') }}<input v-model="item.model"></label><label>Base URL<input v-model="item.base_url"></label><label class="toggle"><input v-model="item.enabled" type="checkbox"><span>{{ $t('启用') }}</span></label><button class="button primary compact" :disabled="saving===`model-${item.purpose}`" @click="saveModel(item)"><Save :size="15"/>{{ $t('保存') }}</button></div></article>
  </section>

  <section v-else-if="section === 'prompts'" class="admin-stack">
    <article v-for="item in prompts" :key="item.id" class="card prompt-card"><header class="card-header"><div><div class="kicker">{{item.purpose}} · V{{item.version}}</div><h2>{{item.name}}</h2></div><StatusBadge :label="item.enabled ? $t('当前版本') : $t('历史版本')" :tone="item.enabled ? 'success' : 'neutral'"/></header><label :for="`prompt-tpl-${item.id}`" hidden>{{ item.name }}</label><textarea :id="`prompt-tpl-${item.id}`" v-model="item.template" rows="5"/><footer><span class="mono">{{ $t('{p0} · 新版本会保留历史记录', { p0: fmt(item.created_at) }) }}</span><button class="button compact" :disabled="saving===`prompt-${item.id}`" @click="savePrompt(item)"><Save :size="15"/>{{ $t('发布新版本') }}</button></footer></article>
  </section>

  <section v-else class="organization-grid">
    <article class="card"><header class="card-header"><div><div class="kicker">Departments</div><h2>{{ $t('部门') }}</h2></div></header><div class="inline-form"><label for="dept-name" hidden>{{ $t('部门名称') }}</label><input id="dept-name" v-model="newDepartment.name" :placeholder="$t('部门名称')"><label for="dept-code" hidden>{{ $t('编码') }}</label><input id="dept-code" v-model="newDepartment.code" :placeholder="$t('编码')"><button class="button primary compact" @click="addDepartment">{{ $t('新增') }}</button></div><div class="list-stack"><div v-for="item in departments" :key="item.id" class="list-row compact-row"><div><strong>{{item.name}}</strong><p>{{item.code}}</p></div><StatusBadge :label="item.enabled ? $t('启用') : $t('停用')" :tone="item.enabled ? 'success' : 'danger'"/></div></div></article>
    <article class="card"><header class="card-header"><div><div class="kicker">Employees</div><h2>{{ $t('员工账号') }}</h2></div></header><div class="employee-form"><label for="emp-username" hidden>{{ $t('登录账号') }}</label><input id="emp-username" v-model="newEmployee.username" :placeholder="$t('登录账号')"><label for="emp-display" hidden>{{ $t('显示名称') }}</label><input id="emp-display" v-model="newEmployee.display_name" :placeholder="$t('显示名称')"><label for="emp-password" hidden>{{ $t('初始密码') }}</label><input id="emp-password" v-model="newEmployee.password" type="password" :placeholder="$t('初始密码')"><label for="emp-title" hidden>{{ $t('职位') }}</label><input id="emp-title" v-model="newEmployee.title" :placeholder="$t('职位')"><label for="emp-dept" hidden>{{ $t('选择部门') }}</label><select id="emp-dept" v-model="newEmployee.department_id"><option value="">{{ $t('选择部门') }}</option><option v-for="item in departments" :key="item.id" :value="String(item.id)">{{item.name}}</option></select><button class="button primary compact" @click="addEmployee">{{ $t('创建员工') }}</button></div><div class="list-stack"><div v-for="item in employees" :key="item.id" class="list-row compact-row"><div><strong>{{item.display_name}}</strong><p>{{item.username}} · {{ item.department_name||$t('未分配') }}</p></div><StatusBadge :label="item.enabled ? $t('启用') : $t('停用')" :tone="item.enabled ? 'success' : 'danger'"/></div></div></article>
  </section>
</template>
