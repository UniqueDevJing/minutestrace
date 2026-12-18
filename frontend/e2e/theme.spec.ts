import { expect, test, type Page } from '@playwright/test'

/**
 * Theme behaviour.
 *
 * Three things have to hold at the same time (UPGRADE_PLAN_20261216.md
 * §10.3): the first frame already uses the right palette, switching is
 * instant, and the dark theme has no leftover light surfaces.
 */

async function readTheme(page: Page) {
  return page.evaluate(() => ({
    attribute: document.documentElement.getAttribute('data-theme'),
    colorScheme: document.documentElement.style.colorScheme,
    background: getComputedStyle(document.body).backgroundColor,
  }))
}

/**
 * A stable key per element, so the two themes can be compared node by node.
 */
function collectBackgrounds(page: Page) {
  return page.evaluate(() => {
    function pathOf(node: Element): string {
      const parts: string[] = []
      let current: Element | null = node
      while (current && current !== document.body) {
        let part = current.tagName.toLowerCase()
        if (current.id) {
          part += `#${current.id}`
        } else if (current.parentElement) {
          const index = Array.prototype.indexOf.call(current.parentElement.children, current) + 1
          part += `:nth-child(${index})`
        }
        parts.unshift(part)
        current = current.parentElement
      }
      return parts.join(' > ')
    }

    const result: Record<string, string> = {}
    document.querySelectorAll<HTMLElement>('body *').forEach((node) => {
      const background = getComputedStyle(node).backgroundColor
      if (!background || background === 'rgba(0, 0, 0, 0)' || background === 'transparent') return
      result[pathOf(node)] = background
    })
    return result
  })
}

function lightness(value: string): number {
  const match = value.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/)
  if (!match) return 0
  return (Number(match[1]) * 299 + Number(match[2]) * 587 + Number(match[3]) * 114) / 1000
}

test('the stored theme is already applied on the first painted frame', async ({ page }) => {
  /* Record the theme once per animation frame.  A flash would show up as a
     light frame followed by a dark one. */
  await page.addInitScript(() => {
    const w = window as unknown as { __themeFrames: (string | null)[] }
    w.__themeFrames = []
    let frames = 0
    const tick = () => {
      w.__themeFrames.push(document.documentElement?.getAttribute('data-theme') ?? null)
      if (++frames < 8) requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })
  await page.addInitScript(() => {
    window.localStorage.setItem('mt-theme', 'dark')
  })

  await page.goto('./login')
  await expect(page.getByRole('heading', { name: /把会议里的决定/ })).toBeVisible()

  const frames = await page.evaluate(() => (window as unknown as { __themeFrames: (string | null)[] }).__themeFrames)
  expect(frames.length).toBeGreaterThan(0)
  expect(new Set(frames)).toEqual(new Set(['dark']))
})

test('switching the theme repaints without a reload', async ({ page }) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)
  await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()

  const before = await readTheme(page)
  await page.getByRole('button', { name: '切换主题' }).click()
  await page.getByRole('menuitemradio', { name: '深色' }).click()

  const after = await readTheme(page)
  expect(after.attribute).toBe('dark')
  expect(after.colorScheme).toBe('dark')
  expect(after.background).not.toBe(before.background)

  /* The choice survives a reload. */
  await page.reload()
  await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()
  expect((await readTheme(page)).attribute).toBe('dark')
})

test('the dark theme leaves no light surface behind', async ({ page }) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)
  await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()

  const lightBackgrounds = await collectBackgrounds(page)
  expect(Object.keys(lightBackgrounds).length).toBeGreaterThan(10)

  await page.getByRole('button', { name: '切换主题' }).click()
  await page.getByRole('menuitemradio', { name: '深色' }).click()
  expect((await readTheme(page)).attribute).toBe('dark')
  /* The surfaces fade over --duration-fast, and a colour read in the middle
     of a transition is the colour it is fading away from. */
  await page.waitForTimeout(600)

  const darkBackgrounds = await collectBackgrounds(page)

  /* An element that paints a near-white surface in the light theme and
     keeps exactly that colour in the dark theme has a hard-coded surface:
     it is the "white card on a dark page" defect.  Accent colours are
     expected to stay put -- the rail keeps its coral in both themes -- and
     they are far from white, so they do not trip this check. */
  const leftovers = Object.entries(lightBackgrounds)
    .filter(([key, value]) => lightness(value) > 200 && darkBackgrounds[key] === value)
    .map(([key, value]) => `${key} → ${value}`)

  expect(leftovers).toEqual([])
})
