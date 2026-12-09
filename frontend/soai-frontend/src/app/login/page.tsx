"use client";

import { Suspense, useEffect, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import Link from 'next/link';
import Image from 'next/image';
import { useAuth } from '@/contexts/AuthContext';
import { SITE, LOGO_TEXT, DEMO_MODE } from '@/lib/site'
import { useLocale } from '@/lib/i18n'

const LOGIN_TEXT = {
  zh: {
    missingFields: '请输入邮箱和密码',
    domainOnly: (domain: string) => `仅允许 @${domain} 邮箱登录`,
    emailNotVerified: '您的邮箱尚未验证，请先验证邮箱后再登录',
    loginFailed: '登录失败，请检查邮箱和密码',
    networkError: '网络错误，请稍后重试',
    signInHeading: '登录',
    emailLabel: '邮箱',
    passwordLabel: '密码',
    passwordPlaceholder: '输入密码',
    signingIn: '登录中...',
    signInButton: '登录',
    or: '或',
    noAccount: '还没有账号？',
    registerNow: '立即注册',
    termsNotice: '登录即表示您同意我们的服务条款和隐私政策',
    loading: '加载中...',
    switchLangTitle: 'Switch to English',
    switchLangLabel: 'EN',
  },
  en: {
    missingFields: 'Please enter your email and password',
    domainOnly: (domain: string) => `Only @${domain} email addresses are allowed`,
    emailNotVerified: 'Your email is not verified yet. Please verify it before signing in',
    loginFailed: 'Sign in failed. Please check your email and password',
    networkError: 'Network error, please try again later',
    signInHeading: 'Sign in to',
    emailLabel: 'Email',
    passwordLabel: 'Password',
    passwordPlaceholder: 'Enter password',
    signingIn: 'Signing in...',
    signInButton: 'Sign in',
    or: 'or',
    noAccount: "Don't have an account?",
    registerNow: 'Register now',
    termsNotice: 'By signing in, you agree to our Terms of Service and Privacy Policy',
    loading: 'Loading...',
    switchLangTitle: '切换为中文',
    switchLangLabel: '中文',
  },
} as const;

// Separate component that uses useSearchParams
function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { signIn } = useAuth();
  const [locale, setLocale] = useLocale();
  const t = LOGIN_TEXT[locale];

  // Get return URL from query parameters
  const returnUrl = searchParams.get('returnUrl') || '/';

  const [formData, setFormData] = useState({
    email: '',
    password: ''
  });

  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  // 演示站:不出登录框,直接用演示账号进(假数据后端谁都放行)。生产配置里 DEMO_MODE 为空。
  useEffect(() => {
    if (!DEMO_MODE) return;
    signIn('', '').then((r) => {
      if (r.success) router.replace(returnUrl === '/' ? '/erp' : returnUrl);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setFormData({
      ...formData,
      [e.target.name]: e.target.value
    });
    setError('');
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');

    // Validation
    if (!formData.email || !formData.password) {
      setError(t.missingFields);
      return;
    }

    const normalizedEmail = formData.email.trim().toLowerCase();
    // 没配域名(公开版默认)就不限制
    if (SITE.COMPANY_EMAIL_DOMAIN && !normalizedEmail.endsWith('@' + SITE.COMPANY_EMAIL_DOMAIN)) {
      setError(t.domainOnly(SITE.COMPANY_EMAIL_DOMAIN));
      return;
    }

    setLoading(true);

    try {
      const result = await signIn(normalizedEmail, formData.password);

      if (result.success) {
        // Redirect to return URL (or main page if not specified)
        router.push(returnUrl);
      } else {
        // Check if it's an email verification error
        if (result.error?.includes('Email not confirmed') ||
            result.error?.includes('email') ||
            result.error?.toLowerCase().includes('verify')) {
          setError(t.emailNotVerified);
        } else {
          setError(result.error || t.loginFailed);
        }
      }
    } catch (err) {
      setError(t.networkError);
    } finally {
      setLoading(false);
    }
  };

  if (DEMO_MODE) {
    return <div className="min-h-screen flex items-center justify-center text-slate-500">正在进入演示…</div>;
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-blue-50 to-indigo-100 p-4">
      <div className="max-w-md w-full bg-white rounded-lg shadow-lg p-8 relative">
        <button
          type="button"
          onClick={() => setLocale(locale === 'zh' ? 'en' : 'zh')}
          title={t.switchLangTitle}
          className="absolute top-4 right-4 px-2.5 py-1 text-xs font-medium text-gray-600 bg-gray-100 hover:bg-gray-200 rounded-md transition-colors"
        >
          {t.switchLangLabel}
        </button>
        {/* Header */}
        <div className="text-center mb-8">
          {/* Logo */}
          <div className="flex justify-center mb-4">
            {SITE.LOGIN_LOGO ? (
              <Image
                src={SITE.LOGIN_LOGO}
                alt="Logo"
                width={200}
                height={60}
                priority
                className="object-contain"
              />
            ) : (
              <span className="w-14 h-14 rounded-2xl bg-gradient-to-br from-blue-600 to-violet-600 text-white text-2xl font-bold flex items-center justify-center">
                {LOGO_TEXT}
              </span>
            )}
          </div>
          <h1 className="text-3xl font-bold text-gray-900 mb-2">
            {t.signInHeading} {SITE.LOGIN_TITLE || 'open-coo'}
          </h1>
          <p className="text-gray-600">
            {SITE.LOGIN_SUBTITLE || 'ERP + AI COO'}
          </p>
        </div>

        {/* Login Form */}
        <form onSubmit={handleSubmit} className="space-y-4">
          {/* Email */}
          <div>
            <label htmlFor="email" className="block text-sm font-medium text-gray-700 mb-1">
              {t.emailLabel}
            </label>
            <input
              type="email"
              id="email"
              name="email"
              value={formData.email}
              onChange={handleChange}
              required
              className="w-full px-4 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-transparent"
              placeholder="your.name@company.com"
            />
          </div>

          {/* Password */}
          <div>
            <label htmlFor="password" className="block text-sm font-medium text-gray-700 mb-1">
              {t.passwordLabel}
            </label>
            <input
              type="password"
              id="password"
              name="password"
              value={formData.password}
              onChange={handleChange}
              required
              className="w-full px-4 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-transparent"
              placeholder={t.passwordPlaceholder}
            />
          </div>

          {/* Error Message */}
          {error && (
            <div className="p-3 bg-red-50 border border-red-200 rounded-lg">
              <p className="text-sm text-red-600">{error}</p>
            </div>
          )}

          {/* Submit Button */}
          <button
            type="submit"
            disabled={loading}
            className="w-full px-4 py-3 bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:bg-gray-400 disabled:cursor-not-allowed transition-colors font-medium"
          >
            {loading ? t.signingIn : t.signInButton}
          </button>
        </form>

        {/* Divider */}
        <div className="my-6 flex items-center">
          <div className="flex-1 border-t border-gray-300"></div>
          <div className="px-4 text-sm text-gray-500">{t.or}</div>
          <div className="flex-1 border-t border-gray-300"></div>
        </div>

        {/* Register Link */}
        <div className="text-center">
          <p className="text-gray-600">
            {t.noAccount}{' '}
            <Link href="/register" className="text-blue-600 hover:text-blue-700 font-medium">
              {t.registerNow}
            </Link>
          </p>
        </div>

        {/* Footer Info */}
        <div className="mt-8 pt-6 border-t border-gray-200">
          <p className="text-xs text-gray-500 text-center">
            {t.termsNotice}
          </p>
        </div>
      </div>
    </div>
  );
}

// Main page component with Suspense boundary
export default function LoginPage() {
  return (
    <Suspense fallback={
      <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-blue-50 to-indigo-100">
        <div className="text-center">
          <div className="inline-block h-8 w-8 animate-spin rounded-full border-4 border-solid border-blue-600 border-r-transparent"></div>
          <p className="mt-4 text-gray-600">加载中...</p>
        </div>
      </div>
    }>
      <LoginForm />
    </Suspense>
  );
}
