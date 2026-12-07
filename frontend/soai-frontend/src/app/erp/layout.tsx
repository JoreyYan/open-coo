'use client'

import { useEffect } from 'react'
import { useRouter, usePathname } from 'next/navigation'
import { useAuth } from '@/contexts/AuthContext'
import ErpNav from '@/components/erp/ErpNav'
import { AssistantProvider } from '@/components/erp/assistant/AssistantContext'
import AssistantDock from '@/components/erp/assistant/AssistantDock'

export default function ERPLayout({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth()
  const router = useRouter()
  const pathname = usePathname()

  useEffect(() => {
    if (!loading && !user) {
      const returnUrl = encodeURIComponent(pathname || '/erp')
      router.replace(`/login?returnUrl=${returnUrl}`)
    }
  }, [loading, user, router, pathname])

  if (loading || !user) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-50">
        <div className="text-center">
          <div className="inline-block h-8 w-8 animate-spin rounded-full border-4 border-solid border-blue-600 border-r-transparent"></div>
          <p className="mt-4 text-slate-600">
            {loading ? '加载中...' : '正在跳转登录页...'}
          </p>
        </div>
      </div>
    )
  }

  // Provider 挂在这一层:/erp 内部切页不会卸载,所以聊天内容和流式连接不会被打断。
  // 放在早返回之后 —— 未登录的人不会挂载 Provider(也就不会拿 token 去打接口),
  // 自然实现了"侧边栏只在登录后存在"。
  return (
    <AssistantProvider>
      <ErpNav />
      {children}
      <AssistantDock />
    </AssistantProvider>
  )
}
