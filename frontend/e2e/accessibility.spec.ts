import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'

/**
 * Accessibility gate.
 *
 * UPGRADE_PLAN_20261216.md §10.5 asks for a global focus ring and no
 * accessibility violations.  A focus ring can only be checked by hand, but
 * everything else -- contrast, names, roles, landmarks -- is machine
 * checkable, and axe is the tool for it.
 */

const WCAG_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']

async function violations(page: Page) {
  const results = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze()
  return results.violations.map((violation) => ({
    id: violation.id,
    impact: violation.impact,
    help: violation.help,
    nodes: violation.nodes.map((node) => node.target.join(' ')),
  }))
}

test.describe('accessibility', () => {
  test('login page has no violations', async ({ page }) => {
    await page.goto('./login')
    await expect(page.getByRole('heading', { name: /把会议里的决定/ })).toBeVisible()
    expect(await violations(page)).toEqual([])
  })

  test('dashboard has no violations', async ({ page }) => {
    await page.goto('./login')
    await page.getByRole('button', { name: /登录|进入工作区/ }).click()
    await expect(page).toHaveURL(/minutestrace\/$/)
    await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()
    expect(await violations(page)).toEqual([])
  })

  test('meeting list has no violations', async ({ page }) => {
    await page.goto('./login')
    await page.getByRole('button', { name: /登录|进入工作区/ }).click()
    await expect(page).toHaveURL(/minutestrace\/$/)
    if ((test.info().project.name || '').includes('mobile')) {
      await page.getByRole('button', { name: '打开菜单' }).click()
    }
    await page.getByRole('link', { name: '会议管理' }).click()
    await expect(page.getByRole('heading', { name: /会议不是文件夹/ })).toBeVisible()
    expect(await violations(page)).toEqual([])
  })
})
