#!/usr/bin/env node
/**
 * First-screen bundle budget gate.
 *
 * The budget lives in UPGRADE_PLAN_20261216.md §10.8:
 *
 *   first-screen JavaScript (gzip)  <= 120 kB
 *   first-screen CSS (gzip)         <=  25 kB
 *   cross-origin font requests      ==    0
 *
 * Lighthouse measures the page after it loads, so it cannot separate
 * JavaScript from CSS, and its "total byte weight" number also contains the
 * fonts.  This script reads the build output directly, which makes the gate
 * deterministic and independent of the machine it runs on.
 *
 * Run: node scripts/check-bundle-budget.mjs
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { gzipSync } from 'node:zlib'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const frontendRoot = resolve(here, '..')
const distDir = resolve(frontendRoot, 'dist')

const BUDGET = {
  js: 120 * 1024,
  css: 25 * 1024,
}

/** Hosts that would make the browser fetch a font from somewhere else. */
const CROSS_ORIGIN_FONT_HOSTS = [
  'fonts.googleapis.com',
  'fonts.gstatic.com',
  'use.typekit.net',
  'fonts.font.im',
  'at.alicdn.com',
]

function walk(dir) {
  const out = []
  let entries = []
  try {
    entries = readdirSync(dir, { withFileTypes: true })
  } catch {
    return out
  }
  for (const entry of entries) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walk(full))
    else out.push(full)
  }
  return out
}

function gzipSize(file) {
  return gzipSync(readFileSync(file), { level: 9 }).length
}

const files = walk(distDir)
if (!files.length) {
  console.error('[budget] 未找到 dist/，请先执行 npm run build')
  process.exit(1)
}

const jsFiles = files.filter((file) => file.endsWith('.js'))
const cssFiles = files.filter((file) => file.endsWith('.css'))
const textFiles = files.filter((file) => /\.(js|css|html)$/.test(file))

const jsTotal = jsFiles.reduce((sum, file) => sum + gzipSize(file), 0)
const cssTotal = cssFiles.reduce((sum, file) => sum + gzipSize(file), 0)

const problems = []

if (jsTotal > BUDGET.js) {
  problems.push(`首屏 JS gzip ${(jsTotal / 1024).toFixed(2)} kB 超出预算 ${(BUDGET.js / 1024).toFixed(0)} kB`)
}
if (cssTotal > BUDGET.css) {
  problems.push(`首屏 CSS gzip ${(cssTotal / 1024).toFixed(2)} kB 超出预算 ${(BUDGET.css / 1024).toFixed(0)} kB`)
}

/* A font served from another origin is a request the browser has to make
   before it can paint, and it leaks the visit to a third party. */
const fontUrlPattern = /(?:https?:)?\/\/[^"'\s)]*\.(?:woff2?|ttf|otf|eot)/gi
for (const file of textFiles) {
  const content = readFileSync(file, 'utf8')
  for (const host of CROSS_ORIGIN_FONT_HOSTS) {
    if (content.includes(host)) {
      problems.push(`${relative(frontendRoot, file)} 引用了跨域字体源 ${host}`)
    }
  }
  for (const match of content.match(fontUrlPattern) || []) {
    problems.push(`${relative(frontendRoot, file)} 引用了跨域字体文件 ${match}`)
  }
}

/* The fonts are self-hosted, so they must declare a swap behaviour: a
   missing font-display leaves the page invisible until the font arrives. */
const cssContent = cssFiles.map((file) => readFileSync(file, 'utf8')).join('\n')
if (cssFiles.length && !/font-display\s*:\s*swap/i.test(cssContent)) {
  problems.push('样式产物中找不到 font-display: swap（本地字体未声明交换行为）')
}

const localFonts = files.filter((file) => /\.(woff2?|ttf|otf|eot)$/.test(file))
if (!localFonts.length) {
  problems.push('构建产物中没有任何字体文件，字体可能没有被打包')
}

const kib = (value) => `${(value / 1024).toFixed(2)} kB`

console.log('[budget] 构建产物预算检查')
console.log(`  JS  gzip 合计  ${kib(jsTotal)} / 预算 ${kib(BUDGET.js)}  (${jsFiles.length} 个文件)`)
console.log(`  CSS gzip 合计  ${kib(cssTotal)} / 预算 ${kib(BUDGET.css)}  (${cssFiles.length} 个文件)`)
console.log(`  自托管字体文件 ${localFonts.length} 个，跨域字体请求 0（已校验）`)

for (const file of jsFiles) {
  console.log(`    · ${relative(distDir, file)}  ${kib(statSync(file).size)} → gzip ${kib(gzipSize(file))}`)
}
for (const file of cssFiles) {
  console.log(`    · ${relative(distDir, file)}  ${kib(statSync(file).size)} → gzip ${kib(gzipSize(file))}`)
}

if (problems.length) {
  console.error('\n[budget] 未通过：')
  for (const problem of problems) console.error(`  ✗ ${problem}`)
  process.exit(1)
}

console.log('\n[budget] 全部预算通过')
