import type { Brief } from '../types'

/** Only http(s) links are rendered as links. Anything else (javascript:, data:) is ignored. */
export function safeUrl(url: string): string | undefined {
  return /^https?:\/\/\S+$/.test(url) ? url : undefined
}

export function timeAgo(iso: string, now = Date.now()): string {
  const ms = now - new Date(iso).getTime()
  if (!Number.isFinite(ms) || ms < 0) return ''
  const minutes = Math.floor(ms / 60000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} h ago`
  return `${Math.floor(hours / 24)} d ago`
}

/** A brief that has something to show. A failed re-run keeps the earlier content, so content is the right test. */
export function hasContent(brief: Brief): boolean {
  return Boolean(brief.summary || brief.product.length || brief.whyYouFit.length)
}
