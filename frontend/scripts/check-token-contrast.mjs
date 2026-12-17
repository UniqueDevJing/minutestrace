#!/usr/bin/env node
/**
 * Token contrast gate.
 *
 * A colour palette can look right and still be unreadable.  This script
 * checks the pairings the design system actually supports -- "body text on a
 * card", "a success label on a success tint", "a rail label on the rail" --
 * against the WCAG AA threshold of 4.5:1 and reports the ones that fail.
 *
 * It reads the generated CSS, so it checks what is actually shipped rather
 * than what the token files say.
 *
 * Run: node scripts/check-token-contrast.mjs
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const frontendRoot = resolve(here, '..')

const AA = 4.5

/**
 * The foreground/background pairings the design system promises.  A token
 * that is not listed here is not a supported combination, so it is not
 * tested -- otherwise the matrix would force compromises on combinations
 * the interface never renders.
 *
 * Two rules decide what belongs here:
 *   - A coloured token that is only used as a fill (the green pulse dot,
 *     the amber warning border) is never a foreground, so pairing it with
 *     its own tint is not a supported combination.  The "-strong" variants
 *     exist for exactly that case: coloured text on a coloured tint.
 *   - "--color-primary" is a fill and a stroke colour.  Text on the primary
 *     colour uses "--color-on-primary" instead.
 */
const PAIRINGS = [
  ['text', 'surface'],
  ['text', 'surface-raised'],
  ['text', 'surface-sunken'],
  ['text', 'bg'],
  ['text', 'bg-subtle'],
  ['text-secondary', 'surface'],
  ['text-secondary', 'surface-raised'],
  ['text-secondary', 'surface-sunken'],
  ['text-secondary', 'bg'],
  ['text-secondary', 'bg-subtle'],
  ['text-muted', 'surface'],
  ['text-muted', 'surface-raised'],
  ['text-muted', 'surface-sunken'],
  ['text-muted', 'bg'],
  ['text-muted', 'bg-subtle'],
  ['primary', 'surface'],
  ['primary', 'surface-raised'],
  ['primary-strong', 'surface'],
  ['primary-strong', 'primary-subtle'],
  ['success-strong', 'success-subtle'],
  ['success-strong', 'surface'],
  ['warning-strong', 'warning-subtle'],
  ['warning-strong', 'surface'],
  ['danger-strong', 'danger-subtle'],
  ['danger-strong', 'surface'],
  ['info-strong', 'info-subtle'],
  ['info-strong', 'surface'],
  ['on-primary', 'primary'],
  ['on-primary', 'primary-hover'],
  ['rail-text', 'rail'],
  ['rail-text', 'rail-raised'],
  ['rail-text-muted', 'rail'],
  ['rail-text-muted', 'rail-raised'],
  ['rail-active', 'rail'],
  ['rail-active', 'rail-raised'],
  ['rail', 'rail-active'],
]

function parseTokens(file) {
  const css = readFileSync(file, 'utf8')
  const tokens = {}
  for (const match of css.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
    tokens[match[1]] = match[2].trim()
  }
  return tokens
}

function parseColor(value) {
  const text = value.trim()
  const hex = text.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i)
  if (hex) {
    const digits = hex[1].length === 3 ? hex[1].split('').map((c) => c + c).join('') : hex[1]
    return {
      r: parseInt(digits.slice(0, 2), 16),
      g: parseInt(digits.slice(2, 4), 16),
      b: parseInt(digits.slice(4, 6), 16),
      a: 1,
    }
  }
  const rgb = text.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)/i)
  if (rgb) {
    return {
      r: Number(rgb[1]),
      g: Number(rgb[2]),
      b: Number(rgb[3]),
      a: rgb[4] === undefined ? 1 : Number(rgb[4]),
    }
  }
  return null
}

/** A translucent colour only means something on top of something else. */
function composite(color, base) {
  if (!color || color.a >= 1) return color
  const alpha = color.a
  return {
    r: color.r * alpha + base.r * (1 - alpha),
    g: color.g * alpha + base.g * (1 - alpha),
    b: color.b * alpha + base.b * (1 - alpha),
    a: 1,
  }
}

function luminance({ r, g, b }) {
  const channel = (value) => {
    const srgb = value / 255
    return srgb <= 0.03928 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4
  }
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

function contrast(a, b) {
  const la = luminance(a)
  const lb = luminance(b)
  const light = Math.max(la, lb)
  const dark = Math.min(la, lb)
  return (light + 0.05) / (dark + 0.05)
}

const themes = [
  { name: '浅色', file: resolve(frontendRoot, 'src/styles/tokens.css') },
  { name: '深色', file: resolve(frontendRoot, 'src/styles/tokens-dark.css') },
]

const failures = []
let checked = 0

for (const theme of themes) {
  const tokens = parseTokens(theme.file)
  const surface = parseColor(tokens['--color-surface'] ?? '')
  for (const [foreground, background] of PAIRINGS) {
    const fg = parseColor(tokens[`--color-${foreground}`] ?? '')
    const bg = parseColor(tokens[`--color-${background}`] ?? '')
    if (!fg || !bg || !surface) {
      failures.push({ theme: theme.name, foreground, background, ratio: 0, note: '令牌缺失' })
      continue
    }
    checked += 1
    const ratio = contrast(fg, composite(bg, surface))
    if (ratio < AA) {
      failures.push({ theme: theme.name, foreground, background, ratio })
    }
  }
}

console.log('[contrast] 令牌对比度检查（WCAG AA = 4.5:1）')
console.log(`  已检查 ${checked} 组配对，覆盖 ${themes.length} 套主题`)

if (!failures.length) {
  console.log('\n[contrast] 全部配对通过')
  process.exit(0)
}

console.log('')
for (const failure of failures) {
  const fg = failure.note ? '?' : failure.ratio.toFixed(2)
  console.log(`  ✗ ${failure.theme}  ${failure.foreground} on ${failure.background}  ${fg}:1${failure.note ? `  (${failure.note})` : ''}`)
}
console.log(`\n[contrast] ${failures.length} 组配对未达标`)
process.exit(1)
