/**
 * API Configuration
 *
 * This file provides a centralized API URL configuration that works across
 * different environments (local development, production on Vercel, etc.)
 */

/**
 * 生产环境用相对路径（被 next.config.js 的 rewrites 代理到 Railway 后端）。
 * 这样浏览器只与 Vercel 通讯，避开 *.up.railway.app 在国内的可达性问题。
 *
 * - 显式设了 NEXT_PUBLIC_API_URL → 用它（兼容老配置 / 特殊环境）
 * - prod 未设 → 空字符串 → getApiUrl 走相对路径 /api/...
 * - dev 未设 → 默认指向本地 6001 后端
 */
const _envUrl = process.env.NEXT_PUBLIC_API_URL;
export const API_BASE_URL =
  _envUrl !== undefined && _envUrl !== ''
    ? _envUrl
    : (process.env.NODE_ENV === 'production' ? '' : 'http://127.0.0.1:6001');

/**
 * Get the full API endpoint URL
 * @param path - API path (e.g. "api/auth/signup" or "/api/auth/signup")
 * @returns Full URL or same-origin relative URL
 */
export function getApiUrl(path: string): string {
  // 已经是完整地址就原样返回:有的调用方先 getApiUrl 一次,再交给内部也会 getApiUrl 的
  // useWwApi().authenticatedFetch。线上 API_BASE_URL 为空(相对路径)时两次结果相同,
  // 本机开发时会拼成 http://127.0.0.1:6001/http://127.0.0.1:6001/api/...
  if (/^https?:\/\//.test(path)) return path;
  // Remove leading slash if present to avoid double slashes
  const cleanPath = path.startsWith('/') ? path.slice(1) : path;
  if (!API_BASE_URL) {
    // 相对路径，由 Vercel rewrites 代理
    return `/${cleanPath}`;
  }
  return `${API_BASE_URL}/${cleanPath}`;
}

// Export commonly used endpoints as constants
export const API_ENDPOINTS = {
  HEALTH: '/api/health',
  CHAT: '/api/chat',
  OPTIMIZE: '/api/optimize',
  STATUS: '/api/status',
  RESULTS: '/api/results',
  FAVORITES: '/api/favorites',
  SESSIONS: '/api/sessions',
  USAGE_CHECK: '/api/usage/check',
  HISTORY_DESIGNS: '/api/history/designs',
  FEISHU_BATCH_LINKS: '/api/feishu/get-batch-links',
  FEISHU_AUTO_NUMBER: '/api/feishu/auto-number',
  ERP_RECENT_RECORDS: '/api/erp/procurement/recent-records',
  ERP_GENERATE_PO: '/api/erp/procurement/generate-po',
  ERP_MATERIAL_RECORDS: '/api/erp/material/records',
  ERP_MATERIAL_LIST: '/api/erp/material/list',
  ERP_INVENTORY_ANALYSIS: '/api/erp/inventory/analysis',
  ERP_DRAFT: '/api/erp/procurement/draft',
  ERP_SUBMIT: '/api/erp/procurement/submit',
  ERP_APPROVE: '/api/erp/procurement/approve',
  ERP_PROCUREMENT_DASHBOARD: '/api/erp/procurement/dashboard',
} as const;
