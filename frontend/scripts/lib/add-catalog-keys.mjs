import { readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { scanLiterals, scanUsedKeys } from './i18n-scan.mjs'

/**
 * Merge new message keys into both catalogues.
 *
 * The two catalogues have to stay in step: the Chinese file is the key set,
 * the English file is the wording.  A key that exists in one and not the
 * other is a hole in the interface, so the merge writes both from one
 * source of truth and keeps them in the same order.
 *
 * `--prune` drops the keys that no longer have a caller, which is what
 * keeps a renamed piece of copy from lingering in the dictionary.
 *
 * Usage: node scripts/lib/add-catalog-keys.mjs '<json>' [--prune]
 */
const payloadArg = process.argv[2] || '{}'
// `@path` reads the payload from a file, which keeps a long list of
// translations off the command line.
const payload = payloadArg.startsWith('@')
  ? JSON.parse(readFileSync(payloadArg.slice(1), 'utf8'))
  : JSON.parse(payloadArg)
const prune = process.argv.includes('--prune')
// `--force` rewrites the English wording of a key that already exists, which
// is how a placeholder translation gets replaced by the real one.
const force = process.argv.includes('--force')

function parse(file) {
  const source = readFileSync(file, 'utf8')
  const entries = []
  for (const match of source.matchAll(/^ {2}'((?:[^'\\]|\\.)*)': '((?:[^'\\]|\\.)*)',$/gm)) {
    entries.push([
      match[1].replace(/\\'/g, "'").replace(/\\\\/g, '\\'),
      match[2].replace(/\\'/g, "'").replace(/\\\\/g, '\\'),
    ])
  }
  return entries
}

function quote(value) {
  return `'${value.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}'`
}

const zhPath = join('src', 'locales', 'zh-CN.ts')
const enPath = join('src', 'locales', 'en.ts')

const zh = new Map(parse(zhPath))
const en = new Map(parse(enPath))

let added = 0
for (const [key, value] of Object.entries(payload)) {
  if (!zh.has(key)) {
    zh.set(key, key)
    added += 1
  }
  if (!en.has(key)) {
    en.set(key, value)
    added += 1
  } else if (force && en.get(key) !== value) {
    // The English wording is replaced; the Chinese side stays the identity.
    en.set(key, value)
    added += 1
  }
}

if (prune) {
  const used = new Set()
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        // The catalogues are the dictionary, not a caller of it.  Counting
        // them would make every key look used and prune would never remove
        // anything.
        if (full.includes(`${'locales'}`)) continue
        walk(full)
        continue
      }
      if (/\.(vue|ts)$/.test(entry.name)) {
        const raw = readFileSync(full, 'utf8')
        scanUsedKeys(raw, (key) => used.add(key))
        // A key can also be reached indirectly: a registry holds the key and
        // the accessor resolves it, and a lookup table maps a code to a key.
        // Those keys are used even though no call names them.
        scanLiterals(raw, (value) => {
          if (zh.has(value)) used.add(value)
        })
      }
    }
  }
  walk(join('src'))
  for (const key of [...zh.keys()]) {
    if (used.has(key)) continue
    zh.delete(key)
    en.delete(key)
    console.log(`[catalog] 移除无人使用的键：${key}`)
  }
}

const ordered = [...zh.keys()].sort()
const zhBody = ordered.map((key) => `  ${quote(key)}: ${quote(zh.get(key))},`).join('\n')
const enBody = ordered.map((key) => `  ${quote(key)}: ${quote(en.get(key) ?? key)},`).join('\n')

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
${zhBody}
}
`,
  'utf8',
)

writeFileSync(
  enPath,
  `/**
 * English message catalogue.
 *
 * The key is the Chinese source text, so this file is the place where the
 * English wording lives and the place where a translator works.  A key that
 * is missing here falls back to the Chinese catalogue and then to the key
 * itself -- a half-finished translation degrades into Chinese rather than
 * into a blank screen.
 *
 * Placeholders are \`{p0}\`, \`{p1}\`, ... and must be kept: they carry the
 * values the template interpolated into the sentence.
 */

export const en: Record<string, string> = {
${enBody}
}
`,
  'utf8',
)

console.log(`[catalog] 新增 ${added} 条，目录共 ${ordered.length} 条`)
