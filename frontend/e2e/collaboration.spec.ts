import { expect, test } from '@playwright/test'

/**
 * The command palette and the cross-meeting action list.
 *
 * Both are new in Phase 4, and both are the kind of feature that is easy to
 * fake: a panel that opens but never searches, a table that lists but never
 * writes.  So the specs here drive the real endpoints -- the palette finds
 * the seeded meeting through the same search the meeting list uses, and the
 * action list reads across meetings.
 */

test('the command palette finds a meeting and opens it', async ({ page }) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)

  await page.keyboard.press('Control+k')
  const dialog = page.getByRole('dialog', { name: '命令面板' })
  await expect(dialog).toBeVisible()

  /* The destinations are there before anything is typed. */
  await expect(dialog.getByRole('option')).toHaveCount(5)

  /* The search reaches the server: the seeded meeting comes back. */
  await page.getByRole('textbox', { name: '搜索会议，或输入命令' }).fill('证据化')
  const option = dialog.getByRole('option').filter({ hasText: '证据化纪要发布评审' })
  await expect(option).toBeVisible({ timeout: 10_000 })

  await option.click()
  await expect(page).toHaveURL(/\/minutestrace\/meetings\/\d+/)
  await expect(dialog).toBeHidden()
})

test('the command palette can be dismissed and reached by keyboard', async ({ page }) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)

  await page.keyboard.press('Control+k')
  const dialog = page.getByRole('dialog', { name: '命令面板' })
  await expect(dialog).toBeVisible()

  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()

  /* The shortcut works again after the panel was closed. */
  await page.keyboard.press('Control+k')
  await expect(dialog).toBeVisible()

  /* Arrow keys move the selection, Enter runs it. */
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/minutestrace\/meetings/)
})

test('the action items of every meeting are on one page', async ({ page }, testInfo) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)

  if (testInfo.project.name.includes('mobile')) {
    await page.getByRole('button', { name: '打开菜单' }).click()
  }
  await page.getByRole('link', { name: '我的行动项' }).click()
  await expect(page).toHaveURL(/\/minutestrace\/actions/)
  await expect(page.getByRole('heading', { name: '我的行动项' })).toBeVisible()

  /* The list reads across meetings, so the meeting column has to be there:
     an action item that knows nothing about its meeting is a row copied
     from a single meeting's page. */
  await expect(page.locator('.action-cell').first()).toBeVisible()
})
