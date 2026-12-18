import { expect, test } from '@playwright/test'

/**
 * The interface language.
 *
 * The interface follows the browser language until the user says otherwise,
 * and the choice is remembered.  Two things have to hold at the same time:
 * the wording really changes -- not only the button -- and the choice
 * survives a reload, because a language that resets on every refresh is a
 * language nobody can work in.
 *
 * The suite pins the browser locale to zh-CN (see playwright.config.ts), so
 * the Chinese here is the default, not an accident of the machine.
 */

test('the interface changes language and keeps the choice', async ({ page }) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)
  await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()

  /* The switch names the language that is in effect, so the user always
     knows what a click will do. */
  const switcher = page.getByRole('button', { name: '切换语言' })
  await expect(switcher).toBeVisible()
  await expect(switcher).toContainText('简体中文')

  await switcher.click()

  /* Not only the button: the whole interface is English now. */
  await expect(page.getByRole('heading', { name: /Conclusions to verify/ })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Meeting management' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Switch language' })).toContainText('English')

  /* The choice survives a reload. */
  await page.reload()
  await expect(page.getByRole('heading', { name: /Conclusions to verify/ })).toBeVisible()

  /* And it can be taken back. */
  await page.getByRole('button', { name: 'Switch language' }).click()
  await expect(page.getByRole('heading', { name: /待核验的结论/ })).toBeVisible()
})

test('no Chinese is left in the English interface', async ({ page }) => {
  await page.goto('./login')
  await page.getByRole('button', { name: /登录|进入工作区/ }).click()
  await expect(page).toHaveURL(/minutestrace\/$/)
  await page.getByRole('button', { name: '切换语言' }).click()
  await expect(page.getByRole('heading', { name: /Conclusions to verify/ })).toBeVisible()

  /* The interface chrome is English.  Business data is not: a meeting title
     and a person's name are content, and they keep whatever language they
     were written in -- so the check looks at the parts the interface owns
     (the navigation, the top bar, the heading block of the page) and leaves
     the content lists alone. */
  const chinese = await page.evaluate(() => {
    const selectors = ['.rail-nav', '.topbar', '.dashboard-heading']
    const hits: string[] = []
    for (const selector of selectors) {
      document.querySelectorAll(selector).forEach((node) => {
        node.querySelectorAll('*').forEach((child) => {
          /* A node with children repeats its parent's text; only the leaves
             carry a string of their own. */
          if (child.children.length) return
          const text = (child.textContent || '').trim()
          if (!text || text.length > 120) return
          if (!/[一-鿿]/.test(text)) return
          hits.push(text)
        })
      })
    }
    return hits
  })

  expect(chinese).toEqual([])
})
