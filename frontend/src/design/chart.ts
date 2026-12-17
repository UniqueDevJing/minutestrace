/**
 * Chart helpers.
 *
 * The charts read their colours from the CSS token set at runtime, so a
 * theme switch repaints them with the right palette instead of the colours
 * that were hard-coded when the page first loaded.
 */

export function readToken(name: string): string {
  if (typeof window === 'undefined') return ''
  const value = window.getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return value
}

export function chartPalette(): string[] {
  return Array.from({ length: 8 }, (_, index) => readToken(`--color-chart-${index + 1}`))
}

export function chartText(): string {
  return readToken('--color-text-muted')
}

export function chartLine(): string {
  return readToken('--color-border')
}

export function chartSurface(): string {
  return readToken('--color-surface-raised')
}
