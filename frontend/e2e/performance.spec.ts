import { expect, test } from '@playwright/test'

/**
 * Virtual list budget.
 *
 * UPGRADE_PLAN_20261216.md §10.6 asks for a transcript of 900 segments to
 * stay below 100 rendered DOM nodes.  The transcript is served from a
 * fixture instead of the seeded database so the size of the list is exact
 * and the check does not depend on how much demo data the seed happens to
 * contain.
 */

const SEGMENT_COUNT = 900
const DOM_BUDGET = 100

const SPEAKERS = ['陈舟', '林澈', '赵宁']

function buildSegments() {
  return Array.from({ length: SEGMENT_COUNT }, (_, index) => ({
    id: 10_000 + index,
    speaker_label: `speaker-${index % 3}`,
    speaker_name: SPEAKERS[index % 3],
    text: `第 ${index + 1} 段转写内容，用于验证虚拟列表不会把全部片段渲染进 DOM。`,
    start_ms: index * 20_000,
    end_ms: index * 20_000 + 18_000,
  }))
}

test('a 900-segment transcript keeps the DOM small', async ({ page }) => {
  await page.addInitScript(() => {
    /* The credential lives in an httpOnly cookie now, so the profile is
       all the storage has to hold. */
    window.localStorage.setItem('mt_user', JSON.stringify({ display_name: 'E2E' }))
  })

  const segments = buildSegments()
  await page.route('**/minutestrace/api/meetings/900**', async (route) => {
    const url = route.request().url()
    if (url.includes('/transcript')) {
      await route.fulfill({
        json: { version: 3, versions: [{ version: 3, status: 'current' }], items: segments },
      })
    } else if (url.includes('/speaker-suggestions')) {
      await route.fulfill({ json: { items: [] } })
    } else {
      await route.fulfill({ json: { id: 900, title: '长转写压测会议', status: 'completed' } })
    }
  })

  await page.goto('./meetings/900/transcript')
  await expect(page.getByText(`Transcript v3 / ${SEGMENT_COUNT} segments`)).toBeVisible()
  await expect(page.locator('.segment').first()).toBeVisible()

  const initial = await page.locator('.segment').count()
  expect(initial).toBeLessThan(DOM_BUDGET)

  /* Scrolling to the far end must not grow the window either. */
  await page.locator('.virtual-scroll').evaluate((element) => {
    element.scrollTop = element.scrollHeight
  })
  await page.waitForTimeout(400)
  const afterScroll = await page.locator('.segment').count()
  expect(afterScroll).toBeLessThan(DOM_BUDGET)

  /* The last segment really is reachable, so the list is not just short. */
  await expect(page.locator('.segment').last()).toBeVisible()
})

test('the workspace stays inside the vitals budget', async ({ page }) => {
  /* Lighthouse measures the public login screen, because the workspace
     needs a token that lives in local storage.  This spec measures the
     authenticated workspace instead: LCP and CLS come from the browser's
     own reporting, and the interaction latency is the INP proxy.
     Budget: UPGRADE_PLAN_20261216.md §10.8. */
  await page.addInitScript(() => {
    const w = window as unknown as { __vitals: { lcp: number; cls: number; interaction: number } }
    w.__vitals = { lcp: 0, cls: 0, interaction: 0 }
    new PerformanceObserver((list) => {
      const entries = list.getEntries()
      const last = entries[entries.length - 1]
      if (last) w.__vitals.lcp = last.startTime
    }).observe({ type: 'largest-contentful-paint', buffered: true })
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const shift = entry as unknown as { value: number; hadRecentInput: boolean }
        if (!shift.hadRecentInput) w.__vitals.cls += shift.value
      }
    }).observe({ type: 'layout-shift', buffered: true })
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const event = entry as unknown as { interactionId: number; duration: number }
        if (!event.interactionId) continue
        w.__vitals.interaction = Math.max(w.__vitals.interaction, event.duration)
      }
    }).observe({ type: 'event', buffered: true, durationThreshold: 0 })
  })

  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)

  /* A real navigation, so the measurement belongs to the workspace and not
     to the login screen that came before it. */
  await page.goto('./')
  await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()
  await page.waitForTimeout(800)

  const before = await page.evaluate(() => (window as unknown as { __vitals: { lcp: number; cls: number } }).__vitals)
  expect(before.lcp).toBeGreaterThan(0)
  expect(before.lcp).toBeLessThanOrEqual(2000)
  expect(before.cls).toBeLessThanOrEqual(0.05)

  /* An interaction the user actually waits for: switching the theme
     repaints every surface on the page. */
  await page.getByRole('button', { name: '切换主题' }).click()
  await page.getByRole('menuitemradio', { name: '深色' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.waitForTimeout(400)

  const after = await page.evaluate(() => (window as unknown as { __vitals: { interaction: number } }).__vitals)
  expect(after.interaction).toBeGreaterThan(0)
  expect(after.interaction).toBeLessThanOrEqual(200)

  console.log(
    `[vitals] LCP ${before.lcp.toFixed(0)}ms · CLS ${before.cls.toFixed(3)} · 交互延迟 ${after.interaction.toFixed(0)}ms`,
  )
})
