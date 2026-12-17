/**
 * Theme control: system / light / dark.
 *
 * The first frame is settled by an inline script in index.html, which reads
 * the same storage key before Vue boots.  This module keeps that decision
 * live afterwards -- switching the OS appearance while the app is open
 * updates the page immediately, and the user can override it.
 */
import { translate } from './i18n'
import { computed, ref } from 'vue'

export type ThemePreference = 'system' | 'light' | 'dark'
export type ResolvedTheme = 'light' | 'dark'

export const THEME_STORAGE_KEY = 'mt-theme'

const isThemePreference = (value: unknown): value is ThemePreference =>
  value === 'system' || value === 'light' || value === 'dark'

function readPreference(): ThemePreference {
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY)
    if (isThemePreference(stored)) return stored
  } catch {
    // Private mode can throw on localStorage access.  The default still works.
  }
  return 'system'
}

function writePreference(value: ThemePreference) {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, value)
  } catch {
    // Persisting is best-effort; the in-memory preference still applies.
  }
}

function systemPrefersDark(): boolean {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-color-scheme: dark)').matches
}

function resolve(preference: ThemePreference): ResolvedTheme {
  if (preference === 'system') return systemPrefersDark() ? 'dark' : 'light'
  return preference
}

const preference = ref<ThemePreference>(readPreference())
const resolved = ref<ResolvedTheme>(resolve(preference.value))

function applyTheme(theme: ResolvedTheme) {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.dataset.theme = theme
  // Without color-scheme the scrollbar and native controls keep the
  // light rendering in dark mode.
  root.style.colorScheme = theme
}

function commit(next: ThemePreference) {
  preference.value = next
  writePreference(next)
  const theme = resolve(next)
  resolved.value = theme
  applyTheme(theme)
}

if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  const query = window.matchMedia('(prefers-color-scheme: dark)')
  const onSystemChange = () => {
    if (preference.value !== 'system') return
    const theme = systemPrefersDark() ? 'dark' : 'light'
    resolved.value = theme
    applyTheme(theme)
  }
  if (typeof query.addEventListener === 'function') {
    query.addEventListener('change', onSystemChange)
  } else if (typeof query.addListener === 'function') {
    query.addListener(onSystemChange)
  }
}

applyTheme(resolved.value)

export function useTheme() {
  return {
    preference: computed(() => preference.value),
    resolved: computed(() => resolved.value),
    isDark: computed(() => resolved.value === 'dark'),
    setPreference: commit,
    /** Cycles system -> light -> dark -> system. */
    cycle() {
      const order: ThemePreference[] = ['system', 'light', 'dark']
      const index = order.indexOf(preference.value)
      commit(order[(index + 1) % order.length])
    },
  }
}

/**
 * The theme names.
 *
 * These are message keys rather than finished labels: the map is built while
 * the module loads, so a label translated here would stay in one language
 * for the whole session.  `themeLabel` resolves the key when it is read.
 */
export const THEME_LABEL: Record<ThemePreference, string> = {
  system: '跟随系统',
  light: '浅色',
  dark: '深色',
}

export function themeLabel(preference: ThemePreference): string {
  return translate(THEME_LABEL[preference] ?? THEME_LABEL.system)
}

export const THEME_ICON: Record<ThemePreference, string> = {
  system: 'system',
  light: 'light',
  dark: 'dark',
}
