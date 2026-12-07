'use client'

import DashboardView from '@/components/erp/DashboardView'

/** ERP 首页 = 顶部导航(在 layout 里全局挂载) + 每日看板居中 */
export default function ERPHome() {
  return <DashboardView showBack={false} />
}
