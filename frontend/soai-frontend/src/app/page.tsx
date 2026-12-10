import type { Metadata } from 'next'
import { redirect } from 'next/navigation'
import { DEMO_MODE } from '@/lib/site'
import ProductIntro from './_intro/ProductIntro'

// 演示站(DEMO_MODE=1):根地址是产品介绍,默认英文,?lang=zh 看中文;从这里进飞书场景和 ERP。
// 自己部署的公司(DEMO_MODE 留空):根地址直接进 ERP(没登录会被 ERP 的登录墙送去 /login)。
export const metadata: Metadata = DEMO_MODE
  ? {
      title: 'open-coo · Let AI run the company. Everyone reports to the AI COO.',
      description: 'Feishu (Lark) + AI COO + ERP + email. The AI holds over 90% of the company’s context and runs the day. Open source, AGPL-3.0.',
    }
  : {}

export default async function Home({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>
}) {
  if (!DEMO_MODE) redirect('/erp')
  const { lang } = await searchParams
  return <ProductIntro lang={lang === 'zh' ? 'zh' : 'en'} />
}
