#!/usr/bin/env node
/**
 * i18n coverage gate.
 *
 * "界面全量文案外置" is only true if a translator can reach every word the
 * user reads.  The check therefore has three halves:
 *
 *   1. Reachability -- no Chinese may sit in a template text node or in a
 *      string literal that is not routed through the catalogue, and the
 *      same holds for English: the English micro-labels are registered in
 *      the catalogue, so a translator can reach them too.
 *   2. Completeness -- the English catalogue has to cover every Chinese key,
 *      and every Chinese key has to be used somewhere, so the catalogue can
 *      never drift away from the code.
 *   3. Honesty -- an English entry that still reads Chinese is a
 *      translation that was never written, and the interface would fall
 *      back to Chinese in English mode.
 *
 * A Chinese string that is a *key* (a status label in a registry, say) is
 * allowed to stay where it is, as long as the catalogue knows it.
 *
 * Run: node scripts/check-i18n.mjs
 */
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  DISPLAY_ATTRS,
  findTagEnd,
  hasCjk,
  looksLikeCode,
  looksLikeProse,
  scanLiterals,
  scanUsedKeys,
  splitBlocks,
} from './lib/i18n-scan.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const frontendRoot = resolve(here, '..')
const sourceRoot = resolve(frontendRoot, 'src')

function walk(dir) {
  const out = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walk(full))
    else if (/\.(vue|ts)$/.test(entry.name)) out.push(full)
  }
  return out
}

/** Read the key/value pairs of a catalogue module. */
function readCatalogue(file) {
  const source = readFileSync(file, 'utf8')
  const entries = new Map()
  for (const match of source.matchAll(/^ {2}'((?:[^'\\]|\\.)*)': '((?:[^'\\]|\\.)*)',/gm)) {
    entries.set(
      match[1].replace(/\\'/g, "'").replace(/\\\\/g, '\\'),
      match[2].replace(/\\'/g, "'").replace(/\\\\/g, '\\'),
    )
  }
  return entries
}

const zhCatalogue = readCatalogue(join(sourceRoot, 'locales', 'zh-CN.ts'))
const enCatalogue = readCatalogue(join(sourceRoot, 'locales', 'en.ts'))
const zhKeys = new Set(zhCatalogue.keys())
const enKeys = new Set(enCatalogue.keys())

const problems = []
const usedKeys = new Set()

/**
 * A literal worth reporting: Chinese anywhere, or English that reads like a
 * sentence rather than like code.
 */
const acceptLiteral = (value) =>
  hasCjk(value) || (looksLikeProse(value) && !looksLikeCode(value))

function report(file, line, message) {
  problems.push({ file, line, message })
}

function lineOf(source, index) {
  return source.slice(0, index).split('\n').length
}

/**
 * The text a reader can see in a template: the text nodes and the static
 * attribute values.  Interpolations and bound attributes are expressions
 * and are checked as code instead.
 */
function checkTemplate(template, file) {
  // Interpolations carry expressions, not literal copy.
  const withoutInterpolation = template.replace(/\{\{[\s\S]*?\}\}/g, ' ')
  // Comments explain the code to a developer.
  const withoutComments = withoutInterpolation.replace(/<!--[\s\S]*?-->/g, ' ')

  // The tags are read with quote awareness: `:row-key="(row) => row.id"`
  // carries a `>` inside an attribute value.
  let index = 0
  while (index < withoutComments.length) {
    const lt = withoutComments.indexOf('<', index)
    if (lt === -1) {
      checkTextNode(withoutComments.slice(index), file)
      break
    }
    checkTextNode(withoutComments.slice(index, lt), file)
    const tagEnd = findTagEnd(withoutComments, lt)
    const tag = withoutComments.slice(lt, tagEnd)

    const attributePattern = /([:@]?[A-Za-z][\w:.-]*)\s*=\s*"([^"]*)"/g
    let match
    while ((match = attributePattern.exec(tag))) {
      const name = match[1]
      const value = match[2]
      // A bound attribute holds an expression; the code pass covers the
      // code, and a quoted literal inside it is still copy.
      if (name.startsWith(':') || name.startsWith('@') || name.startsWith('v-')) {
        scanLiterals(value, (literal) => {
          if (zhKeys.has(literal)) {
            usedKeys.add(literal)
            return
          }
          const label = hasCjk(literal) ? '绑定属性没有外置' : '绑定属性的英文文案没有外置'
          report(file, lineOf(template, lt), `${label}：${literal.slice(0, 80)}`)
        }, acceptLiteral)
        continue
      }
      // A static attribute cannot be translated at all: whatever it holds is
      // the same in both languages.  So any prose there has to move into a
      // binding, no matter whether the catalogue already knows the words.
      if (hasCjk(value)) {
        report(file, lineOf(template, lt), `属性 ${name} 的静态文案没有外置：${value}`)
        continue
      }
      // Only an attribute a reader can see can be copy.  `class="card-header"`
      // is structure, and structure is not a message key.
      if (!DISPLAY_ATTRS.has(name)) continue
      if (looksLikeProse(value)) {
        report(file, lineOf(template, lt), `属性 ${name} 的英文文案没有外置：${value}`)
      }
    }
    index = tagEnd
  }
}

/**
 * One text node of the template.
 *
 * Both languages are checked here: a Chinese node is copy nobody can
 * translate, and an English node that is not a catalogue key is copy nobody
 * can reach.  The English micro-labels -- "Job queue" above a Chinese title
 * -- are the Phase 3 design accent; they are registered in the catalogue, so
 * they pass.
 */
function checkTextNode(chunk, file) {
  const text = chunk.trim()
  if (!text) return
  if (hasCjk(text)) {
    report(file, 0, `模板文本没有外置：${text.replace(/\s+/g, ' ').slice(0, 80)}`)
    return
  }
  if (looksLikeProse(text) && !zhKeys.has(text)) {
    report(file, 0, `模板英文文案没有外置：${text.replace(/\s+/g, ' ').slice(0, 80)}`)
  }
}

for (const file of walk(sourceRoot)) {
  const relativePath = relative(frontendRoot, file).replace(/\\/g, '/')
  // The catalogues themselves are the dictionary, not the text.
  if (relativePath.includes('/locales/')) continue
  const raw = readFileSync(file, 'utf8')

  scanUsedKeys(raw, (key) => usedKeys.add(key))

  if (file.endsWith('.vue')) {
    for (const block of splitBlocks(raw)) {
      if (block.tag === 'template') {
        checkTemplate(block.content, relativePath)
      } else if (block.tag === 'script') {
        scanLiterals(block.content, (value, meta) => {
          // A literal that is a catalogue key is a registry entry -- the
          // status maps, for instance.  It stays where it is and the
          // accessor resolves it; anything else is copy nobody can reach.
          if (zhKeys.has(value)) {
            usedKeys.add(value)
            return
          }
          const label = hasCjk(value) ? '字符串没有外置' : '英文文案没有外置'
          report(relativePath, lineOf(raw, block.contentStart + meta.index), `${label}：${value.slice(0, 80)}`)
        }, acceptLiteral)
      }
    }
    continue
  }

  scanLiterals(raw, (value, meta) => {
    if (zhKeys.has(value)) {
      usedKeys.add(value)
      return
    }
    const label = hasCjk(value) ? '字符串没有外置' : '英文文案没有外置'
    report(relativePath, lineOf(raw, meta.index), `${label}：${value.slice(0, 80)}`)
  }, acceptLiteral)
}

// A key that is used has to exist, in both catalogues.
for (const key of usedKeys) {
  if (!zhKeys.has(key)) {
    problems.push({ file: 'src/locales/zh-CN.ts', line: 0, message: `模板使用了没有登记的键：${key}` })
  }
}
for (const key of zhKeys) {
  if (!enKeys.has(key)) {
    problems.push({ file: 'src/locales/en.ts', line: 0, message: `英文目录缺少：${key}` })
  }
}
for (const key of enKeys) {
  if (!zhKeys.has(key)) {
    problems.push({ file: 'src/locales/en.ts', line: 0, message: `英文目录多出：${key}` })
  }
}
// A key nobody uses is a key that drifted away from the code.
for (const key of zhKeys) {
  if (!usedKeys.has(key)) {
    problems.push({ file: 'src/locales/zh-CN.ts', line: 0, message: `目录里的键没有任何地方使用：${key}` })
  }
}
// An English entry that still reads Chinese is a translation that was never
// written.  The interface would fall back to Chinese in English mode, which
// is exactly what the catalogue exists to prevent.
for (const [key, value] of enCatalogue) {
  if (hasCjk(value)) {
    problems.push({ file: 'src/locales/en.ts', line: 0, message: `英文目录仍是中文，翻译没有写：${key}` })
  }
}

if (!problems.length) {
  console.log(
    `[i18n] 界面文案已全部外置：${zhKeys.size} 条键，模板与模块中没有残留中文或未登记的英文，英文目录已全部译出`,
  )
  process.exit(0)
}

console.log(`[i18n] 发现 ${problems.length} 处问题：`)
for (const problem of problems.slice(0, 200)) {
  const where = problem.line ? `:${problem.line}` : ''
  console.log(`  ${problem.file}${where}  ${problem.message}`)
}
if (problems.length > 200) console.log(`  ... 还有 ${problems.length - 200} 处`)
console.log('\n[i18n] 把这些文案搬进 src/locales/*.ts，并在模板里改用 $t("key")')
process.exit(1)
