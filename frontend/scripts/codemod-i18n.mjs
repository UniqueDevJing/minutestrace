#!/usr/bin/env node
/**
 * Externalise every piece of interface copy into the message catalogues.
 *
 * The transformation has to survive real templates, not toy ones: text that
 * is interleaved with an interpolation is one sentence and becomes one key
 * (`共 {p0} 条`), a ternary picks a phrase rather than a sentence
 * (`cond ? '甲' : '乙'` becomes `cond ? $t('甲') : $t('乙')`), and a template
 * literal keeps its placeholders (`已归档 ${n} 条` becomes
 * `$t('已归档 {p0} 条', { p0: n })`).
 *
 * Keys are the Chinese source text, so the Chinese catalogue is an identity
 * map by construction and a key can never drift away from the wording it
 * stands for.  The English catalogue is generated as a pending file that a
 * translator fills in.
 *
 * Run: node scripts/codemod-i18n.mjs
 */
import { readdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  hasCjk,
  jsString,
  normalizeWhitespace,
  splitInterpolations,
  transformExpression,
} from './lib/i18n-scan.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const frontendRoot = resolve(here, '..')
const sourceRoot = resolve(frontendRoot, 'src')

/** Attributes whose static value is read by a human. */
const DISPLAY_ATTRS = new Set([
  'aria-label',
  'aria-description',
  'alt',
  'caption',
  'description',
  'empty-hint',
  'empty-title',
  'hint',
  'label',
  'placeholder',
  'series-name',
  'summary',
  'text',
  'title',
  'tooltip',
  'unit',
])

/** Files that are the runtime itself and must not be rewritten. */
const SKIP_FILES = new Set(['design/i18n.ts'])

function walk(dir) {
  const out = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walk(full))
    else if (/\.(vue|ts)$/.test(entry.name)) out.push(full)
  }
  return out
}

/** Index of the `>` that closes a tag, ignoring the ones inside quotes. */
function findTagEnd(source, start) {
  let quote = null
  let i = start + 1
  while (i < source.length) {
    const char = source[i]
    if (quote) {
      if (char === quote) quote = null
    } else if (char === '"' || char === "'") {
      quote = char
    } else if (char === '>') {
      return i + 1
    }
    i += 1
  }
  return source.length
}

/**
 * Find the `</tag>` that closes the block opened at `from`.
 *
 * `<template>` blocks nest -- `<template #slot>` inside a table -- so the
 * depth has to be counted.  A plain `indexOf` would stop at the inner one
 * and leave half of the template outside the transformation.
 */
function findBlockEnd(source, tag, from) {
  const openRe = new RegExp(`<${tag}(?=[\\s>])`, 'g')
  const closeRe = new RegExp(`</${tag}\\s*>`, 'g')
  let depth = 1
  let pos = from
  for (;;) {
    openRe.lastIndex = pos
    closeRe.lastIndex = pos
    const open = openRe.exec(source)
    const close = closeRe.exec(source)
    if (!close) return source.length
    if (open && open.index < close.index) {
      depth += 1
      pos = open.index + 1
      continue
    }
    depth -= 1
    pos = close.index + close[0].length
    if (depth === 0) return close.index
  }
}

/**
 * Split a single-file component into its top-level blocks.
 *
 * The opening tag has to be read with quote awareness: a component may
 * declare `generic="T extends Record<string, any>"`, and a naive `<script
 * ([^>]*)>` stops in the middle of that type and hands the rest of the file
 * to the transformer.
 */
function splitBlocks(source) {
  const blocks = []
  let pos = 0
  const openRe = /<(script|template|style)(\s[^>]*)?>/g
  let match
  while ((match = openRe.exec(source))) {
    const tag = match[1]
    const start = match.index
    const contentStart = findTagEnd(source, start)
    const contentEnd = findBlockEnd(source, tag, contentStart)
    const closeLength = source.slice(contentEnd).match(new RegExp(`</${tag}\\s*>`))?.[0].length ?? 0
    blocks.push({
      tag,
      attrs: source.slice(start + tag.length + 1, contentStart - 1),
      content: source.slice(contentStart, contentEnd),
      start,
      contentStart,
      contentEnd,
      end: contentEnd + closeLength,
    })
    openRe.lastIndex = contentEnd + closeLength
    pos = contentEnd + closeLength
  }
  return blocks
}

/**
 * One run of template content: the text and the interpolations between two
 * tags.  When it contains Chinese it becomes a single translation unit.
 */
function transformContent(content, collect) {
  if (!content) return content
  const segments = splitInterpolations(content)
  const hasText = segments.some((s) => s.type === 'text' && hasCjk(s.value))

  if (!hasText) {
    return segments
      .map((s) => {
        if (s.type === 'text') return s.value
        const next = transformExpression(s.value, '$t', collect)
        // An interpolation that needed no work is left exactly as it was:
        // re-emitting it would only add whitespace to the diff.
        return next === s.value ? s.raw : `{{ ${next} }}`
      })
      .join('')
  }

  const parts = []
  const params = []
  for (const segment of segments) {
    if (segment.type === 'text') {
      parts.push(segment.value)
    } else {
      const name = `p${params.length}`
      params.push({ name, expr: segment.value })
      parts.push(`{${name}}`)
    }
  }
  const key = normalizeWhitespace(parts.join(''))
  if (!key) return content

  collect(key)
  if (!params.length) return `{{ $t(${jsString(key)}) }}`
  const args = params
    .map((p) => `${p.name}: ${transformExpression(p.expr, '$t', collect)}`)
    .join(', ')
  return `{{ $t(${jsString(key)}, { ${args} }) }}`
}

/** Rewrite the attributes of a single tag. */
function transformTag(tagSource, collect) {
  if (tagSource.startsWith('</')) return tagSource
  const nameMatch = tagSource.match(/^<([^\s/>]+)/)
  if (!nameMatch) return tagSource

  let out = nameMatch[0]
  let pos = nameMatch[0].length
  const n = tagSource.length

  while (pos < n) {
    while (pos < n && /\s/.test(tagSource[pos])) {
      out += tagSource[pos]
      pos += 1
    }
    if (pos >= n) break
    if (tagSource[pos] === '>') {
      out += '>'
      pos += 1
      break
    }
    if (tagSource[pos] === '/' && tagSource[pos + 1] === '>') {
      out += '/>'
      pos += 2
      break
    }

    const attrStart = pos
    while (pos < n && /[^\s=/>]/.test(tagSource[pos])) pos += 1
    const attrName = tagSource.slice(attrStart, pos)

    let probe = pos
    while (probe < n && /\s/.test(tagSource[probe])) probe += 1
    if (tagSource[probe] !== '=') {
      out += attrName
      continue
    }
    probe += 1
    while (probe < n && /\s/.test(tagSource[probe])) probe += 1

    const quote = tagSource[probe]
    if (quote !== '"' && quote !== "'") {
      const valueStart = probe
      while (probe < n && !/[\s>]/.test(tagSource[probe])) probe += 1
      out += `${attrName}=${tagSource.slice(valueStart, probe)}`
      pos = probe
      continue
    }

    const valueStart = probe + 1
    const valueEnd = tagSource.indexOf(quote, valueStart)
    const value = tagSource.slice(valueStart, valueEnd)
    const after = valueEnd + 1
    const bound =
      attrName.startsWith(':') ||
      attrName.startsWith('@') ||
      attrName.startsWith('v-bind:') ||
      attrName.startsWith('v-on:') ||
      attrName.startsWith('v-if') ||
      attrName.startsWith('v-else-if') ||
      attrName.startsWith('v-show') ||
      attrName.startsWith('v-for')

    if (bound) {
      out += `${attrName}="${transformExpression(value, '$t', collect)}"`
    } else if (DISPLAY_ATTRS.has(attrName) && hasCjk(value)) {
      const key = normalizeWhitespace(value)
      collect(key)
      out += `:${attrName}="$t(${jsString(key)})"`
    } else {
      out += tagSource.slice(attrStart, after)
    }
    pos = after
  }

  out += tagSource.slice(pos)
  return out
}

function transformTemplate(html, collect) {
  let out = ''
  let i = 0
  const n = html.length
  while (i < n) {
    const lt = html.indexOf('<', i)
    if (lt === -1) {
      out += transformContent(html.slice(i), collect)
      break
    }
    out += transformContent(html.slice(i, lt), collect)
    if (html.startsWith('<!--', lt)) {
      const end = html.indexOf('-->', lt)
      const stop = end === -1 ? n : end + 3
      out += html.slice(lt, stop)
      i = stop
      continue
    }
    const tagEnd = findTagEnd(html, lt)
    out += transformTag(html.slice(lt, tagEnd), collect)
    i = tagEnd
  }
  return out
}

/** The relative specifier that reaches `src/design/i18n` from `file`. */
function importPathFor(file) {
  const target = join(sourceRoot, 'design', 'i18n')
  let specifier = relative(dirname(file), target).replace(/\\/g, '/')
  if (!specifier.startsWith('.')) specifier = `./${specifier}`
  return specifier
}

/**
 * The offset just after the run of import statements at the top of a block.
 *
 * An import may span several lines -- `import {\n  A,\n  B,\n} from 'x'` --
 * so the statement has to be read with brace and quote awareness instead of
 * being matched line by line.
 */
function leadingImportEnd(source, from) {
  let index = from
  let lastEnd = from
  while (index < source.length) {
    const rest = source.slice(index)
    const match = /^\s*import\b/.exec(rest)
    if (!match) break
    let cursor = index + match[0].length
    let depth = 0
    let quote = null
    while (cursor < source.length) {
      const char = source[cursor]
      if (quote) {
        if (char === quote) quote = null
      } else if (char === '"' || char === "'") {
        quote = char
      } else if (char === '{' || char === '(' || char === '[') {
        depth += 1
      } else if (char === '}' || char === ')' || char === ']') {
        depth -= 1
      } else if (char === '\n' && depth === 0) {
        break
      }
      cursor += 1
    }
    index = cursor + 1
    lastEnd = index
  }
  return lastEnd
}

/**
 * The line ending a file already uses.
 *
 * The repository carries both CRLF and LF files.  Inserting text with the
 * wrong ending leaves a file with mixed line endings, which every later
 * diff then reports as a rewrite of the whole file.
 */
function detectEol(source) {
  const crlf = (source.match(/\r\n/g) || []).length
  const lf = (source.match(/(?<!\r)\n/g) || []).length
  return crlf > lf ? '\r\n' : '\n'
}

function ensureImport(source, file) {
  // `$t(...)` is the template-wide global; only a bare `translate(...)` in a
  // module needs an import.  The alias is deliberately not `t`: a component
  // that destructures a local `t` would otherwise shadow the import.
  if (!/(?<![$\w])translate\(\s*['"]/.test(source)) return source
  const specifier = importPathFor(file)
  const statement = `import { translate } from '${specifier}'`
  if (source.includes(statement)) return source

  const eol = detectEol(source)
  const scriptBlock = splitBlocks(source).find((block) => block.tag === 'script')
  if (scriptBlock) {
    const offset = leadingImportEnd(source, scriptBlock.contentStart)
    if (offset > scriptBlock.contentStart) {
      return `${source.slice(0, offset)}${statement}${eol}${source.slice(offset)}`
    }
    return `${source.slice(0, scriptBlock.contentStart)}${eol}${statement}${eol}${source.slice(scriptBlock.contentStart)}`
  }

  // A plain module: the import goes above the code but below the file
  // comment, so the comment keeps describing the file.
  const comment = source.match(/^\/\*\*[\s\S]*?\*\/\s*/)
  const offset = comment ? comment[0].length : 0
  return `${source.slice(0, offset)}${statement}${eol}${source.slice(offset)}`
}

const catalogue = new Map()

function collect(key) {
  if (!key) return
  if (!catalogue.has(key)) catalogue.set(key, { key, places: [] })
}

function transformFile(file) {
  const raw = readFileSync(file, 'utf8')
  const relativePath = relative(frontendRoot, file).replace(/\\/g, '/')
  if (SKIP_FILES.has(relativePath.replace(/^src\//, ''))) return false

  const localCollect = (key) => {
    collect(key)
    catalogue.get(key).places.push(relativePath)
  }

  if (file.endsWith('.ts')) {
    const next = transformExpression(raw, 'translate', localCollect)
    if (next === raw) return false
    writeFileSync(file, ensureImport(next, file), 'utf8')
    return true
  }

  const blocks = splitBlocks(raw)
  let source = raw
  // The blocks are rewritten from the back so that the offsets of the ones
  // that are still ahead stay valid.
  for (const block of [...blocks].reverse()) {
    let next = block.content
    if (block.tag === 'template') next = transformTemplate(block.content, localCollect)
    else if (block.tag === 'script') next = transformExpression(block.content, 'translate', localCollect)
    if (next === block.content) continue
    source = source.slice(0, block.contentStart) + next + source.slice(block.contentEnd)
  }
  source = ensureImport(source, file)
  if (source === raw) return false
  writeFileSync(file, source, 'utf8')
  return true
}

let changed = 0
for (const file of walk(sourceRoot)) {
  const relativePath = relative(frontendRoot, file).replace(/\\/g, '/')
  if (relativePath.startsWith('locales/')) continue
  if (transformFile(file)) {
    changed += 1
    console.log(`[codemod] ${relativePath}`)
  }
}

const keys = [...catalogue.keys()].sort()
const localeDir = join(sourceRoot, 'locales')
if (!existsSync(localeDir)) {
  console.log(`[codemod] 缺少 ${localeDir}，请先创建目录`)
  process.exit(1)
}

const zhPath = join(localeDir, 'zh-CN.ts')
const existingZh = existsSync(zhPath) ? readFileSync(zhPath, 'utf8') : ''
const preserved = new Set()
for (const match of existingZh.matchAll(/^\s{2}'((?:[^'\\]|\\.)*)':/gm)) {
  preserved.add(match[1].replace(/\\'/g, "'").replace(/\\\\/g, '\\'))
}

// The catalogue is a merge, not a replacement: a key that was added by hand
// stays until the code that uses it is gone.
for (const key of preserved) {
  if (!catalogue.has(key)) catalogue.set(key, { key, places: [] })
}

const keys = [...catalogue.keys()].sort()
const zhLines = keys.map((key) => `  ${jsString(key)}: ${jsString(key)},`)
writeFileSync(
  zhPath,
  `/**
 * 简体中文消息目录。
 *
 * 键就是中文原文，所以这份目录是一个恒等映射：它不提供信息，它保证信息
 * 不会丢失。英文目录负责真正的翻译。
 *
 * 这个文件由 scripts/codemod-i18n.mjs 生成，请不要手工编辑。
 */

export const zhCN: Record<string, string> = {
${zhLines.join('\n')}
}
`,
  'utf8',
)

const pendingPath = join(localeDir, 'en.pending.json')
const pending = {}
for (const key of keys) pending[key] = ''
writeFileSync(pendingPath, `${JSON.stringify(pending, null, 2)}\n`, 'utf8')

console.log(`[codemod] ${changed} 个文件已改写，${keys.length} 条文案进入目录`)
console.log(`[codemod] ${relative(localeDir, pendingPath)} 等待翻译`)
if (preserved.size) console.log(`[codemod] 目录中保留了 ${preserved.size} 条既有键`)
