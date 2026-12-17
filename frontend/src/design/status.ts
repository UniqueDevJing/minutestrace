/**
 * Status vocabulary -- the single source of truth for status wording.
 *
 * The dashboard, the module centre, the review run and the meeting list each
 * used to carry their own map, and they drifted apart: the module centre
 * had no entry for `scheduled`, so the production interface showed the raw
 * English key.  Every screen now reads from this file.
 *
 * An unknown key resolves to 未知状态 -- never to the raw key.
 */

import { translate } from './i18n'
export type Tone = 'neutral' | 'primary' | 'success' | 'warning' | 'danger' | 'info'

export interface StatusDescriptor {
  /**
   * The message key for the label, not the label itself.
   *
   * The registries below are evaluated while the module loads, so a label
   * that was translated there would freeze in one language for the whole
   * session.  `resolveStatus` turns the key into text at the moment it is
   * read, which keeps the badge in step with the language switch.
   */
  label: string
  tone: Tone
}

export const UNKNOWN_STATUS: StatusDescriptor = { label: '未知状态', tone: 'neutral' }

/** Meeting lifecycle (backend: mt_meeting.status). */
export const MEETING_STATUS: Record<string, StatusDescriptor> = {
  draft: { label: '草稿', tone: 'neutral' },
  scheduled: { label: '待开始', tone: 'info' },
  live: { label: '进行中', tone: 'primary' },
  ended: { label: '已完成', tone: 'success' },
  archived: { label: '已归档', tone: 'neutral' },
}

/** Minutes version lifecycle (backend: mt_minutes_version.status). */
export const MINUTES_STATUS: Record<string, StatusDescriptor> = {
  draft: { label: '待生成', tone: 'neutral' },
  generating: { label: '生成中', tone: 'info' },
  waiting_human: { label: '待人工确认', tone: 'warning' },
  approved: { label: '已确认', tone: 'success' },
  failed: { label: '生成失败', tone: 'danger' },
}

/** Agent review run lifecycle (backend: mt_review_run.status). */
export const REVIEW_STATUS: Record<string, StatusDescriptor> = {
  queued: { label: '排队中', tone: 'neutral' },
  running: { label: '复核中', tone: 'info' },
  waiting_human: { label: '待人工确认', tone: 'warning' },
  approved: { label: '已批准', tone: 'success' },
  rejected: { label: '已驳回', tone: 'danger' },
  cancelled: { label: '已取消', tone: 'neutral' },
  failed: { label: '运行失败', tone: 'danger' },
  draft: { label: '待生成', tone: 'neutral' },
}

/** Background job lifecycle (backend: mt_job.status). */
export const JOB_STATUS: Record<string, StatusDescriptor> = {
  queued: { label: '排队中', tone: 'neutral' },
  running: { label: '处理中', tone: 'info' },
  succeeded: { label: '已完成', tone: 'success' },
  failed: { label: '失败', tone: 'danger' },
  cancelled: { label: '已取消', tone: 'neutral' },
}

/** Action item lifecycle (backend: mt_action_item.status). */
export const ACTION_STATUS: Record<string, StatusDescriptor> = {
  open: { label: '待处理', tone: 'warning' },
  in_progress: { label: '进行中', tone: 'info' },
  done: { label: '已完成', tone: 'success' },
}

/** Model provider outcome recorded on a minutes version. */
export const PROVIDER_STATUS: Record<string, StatusDescriptor> = {
  success: { label: '正常', tone: 'success' },
  unavailable: { label: '未配置或不可用', tone: 'warning' },
  failed: { label: '调用失败', tone: 'danger' },
}

/**
 * Every known key in one table, so a generic lookup still resolves the
 * common values.  Domain-specific lookups above stay the primary API.
 */
export const ALL_STATUS: Record<string, StatusDescriptor> = {
  ...MEETING_STATUS,
  ...MINUTES_STATUS,
  ...REVIEW_STATUS,
  ...JOB_STATUS,
  ...ACTION_STATUS,
  ...PROVIDER_STATUS,
}

export function resolveStatus(
  value: string | null | undefined,
  table: Record<string, StatusDescriptor> = ALL_STATUS,
): StatusDescriptor {
  const found = value ? (table[value] ?? ALL_STATUS[value] ?? UNKNOWN_STATUS) : UNKNOWN_STATUS
  return { label: translate(found.label), tone: found.tone }
}

export function statusLabel(
  value: string | null | undefined,
  table: Record<string, StatusDescriptor> = ALL_STATUS,
): string {
  return resolveStatus(value, table).label
}

export function statusTone(
  value: string | null | undefined,
  table: Record<string, StatusDescriptor> = ALL_STATUS,
): Tone {
  return resolveStatus(value, table).tone
}

/** AI model / prompt purposes (backend: mt_ai_model_config.purpose). */
export const PURPOSE_LABEL: Record<string, string> = {
  transcription: '音频转写',
  fact_extraction: '事实提取',
  minutes_generation: '纪要生成',
  minutes_review: '纪要审查',
  minutes_revision: '纪要修订',
  speaker_matching: '说话人匹配',
}

export function purposeLabel(value: string | null | undefined): string {
  if (!value) return translate('未知用途')
  return translate(PURPOSE_LABEL[value] ?? '未知用途')
}

/** Meeting material kinds shown in the module centre. */
export const ASSET_KIND_LABEL: Record<string, string> = {
  audio: '音频',
  video: '视频',
  document: '文档',
  transcript: '转写文本',
  minutes: '纪要',
}

export function assetKindLabel(value: string | null | undefined): string {
  if (!value) return translate('未知类型')
  return translate(ASSET_KIND_LABEL[value] ?? '未知类型')
}
