<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { Eye, EyeOff } from '@lucide/vue'
import { api, session } from '../api'
import { toast } from '../design/toast'
import { translate } from '../design/i18n'

const router = useRouter()
const isDev = import.meta.env.DEV
const username = ref(isDev ? 'demo' : '')
const password = ref(isDev ? 'demo123456' : '')
const showPassword = ref(false)
const busy = ref(false)
const error = ref('')

async function login() {
  busy.value = true
  error.value = ''
  try {
    const result = await api('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username: username.value, password: password.value }),
    })
    /* The server sets the httpOnly auth cookie; only the profile is kept here. */
    session.user = result.user
    toast.success(translate('登录成功'), result.user?.display_name || '')
    router.push('/')
  } catch (reason: any) {
    error.value = reason.message
    toast.error(translate('登录失败'), reason.message)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <main class="login-page">
    <div class="login-aurora" aria-hidden="true">
      <div class="login-orb login-orb-a" />
      <div class="login-orb login-orb-b" />
      <div class="login-orb login-orb-c" />
      <svg class="login-wave" viewBox="0 0 1440 160" preserveAspectRatio="none" fill="none">
        <path d="M0 80 Q 180 20, 360 80 T 720 80 T 1080 80 T 1440 80" stroke="url(#mtWaveGrad)" stroke-width="1.5" />
        <path d="M0 85 Q 200 135, 400 85 T 800 85 T 1200 85 T 1440 85" stroke="url(#mtWaveGrad)" stroke-width="1" opacity="0.6" />
        <defs>
          <linearGradient id="mtWaveGrad" x1="0" y1="0" x2="1440" y2="0" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stop-color="transparent" />
            <stop offset="30%" stop-color="#266df0" />
            <stop offset="70%" stop-color="#7c3aed" />
            <stop offset="100%" stop-color="transparent" />
          </linearGradient>
        </defs>
      </svg>
    </div>

    <header class="login-topbar">
      <RouterLink class="login-brand" to="/login">
        <span class="login-brand-mark">M</span>
        <span>MinutesTrace</span>
      </RouterLink>
    </header>

    <section class="login-stage">
      <form class="login-glass-card" @submit.prevent="login">
        <h1 class="login-title">{{ $t('登录') }}</h1>

        <div v-if="error" class="notice error">{{ error }}</div>

        <div class="field">
          <label for="username">{{ $t('账号') }}</label>
          <input
            id="username"
            v-model="username"
            autocomplete="username"
            :placeholder="$t('账号')"
            required
          />
        </div>

        <div class="field">
          <label for="password">{{ $t('密码') }}</label>
          <div class="login-pw-wrap">
            <input
              id="password"
              v-model="password"
              :type="showPassword ? 'text' : 'password'"
              autocomplete="current-password"
              :placeholder="$t('密码')"
              required
              minlength="8"
            />
            <button
              type="button"
              class="login-pw-toggle"
              :aria-label="$t('显示或隐藏密码')"
              @click="showPassword = !showPassword"
            >
              <EyeOff v-if="showPassword" :size="16" />
              <Eye v-else :size="16" />
            </button>
          </div>
        </div>

        <button type="submit" class="button primary login-submit" :disabled="busy">
          {{ busy ? $t('正在验证…') : $t('登录') }}
        </button>
      </form>
    </section>
  </main>
</template>
