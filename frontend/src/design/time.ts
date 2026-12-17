/**
 * Relative time formatting.
 *
 * The dashboard used to claim "数据已同步 · 刚刚" no matter when the data
 * was actually fetched.  These helpers format the real moment.
 */

import { currentLocale, translate } from './i18n'

export function relativeTime(moment: Date | null, now: number = Date.now()): string {
  if (!moment) return translate('尚未同步')
  const seconds = Math.floor((now - moment.getTime()) / 1000)
  if (seconds < 10) return translate('刚刚')
  if (seconds < 60) return translate('{p0} 秒前', { p0: seconds })
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return translate('{p0} 分钟前', { p0: minutes })
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return translate('{p0} 小时前', { p0: hours })
  const days = Math.floor(hours / 24)
  if (days < 30) return translate('{p0} 天前', { p0: days })
  return moment.toLocaleDateString(currentLocale())
}

export function clockTime(moment: Date | null): string {
  if (!moment) return ''
  return moment.toLocaleTimeString(currentLocale(), {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}
