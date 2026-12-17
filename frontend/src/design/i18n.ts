/**
 * Interface language.
 *
 * Every piece of wording the user can read lives in a message catalog
 * instead of in the template.  That is what makes the second language
 * possible at all: a string that is written into a template can only be
 * changed by changing the template, and one component holds a hundred of
 * them.
 *
 * The catalogue is a flat map of dotted keys.  A missing key falls back
 * to the base language and then to the key itself, so a half-finished
 * translation degrades into English rather than into a blank screen.
 */

import { computed, ref } from 'vue'
import { en } from '../locales/en'
import { zhCN } from '../locales/zh-CN'

export type Locale = 'zh-CN' | 'en'

export const LOCALES: Locale[] = ['zh-CN', 'en']
export const DEFAULT_LOCALE: Locale = 'zh-CN'
export const LOCALE_STORAGE_KEY = 'mt-locale'

export const LOCALE_LABELS: Record<Locale, string> = {
  'zh-CN': '简体中文',
  en: 'English',
}

/**
 * The name of a language, in the language that is currently in effect.
 *
 * A static map would freeze the name in the language that was active when
 * the module loaded, so the label is resolved when it is read.
 */
export function localeLabel(value: Locale = locale.value): string {
  if (value === 'en') return 'English'
  return translate('简体中文')
}

export type MessageCatalog = Record<string, string>

const catalogs: Record<Locale, MessageCatalog> = {
  'zh-CN': zhCN,
  en,
}

const isLocale = (value: unknown): value is Locale =>
  typeof value === 'string' && (LOCALES as string[]).includes(value)

function readLocale(): Locale {
  try {
    const stored = window.localStorage.getItem(LOCALE_STORAGE_KEY)
    if (isLocale(stored)) return stored
  } catch {
    // Private mode can throw on localStorage access; the default still works.
  }
  const navigatorLanguage = typeof navigator !== 'undefined' ? navigator.language : ''
  if (navigatorLanguage.toLowerCase().startsWith('en')) return 'en'
  return DEFAULT_LOCALE
}

function writeLocale(locale: Locale) {
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale)
  } catch {
    // Persisting is best-effort; the in-memory locale still applies.
  }
}

const locale = ref<Locale>(readLocale())

function applyLocale(value: Locale) {
  if (typeof document !== 'undefined') {
    document.documentElement.lang = value
  }
}

applyLocale(locale.value)

/** Translate a key, with optional `{placeholder}` substitution. */
export function translate(
  key: string,
  params?: Record<string, string | number | null | undefined>,
  override?: Locale,
): string {
  const target = override ?? locale.value
  const template = catalogs[target]?.[key] ?? catalogs[DEFAULT_LOCALE]?.[key] ?? key
  if (!params) return template
  return template.replace(/\{(\w+)\}/g, (match, name: string) => {
    const value = params[name]
    return value === undefined || value === null ? match : String(value)
  })
}

export function setLocale(value: Locale) {
  locale.value = value
  writeLocale(value)
  applyLocale(value)
}

/** The language that is in effect right now. */
export function currentLocale(): Locale {
  return locale.value
}

export function useI18n() {
  return {
    locale: computed(() => locale.value),
    localeLabel: computed(() => LOCALE_LABELS[locale.value]),
    t: translate,
    setLocale,
    toggle: () => setLocale(locale.value === 'zh-CN' ? 'en' : 'zh-CN'),
  }
}

/**
 * A tiny helper for components that only need the function.  Calling it
 * inside a template keeps the lookup reactive, because ``locale`` is read
 * on every call.
 */
export function t(key: string, params?: Record<string, string | number | null | undefined>) {
  return translate(key, params)
}

export const __messages = catalogs
