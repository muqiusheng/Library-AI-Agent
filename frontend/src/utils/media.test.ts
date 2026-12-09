import { describe, expect, it } from 'vitest'
import { resolveMediaUrl, splitTocLines } from './media'

describe('media utilities', () => {
  it('resolves relative cover urls against absolute or relative API base', () => {
    expect(resolveMediaUrl(null)).toBeNull()
    expect(resolveMediaUrl('   ')).toBeNull()
    expect(resolveMediaUrl('/api/v1/media/covers/abc.webp', '/api/v1')).toBe('/api/v1/media/covers/abc.webp')
    expect(resolveMediaUrl('/api/v1/media/covers/abc.webp', 'http://localhost:8000/api/v1')).toBe(
      'http://localhost:8000/api/v1/media/covers/abc.webp',
    )
    expect(resolveMediaUrl('https://cdn.example.com/a.jpg', 'http://localhost:8000/api/v1')).toBe(
      'https://cdn.example.com/a.jpg',
    )
    expect(resolveMediaUrl('data:image/webp;base64,AAAA')).toBe('data:image/webp;base64,AAAA')
  })

  it('splits toc text into trimmed non-empty lines', () => {
    expect(splitTocLines(null)).toEqual([])
    expect(splitTocLines('  \n\r\n  ')).toEqual([])
    expect(splitTocLines('第1章 简介\r\n\r\n  1.1 背景  \n第2章 实践')).toEqual([
      '第1章 简介',
      '1.1 背景',
      '第2章 实践',
    ])
  })
})
