import { API_BASE_URL } from '@/api/client'

export function resolveMediaUrl(
  url: string | null | undefined,
  apiBaseUrl: string = API_BASE_URL,
): string | null {
  const trimmed = url?.trim()
  if (!trimmed) return null
  if (/^(?:https?:\/\/|data:|blob:)/i.test(trimmed)) return trimmed
  if (trimmed.startsWith('/') && /^https?:\/\//i.test(apiBaseUrl)) {
    try {
      return `${new URL(apiBaseUrl).origin}${trimmed}`
    } catch {
      return trimmed
    }
  }
  return trimmed
}

export function splitTocLines(toc: string | null | undefined): string[] {
  if (!toc) return []
  return toc
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
}
