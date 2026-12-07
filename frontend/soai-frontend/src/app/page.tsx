import { redirect } from 'next/navigation'

// 公开版没有官网首页:打开根地址直接进 ERP(没登录会被 ERP 的登录墙送去 /login)。
export default function Home() {
  redirect('/erp')
}
