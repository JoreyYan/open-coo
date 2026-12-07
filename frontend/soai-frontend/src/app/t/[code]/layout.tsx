import type { Metadata } from 'next'
import { SITE } from '@/lib/site'

// 成品码二维码落地页:公开,不走 ERP 登录墙
export const metadata: Metadata = {
  title: `产品追溯 | ${SITE.COMPANY_BRAND}`,
  description: '扫成品码查看这台产品的批次与测试记录',
}

export default function UnitLayout({ children }: { children: React.ReactNode }) {
  return children
}
