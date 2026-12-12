'use client'

import { useEffect, useState } from 'react'
import { SITE } from '@/lib/site'

export type Locale = 'zh' | 'en'

const STORAGE_KEY = 'open_coo_lang'
const LANG_EVENT = 'open-coo-lang-change'

export function detectLocale(): Locale {
  if (typeof window === 'undefined') return 'zh'
  try {
    const param = new URLSearchParams(window.location.search).get('lang')?.toLowerCase()
    if (param === 'en' || param === 'zh') {
      window.localStorage.setItem(STORAGE_KEY, param)
      return param
    }
    const saved = window.localStorage.getItem(STORAGE_KEY)
    if (saved === 'en' || saved === 'zh') return saved
  } catch {
    // ignore storage/URL errors
  }
  if (SITE.DEFAULT_LANG === 'auto') {
    const nav = typeof navigator !== 'undefined' ? navigator.language.toLowerCase() : ''
    return nav.startsWith('en') ? 'en' : 'zh'
  }
  return SITE.DEFAULT_LANG === 'en' ? 'en' : 'zh'
}

export function setLocale(lang: Locale) {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(STORAGE_KEY, lang)
  } catch {
    // ignore storage errors
  }
  window.dispatchEvent(new CustomEvent(LANG_EVENT, { detail: lang }))
}

export function useLocale(): [Locale, (lang: Locale) => void] {
  const [locale, setLoc] = useState<Locale>('zh')

  useEffect(() => {
    setLoc(detectLocale())
    const onChange = (e: Event) => {
      const next = (e as CustomEvent<Locale>).detail
      if (next === 'en' || next === 'zh') setLoc(next)
    }
    window.addEventListener(LANG_EVENT, onChange)
    return () => window.removeEventListener(LANG_EVENT, onChange)
  }, [])

  return [locale, setLocale]
}
