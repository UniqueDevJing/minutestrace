#!/usr/bin/env node
/**
 * Design token build step.
 *
 *   design/tokens/primitive.json     raw palette (no meaning attached)
 *   design/tokens/semantic.light.json  meaning for the light theme
 *   design/tokens/semantic.dark.json   meaning for the dark theme
 *   design/tokens/typography.json      font / size / leading / weight
 *   design/tokens/spacing.json         spacing scale
 *   design/tokens/radius.json          radius + motion
 *              |
 *              |  this script (no third-party dependency)
 *              v
 *   src/styles/tokens.css        :root            -> light values
 *   src/styles/tokens-dark.css   [data-theme=dark] -> dark values
 *
 * Run:  node scripts/build-tokens.mjs
 * Check: node scripts/build-tokens.mjs --check   (exit 1 if out of date)
 */
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const frontendRoot = resolve(here, '..')
const tokenDir = resolve(frontendRoot, 'design/tokens')
const outDir = resolve(frontendRoot, 'src/styles')

/** Which CSS variable prefix each top-level token group maps to. */
const PREFIX = {
  color: 'color',
  shadow: 'shadow',
  'focus-ring': 'focus-ring',
  font: 'font',
  size: 'text',
  leading: 'leading',
  weight: 'weight',
  tracking: 'tracking',
  space: 'space',
  radius: 'radius',
  duration: 'duration',
  ease: 'ease',
  layout: 'layout',
}

const readJson = (file) => JSON.parse(readFileSync(resolve(tokenDir, file), 'utf8'))

function flatten(source, prefix = '', out = {}) {
  for (const [key, value] of Object.entries(source)) {
    if (key.startsWith('$')) continue
    const name = prefix ? `${prefix}-${key}` : key
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      flatten(value, name, out)
    } else {
      out[name] = value
    }
  }
  return out
}

/**
 * Resolve `{palette.coral.600}` style references against the primitive
 * palette.  A reference must point at a primitive; referencing another
 * semantic token would make the two themes order-dependent.
 */
function resolveValue(value, primitives, where) {
  if (typeof value !== 'string') return value
  const match = value.match(/^\{([^}]+)\}$/)
  if (!match) return value
  const path = match[1].split('.')
  let node = primitives
  for (const segment of path) {
    node = node?.[segment]
    if (node === undefined) {
      throw new Error(`${where}: 无法解析引用 ${value}（缺少 ${path.join('.')}）`)
    }
  }
  if (typeof node !== 'string') {
    throw new Error(`${where}: 引用 ${value} 指向的不是颜色字面量`)
  }
  return node
}

function buildTokens(semantic, primitives, where) {
  const groups = {}
  for (const [group, payload] of Object.entries(semantic)) {
    if (group.startsWith('$')) continue
    const prefix = PREFIX[group]
    if (!prefix) {
      throw new Error(`${where}: 未知的令牌分组 "${group}"（需要在 PREFIX 表中登记）`)
    }
    // A group may hold a nested object (color.bg) or a single literal
    // (focus-ring).  The latter becomes the token named after the group.
    const entries = payload && typeof payload === 'object' && !Array.isArray(payload)
      ? Object.entries(flatten(payload, ''))
      : [['', payload]]
    for (const [name, value] of entries) {
      const cssName = `--${prefix}${name ? `-${name}` : ''}`
      groups[cssName] = resolveValue(value, primitives, `${where} ${group}.${name}`)
    }
  }
  return groups
}

function render(name, selector, tokens, note) {
  const lines = Object.keys(tokens)
    .sort()
    .map((key) => `  ${key}: ${tokens[key]};`)
  return [
    '/*',
    ` * ${name}`,
    ' *',
    ' * 由 scripts/build-tokens.mjs 自动生成，请勿手工编辑。',
    ` * ${note}`,
    ' */',
    `${selector} {`,
    ...lines,
    '}',
    '',
  ].join('\n')
}

/** Token files that contribute the same variables to both themes. */
const SHARED_FILES = ['typography.json', 'spacing.json', 'radius.json', 'layout.json']

const primitives = readJson('primitive.json').palette
const alpha = readJson('primitive.json').alpha
// References are written as {palette.coral.600} / {alpha.ink-13}.
const allPrimitives = { palette: primitives, alpha }

const light = buildTokens(readJson('semantic.light.json'), allPrimitives, 'semantic.light.json')
const dark = buildTokens(readJson('semantic.dark.json'), allPrimitives, 'semantic.dark.json')

// Typography, spacing, radius and layout are theme-independent, so they are
// merged into both token sets.
for (const file of SHARED_FILES) {
  const shared = buildTokens(readJson(file), allPrimitives, file)
  Object.assign(light, shared)
  Object.assign(dark, shared)
}

// The two themes must expose exactly the same token names, otherwise one of
// them would silently fall back to the other theme's value.
const lightKeys = Object.keys(light).sort()
const darkKeys = Object.keys(dark).sort()
const missingInDark = lightKeys.filter((key) => !darkKeys.includes(key))
const missingInLight = darkKeys.filter((key) => !lightKeys.includes(key))
if (missingInDark.length || missingInLight.length) {
  const detail = [
    missingInDark.length ? `深色缺少: ${missingInDark.join(', ')}` : '',
    missingInLight.length ? `浅色缺少: ${missingInLight.join(', ')}` : '',
  ].filter(Boolean).join('\n')
  throw new Error(`浅色与深色的令牌键不一致：\n${detail}`)
}

const lightCss = render(
  '浅色主题令牌',
  ':root',
  light,
  '令牌来源: design/tokens/*.json',
)
const darkCss = render(
  '深色主题令牌',
  '[data-theme="dark"]',
  dark,
  '令牌来源: design/tokens/*.json',
) + [
  '/*',
  ' * 当脚本被禁用时（隐私模式、JS 异常），跟随系统偏好。',
  ' * 显式选择 light 时这条规则不生效，选择 dark 时两条规则值一致。',
  ' */',
  '@media (prefers-color-scheme: dark) {',
  '  :root:not([data-theme="light"]) {',
  ...Object.keys(dark).sort().map((key) => `    ${key}: ${dark[key]};`),
  '  }',
  '}',
  '',
].join('\n')

mkdirSync(outDir, { recursive: true })
const outputs = [
  [resolve(outDir, 'tokens.css'), lightCss],
  [resolve(outDir, 'tokens-dark.css'), darkCss],
]

const check = process.argv.includes('--check')
let stale = false
for (const [file, content] of outputs) {
  if (check) {
    let current = ''
    try { current = readFileSync(file, 'utf8') } catch { current = '' }
    if (current !== content) {
      console.error(`[tokens] ${file} 与令牌源不一致，请运行: npm run build:tokens`)
      stale = true
    }
  } else {
    writeFileSync(file, content, 'utf8')
    console.log(`[tokens] 写入 ${file.replace(frontendRoot, 'frontend')}`)
  }
}

if (check) {
  if (stale) process.exit(1)
  console.log('[tokens] 令牌产物与源文件一致')
} else {
  console.log(`[tokens] 共生成 ${lightKeys.length} 个令牌（浅色 / 深色键集一致）`)
}
