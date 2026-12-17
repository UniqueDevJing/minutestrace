/**
 * Shared scanning helpers for the i18n tooling.
 *
 * The codemod and the coverage gate have to agree on two things: which
 * characters count as interface copy, and how a piece of text is turned into
 * a message key.  If they drift, the gate reports a clean tree that the
 * codemod never actually prepared -- so both live here.
 *
 * The rule for a key is deliberately simple: **the key is the Chinese source
 * text**.  A key that cannot be read in the code is a key nobody can keep in
 * sync, and the Chinese catalogue is then an identity map by construction.
 */

export const CJK_RE = /[一-鿿]/

export function hasCjk(text) {
  return CJK_RE.test(text)
}

/**
 * The attributes whose value a reader can see.
 *
 * Everything else -- `class`, `style`, `to`, `type` -- carries structure, not
 * copy, so it is never a message key.
 */
export const DISPLAY_ATTRS = new Set([
  'aria-label', 'aria-description', 'alt', 'caption', 'description',
  'empty-hint', 'empty-title', 'hint', 'label', 'placeholder',
  'series-name', 'summary', 'text', 'title', 'tooltip', 'unit',
])

/**
 * A word that reads like prose: a lowercase word of three letters or more,
 * or a shouted one of four or more.  The second case catches the loading
 * placeholders ("LOADING WORKSPACE…"), which are copy just as much as a
 * sentence is.  "SRT", "VTT" and "MB" stay below the threshold on purpose:
 * they are unit names, not words.
 */
const PROSE_WORD = /(?<![A-Za-z])(?:[a-z]{3,}|[A-Z]{4,})(?![A-Za-z])/

/**
 * English prose, as opposed to a brand name, an acronym or a route.
 *
 * The coverage gate looks for Chinese left in the templates; this is the
 * other half of the same question.  A chunk counts as prose when it carries
 * at least two words and one of them is a lowercase word of three letters or
 * more.  "SRT, VTT" and "MinutesTrace" fail that test on purpose: they are
 * names, not sentences, and they do not need a translator.
 */
export function looksLikeProse(text) {
  const cleaned = normalizeWhitespace(text).replace(/\{[^}]*\}/g, ' ').trim()
  if (!cleaned || !/[A-Za-z]/.test(cleaned)) return false
  if (!PROSE_WORD.test(cleaned)) return false
  return cleaned.split(/\s+/).filter(Boolean).length >= 2
}

/**
 * A script literal that is not copy: a route, a css token, a key, a format.
 *
 * The template is where prose lives; a string in the module is nearly always
 * something the code operates on.  These shapes are the ones that can never
 * be a sentence.
 */
export function looksLikeCode(value) {
  if (/^[/.:]/.test(value)) return true
  if (/^[A-Za-z0-9_-]+$/.test(value)) return true
  if (/[{};=]/.test(value)) return true
  if (/^https?:/.test(value)) return true
  if (/^[a-z0-9-]*\/[a-z0-9\/-]*$/i.test(value)) return true
  // A css feature in parentheses: `(prefers-color-scheme: dark)`.
  if (/^\(.*\)$/.test(value)) return true
  return false
}

/** Quote a string as a JavaScript single-quoted literal. */
export function jsString(value) {
  return `'${value
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/\r?\n/g, '\\n')}'`
}

/**
 * Collapse whitespace the way Vue's template compiler does.
 *
 * The template compiler runs in `condense` mode by default: runs of
 * whitespace become a single space and whitespace-only text nodes between
 * elements disappear.  Keying on the condensed form keeps the catalogue key
 * identical to what the browser actually renders.
 */
export function normalizeWhitespace(text) {
  return text.replace(/\s+/g, ' ').trim()
}

/**
 * True when `index` sits at a `t(` / `$t(` call.
 *
 * The call has to start with a string literal, otherwise it is an ordinary
 * function that happens to be called `t` -- `format(...)`, `split(...)`.
 */
export function isTranslateCall(source, index) {
  let i = index
  if (source[i] === '$') i += 1
  if (source.startsWith('translate', i)) i += 'translate'.length
  else if (source[i] === 't') i += 1
  else return false
  const previous = index > 0 ? source[index - 1] : ''
  if (/[\w$.]/.test(previous)) return false
  let j = i
  while (j < source.length && /\s/.test(source[j])) j += 1
  if (source[j] !== '(') return false
  j += 1
  while (j < source.length && /\s/.test(source[j])) j += 1
  const quote = source[j]
  if (quote !== '"' && quote !== "'") return false
  return true
}

/** Copy a balanced call starting at `start` (which points at the opening paren). */
export function copyBalanced(source, start) {
  let depth = 0
  let i = start
  while (i < source.length) {
    const char = source[i]
    if (char === '"' || char === "'" || char === '`') {
      const quote = char
      i += 1
      while (i < source.length) {
        if (source[i] === '\\') {
          i += 2
          continue
        }
        if (source[i] === quote) break
        i += 1
      }
      i += 1
      continue
    }
    if (char === '(') depth += 1
    else if (char === ')') {
      depth -= 1
      if (depth === 0) return source.slice(start, i + 1)
    }
    i += 1
  }
  return source.slice(start)
}

/**
 * Decide whether a string literal is an object key rather than copy.
 *
 * `{ '草稿': 1 }` is a key and must survive untouched; `{ label: '草稿' }`
 * and `cond ? '甲' : '乙'` are copy and must be translated.  The two differ
 * in what surrounds them: a key is preceded by `{` or `,` *and* followed by
 * `:`, and never by `case`.
 */
export function isObjectKey(source, literalStart, literalEnd) {
  let before = literalStart - 1
  while (before >= 0 && /\s/.test(source[before])) before -= 1
  let after = literalEnd + 1
  while (after < source.length && /\s/.test(source[after])) after += 1

  if (source[after] !== ':') return false
  if (before < 0) return false
  if (source[before] !== '{' && source[before] !== ',') return false

  // `case '草稿':` -- the preceding word is a keyword, not a brace.
  let word = ''
  let i = before
  while (i >= 0 && /[A-Za-z_$]/.test(source[i])) {
    word = source[i] + word
    i -= 1
  }
  return word !== 'case'
}

/**
 * Rewrite every Chinese string literal inside a JavaScript expression.
 *
 * `call` is the name of the translation function to use -- `$t` inside a
 * template, `t` inside a module.  `collect` receives every key that the
 * rewrite introduces.
 */
export function transformExpression(source, call, collect = () => {}) {
  let out = ''
  let i = 0
  const n = source.length

  while (i < n) {
    const char = source[i]

    // Comments explain the code to a developer; they are not interface copy
    // and they must survive untouched.
    if (char === '/' && source[i + 1] === '/') {
      const end = source.indexOf('\n', i)
      const stop = end === -1 ? n : end
      out += source.slice(i, stop)
      i = stop
      continue
    }
    if (char === '/' && source[i + 1] === '*') {
      // The search starts past the opening `/**`, otherwise the `*/` formed
      // by the last two characters of the opener would end the comment
      // immediately and the body would be scanned as code.
      const end = source.indexOf('*/', i + 2)
      const stop = end === -1 ? n : end + 2
      out += source.slice(i, stop)
      i = stop
      continue
    }

    // An existing translation call is copied verbatim: the codemod has to be
    // safe to run twice.
    if (isTranslateCall(source, i)) {
      const paren = source.indexOf('(', i)
      const call = copyBalanced(source, paren)
      out += call
      i = paren + call.length
      continue
    }

    if (char === '"' || char === "'") {
      let j = i + 1
      while (j < n) {
        if (source[j] === '\\') {
          j += 2
          continue
        }
        if (source[j] === char) break
        j += 1
      }
      const value = source.slice(i + 1, j)
      if (hasCjk(value) && !isObjectKey(source, i, j)) {
        collect(value)
        out += `${call}(${jsString(value)})`
      } else {
        out += source.slice(i, j + 1)
      }
      i = j + 1
      continue
    }

    if (char === '`') {
      let j = i + 1
      let depth = 0
      while (j < n) {
        if (source[j] === '\\') {
          j += 2
          continue
        }
        if (source[j] === '`') break
        if (source[j] === '$' && source[j + 1] === '{') {
          depth += 1
          j += 2
          continue
        }
        if (source[j] === '}' && depth > 0) {
          depth -= 1
          j += 1
          continue
        }
        j += 1
      }
      out += transformTemplateLiteral(source.slice(i + 1, j), call, collect)
      i = j + 1
      continue
    }

    out += char
    i += 1
  }

  return out
}

/**
 * Turn a template literal into a translation call.
 *
 * `` `已归档 ${count} 条` `` becomes
 * `` t('已归档 {p0} 条', { p0: count }) `` so that the wording stays in one
 * place and the translator can reorder the pieces freely.
 */
export function transformTemplateLiteral(body, call, collect = () => {}) {
  if (!hasCjk(body)) return `\`${body}\``

  const pieces = []
  const params = []
  let index = 0
  const re = /\$\{([\s\S]*?)\}/g
  let match
  while ((match = re.exec(body))) {
    if (match.index > index) pieces.push(body.slice(index, match.index))
    const name = `p${params.length}`
    params.push({ name, expr: match[1].trim() })
    pieces.push(`{${name}}`)
    index = match.index + match[0].length
  }
  if (index < body.length) pieces.push(body.slice(index))

  const key = normalizeWhitespace(pieces.join(''))
  if (!key) return `\`${body}\``

  collect(key)
  const args = params.length
    ? `, { ${params.map((p) => `${p.name}: ${transformExpression(p.expr, call, collect)}`).join(', ')} }`
    : ''
  return `${call}(${jsString(key)}${args})`
}

/** Split a template text run into text pieces and interpolations. */
export function splitInterpolations(content) {
  const segments = []
  let index = 0
  const re = /\{\{([\s\S]*?)\}\}/g
  let match
  while ((match = re.exec(content))) {
    if (match.index > index) {
      segments.push({ type: 'text', value: content.slice(index, match.index) })
    }
    segments.push({ type: 'expr', value: match[1], raw: match[0] })
    index = match.index + match[0].length
  }
  if (index < content.length) {
    segments.push({ type: 'text', value: content.slice(index) })
  }
  return segments
}

/** Index of the `>` that closes a tag, ignoring the ones inside quotes. */
export function findTagEnd(source, start) {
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
export function findBlockEnd(source, tag, from) {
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
export function splitBlocks(source) {
  const blocks = []
  const openRe = /<(script|template|style)(\s[^>]*)?>/g
  let match
  while ((match = openRe.exec(source))) {
    const tag = match[1]
    const start = match.index
    const contentStart = findTagEnd(source, start)
    const contentEnd = findBlockEnd(source, tag, contentStart)
    const closeLength =
      source.slice(contentEnd).match(new RegExp(`</${tag}\\s*>`))?.[0].length ?? 0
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
  }
  return blocks
}

/**
 * Report every string literal that carries Chinese.
 *
 * Comments and existing translation calls are skipped: a comment explains
 * the code to a developer, and a translation call has already been handed
 * to the catalogue.
 *
 * `accept` decides which literals are worth reporting; the coverage gate
 * widens it to English prose so that both languages are checked.
 */
export function scanLiterals(source, onLiteral, accept = (value) => hasCjk(value)) {
  let i = 0
  const n = source.length

  while (i < n) {
    const char = source[i]

    if (char === '/' && source[i + 1] === '/') {
      const end = source.indexOf('\n', i)
      i = end === -1 ? n : end
      continue
    }
    if (char === '/' && source[i + 1] === '*') {
      const end = source.indexOf('*/', i + 2)
      i = end === -1 ? n : end + 2
      continue
    }
    if (isTranslateCall(source, i)) {
      const paren = source.indexOf('(', i)
      const call = copyBalanced(source, paren)
      i = paren + call.length
      continue
    }

    if (char === '"' || char === "'") {
      let j = i + 1
      while (j < n) {
        if (source[j] === '\\') {
          j += 2
          continue
        }
        if (source[j] === char) break
        j += 1
      }
      const value = source.slice(i + 1, j)
      if (accept(value)) onLiteral(value, { kind: 'string', index: i })
      i = j + 1
      continue
    }

    if (char === '`') {
      let j = i + 1
      let depth = 0
      while (j < n) {
        if (source[j] === '\\') {
          j += 2
          continue
        }
        if (source[j] === '`') break
        if (source[j] === '$' && source[j + 1] === '{') {
          depth += 1
          j += 2
          continue
        }
        if (source[j] === '}' && depth > 0) {
          depth -= 1
          j += 1
          continue
        }
        j += 1
      }
      const body = source.slice(i + 1, j)
      if (accept(body)) onLiteral(body, { kind: 'template', index: i })
      i = j + 1
      continue
    }

    i += 1
  }
}

/** Every key that a translation call refers to. */
export function scanUsedKeys(source, onKey) {
  const re = /(?<![$\w])(?:translate|\$t)\(\s*'((?:[^'\\]|\\.)*)'/g
  let match
  while ((match = re.exec(source))) {
    onKey(match[1].replace(/\\'/g, "'").replace(/\\\\/g, '\\'))
  }
}
