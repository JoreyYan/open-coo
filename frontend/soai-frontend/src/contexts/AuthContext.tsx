"use client";

// Updated: Added refresh lock to prevent concurrent token refresh
import React, { createContext, useCallback, useContext, useState, useEffect, useRef, ReactNode } from 'react';
import { getApiUrl } from '@/lib/api-config';
import { DEMO_MODE } from '@/lib/site';
// 引入即生效:发往后端 /api/ 的 fetch 自动带登录令牌(见 lib/auth-fetch.ts)。
import { setAuthRefresher, syncAuthCookie } from '@/lib/auth-fetch';

interface User {
  id: string;
  email: string;
  display_name: string;
  company?: string;
  department?: string;
  phone_number?: string;
  email_confirmed?: boolean;
}

interface AuthSession {
  access_token: string;
  refresh_token: string;
}

function accessTokenNeedsRefresh(accessToken: string): boolean {
  try {
    const payload = accessToken.split('.')[1];
    if (!payload) return true;
    const normalized = payload.replace(/-/g, '+').replace(/_/g, '/');
    const padding = '='.repeat((4 - normalized.length % 4) % 4);
    const decoded = JSON.parse(atob(normalized + padding)) as { exp?: number };
    return typeof decoded.exp !== 'number' || decoded.exp * 1000 <= Date.now() + 5 * 60 * 1000;
  } catch {
    return true;
  }
}

interface AuthContextType {
  user: User | null;
  session: AuthSession | null;
  loading: boolean;
  signUp: (email: string, password: string, displayName?: string, phoneNumber?: string, company?: string, role?: string) => Promise<{ success: boolean; error?: string; needsVerification?: boolean }>;
  signIn: (email: string, password: string) => Promise<{ success: boolean; error?: string }>;
  signOut: () => Promise<void>;
  refreshToken: () => Promise<boolean>;
  resendVerification: (email: string) => Promise<{ success: boolean; error?: string }>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [session, setSession] = useState<AuthSession | null>(null);
  const [loading, setLoading] = useState(true);
  const sessionRef = useRef<AuthSession | null>(null);
  const refreshingRef = useRef<boolean>(false);
  const refreshPromiseRef = useRef<Promise<boolean> | null>(null);

  /**
   * 把本地会话彻底清掉,让界面退回未登录。
   *
   * 这是**唯一的出路**:刷新令牌真的失效时,不清会话就只剩一个死循环 ——
   * 页面看起来还登着、每个请求都 401、每次刷新都失败,而 app 里没有任何一处
   * 会因此把人送回登录页。用户看到的就是那句「登录已过期」,却无处可去。
   */
  const clearSession = useCallback(() => {
    sessionRef.current = null;
    setSession(null);
    setUser(null);
    localStorage.removeItem('auth_session');
    localStorage.removeItem('auth_user');
  }, []);

  const refreshToken = useCallback(async (sessionOverride?: AuthSession): Promise<boolean> => {
    if (refreshingRef.current && refreshPromiseRef.current) {
      return refreshPromiseRef.current;
    }

    // sessionRef 是在挂载流程里才填上的,而 wwAuthFetch 在 401 时调的是**无参** refresh()。
    // 挂载那一小段时间里 sessionRef 还是 null,原来这里直接 return false ——
    // 那次 401 就被静默放弃了(线上 401 的条数远多于刷新请求的条数,正是这个)。
    // localStorage 才是唯一的事实来源,现读一次。
    let activeSession: AuthSession | null = sessionOverride || sessionRef.current;
    if (!activeSession?.refresh_token) {
      try {
        const stored = localStorage.getItem('auth_session');
        if (stored) activeSession = JSON.parse(stored) as AuthSession;
      } catch {
        activeSession = null;
      }
    }
    if (!activeSession?.refresh_token) return false;

    refreshingRef.current = true;
    const performRefresh = async (): Promise<boolean> => {
      try {
        let refreshSession = activeSession;
        const stored = localStorage.getItem('auth_session');
        if (stored) {
          const latestSession = JSON.parse(stored) as AuthSession;
          if (
            latestSession.access_token
            && latestSession.refresh_token
            && latestSession.refresh_token !== activeSession.refresh_token
          ) {
            if (!accessTokenNeedsRefresh(latestSession.access_token)) {
              sessionRef.current = latestSession;
              setSession(latestSession);
              return true;
            }
            refreshSession = latestSession;
          }
        }

        const response = await fetch(getApiUrl('api/auth/refresh'), {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            refresh_token: refreshSession.refresh_token,
          }),
        });
        const data = await response.json().catch(() => ({} as { success?: boolean }));
        if (!response.ok || !data.success) {
          // 401 = 后端明确判定「这枚刷新令牌无效」—— 这是**定论**,不是网络抖动,
          // 再等下去也不会好。清掉会话,让登录页出现。
          // 503(上游不通)和别的错**不清**:那是暂时的,登出会把一次抖动放大成全员重登。
          if (response.status === 401) clearSession();
          return false;
        }

        const newSession: AuthSession = {
          access_token: data.session.access_token,
          refresh_token: data.session.refresh_token,
        };
        sessionRef.current = newSession;
        setSession(newSession);
        localStorage.setItem('auth_session', JSON.stringify(newSession));

        const userResponse = await fetch(getApiUrl('api/auth/me'), {
          headers: {
            'Authorization': `Bearer ${newSession.access_token}`,
          },
        });
        if (userResponse.ok) {
          const userData = await userResponse.json();
          if (userData.success) {
            setUser(userData.user);
            localStorage.setItem('auth_user', JSON.stringify(userData.user));
          }
        }
        return true;
      } catch (error) {
        console.error('[AuthContext] Error refreshing token:', error);
        return false;
      }
    };

    const refreshPromise = (
      typeof navigator !== 'undefined' && navigator.locks
        ? navigator.locks.request<Promise<boolean>>('soai-auth-refresh', performRefresh)
            .then(result => result)
        : performRefresh()
    ).finally(() => {
        refreshingRef.current = false;
        refreshPromiseRef.current = null;
    });

    refreshPromiseRef.current = refreshPromise;
    return refreshPromise;
  }, [clearSession]);

  // Load session from localStorage on mount
  useEffect(() => {
    let cancelled = false;
    const loadSession = async () => {
      try {
        const storedSession = localStorage.getItem('auth_session');
        const storedUser = localStorage.getItem('auth_user');

        console.log('[AuthContext] Loading from localStorage:', {
          hasSession: !!storedSession,
          hasUser: !!storedUser
        });

        if (storedSession && storedUser) {
          const parsedSession: AuthSession = JSON.parse(storedSession);
          const parsedUser: User = JSON.parse(storedUser);

          setUser(parsedUser);
          if (accessTokenNeedsRefresh(parsedSession.access_token)) {
            const refreshed = await refreshToken(parsedSession);
            if (!refreshed && !cancelled && localStorage.getItem('auth_session')) {
              // 只在**会话还在**的时候保留它:refreshToken 判定令牌已失效时会把
              // localStorage 清掉,这里再 setSession(parsedSession) 等于又把人按回
              // 那具尸体上 —— 页面看着还登着,每个请求都 401。
              // 留着缓存的唯一理由是"这次失败是暂时的"(网络抖动 / Supabase 5xx)。
              sessionRef.current = parsedSession;
              setSession(parsedSession);
            }
          } else if (!cancelled) {
            sessionRef.current = parsedSession;
            setSession(parsedSession);
          }
        } else if (DEMO_MODE) {
          // 演示站(假数据后端):不让人输邮箱密码,直接用演示账号进。生产配置里 DEMO_MODE 为空,走不到这里。
          const response = await fetch(getApiUrl('api/auth/signin'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ demo: true }),
          });
          const data = await response.json().catch(() => ({} as { success?: boolean }));
          if (!cancelled && data.success && data.session && data.user) {
            const demoSession: AuthSession = {
              access_token: data.session.access_token,
              refresh_token: data.session.refresh_token,
            };
            sessionRef.current = demoSession;
            setSession(demoSession);
            setUser(data.user);
            localStorage.setItem('auth_session', JSON.stringify(demoSession));
            localStorage.setItem('auth_user', JSON.stringify(data.user));
          }
        }
      } catch (error) {
        console.error('[AuthContext] Error loading session:', error);
        localStorage.removeItem('auth_session');
        localStorage.removeItem('auth_user');
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void loadSession();
    return () => {
      cancelled = true;
    };
  }, [refreshToken]);

  // 被后端总闸以"未登录"拒掉的请求,靠这个刷新后重发一次。
  useEffect(() => {
    setAuthRefresher(() => refreshToken());
    return () => setAuthRefresher(null);
  }, [refreshToken]);

  // 下载链接带不了请求头,令牌另同步一份 cookie(后端只在 GET 时认)。
  // 还在读本地会话时不动它:那一刻 session 是空的,清掉会让刚打开页面就点下载的人被拒。
  useEffect(() => {
    if (loading) return;
    syncAuthCookie(session?.access_token ?? null);
  }, [loading, session]);

  // Auto-refresh token before expiry (JWT tokens typically expire in 1 hour)
  useEffect(() => {
    if (!session) return;

    const refreshInterval = setInterval(() => {
      refreshToken();
    }, 50 * 60 * 1000); // Refresh every 50 minutes

    return () => clearInterval(refreshInterval);
  }, [refreshToken, session]);

  const signUp = async (email: string, password: string, displayName?: string, phoneNumber?: string, company?: string, role?: string) => {
    try {
      const response = await fetch(getApiUrl('api/auth/signup'), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          email,
          password,
          display_name: displayName,
          phone_number: phoneNumber,
          company: company,
          department: role  // Using department field for role
        }),
      });

      const data = await response.json();

      if (data.success) {
        // If email verification is required, session will be null
        if (data.needs_verification) {
          return {
            success: true,
            needsVerification: true,
            error: data.message || 'Please check your email to verify your account'
          };
        }

        // If no verification needed, save session
        if (data.session) {
          const newSession: AuthSession = {
            access_token: data.session.access_token,
            refresh_token: data.session.refresh_token
          };
          setUser(data.user);
          sessionRef.current = newSession;
          setSession(newSession);
          localStorage.setItem('auth_session', JSON.stringify(newSession));
          localStorage.setItem('auth_user', JSON.stringify(data.user));
        }

        return { success: true };
      } else {
        return { success: false, error: data.error || 'Registration failed' };
      }
    } catch (error) {
      return { success: false, error: 'Network error' };
    }
  };

  const resendVerification = async (email: string) => {
    try {
      const response = await fetch(getApiUrl('api/auth/resend-verification'), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ email }),
      });

      const data = await response.json();

      if (data.success) {
        return { success: true };
      } else {
        return { success: false, error: data.error || 'Failed to resend verification' };
      }
    } catch (error) {
      return { success: false, error: 'Network error' };
    }
  };

  const signIn = async (email: string, password: string) => {
    try {
      const response = await fetch(getApiUrl('api/auth/signin'), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          email,
          password
        }),
      });

      const data = await response.json();

      if (data.success) {
        const newSession: AuthSession = {
          access_token: data.session.access_token,
          refresh_token: data.session.refresh_token
        };
        setUser(data.user);
        sessionRef.current = newSession;
        setSession(newSession);
        localStorage.setItem('auth_session', JSON.stringify(newSession));
        localStorage.setItem('auth_user', JSON.stringify(data.user));
        return { success: true };
      } else {
        return { success: false, error: data.error || 'Login failed' };
      }
    } catch (error) {
      return { success: false, error: 'Network error' };
    }
  };

  const signOut = async () => {
    try {
      if (session) {
        await fetch(getApiUrl('api/auth/signout'), {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${session.access_token}`
          }
        });
      }
    } catch (error) {
      console.error('Error signing out:', error);
    } finally {
      clearSession();
    }
  };

  const value: AuthContextType = {
    user,
    session,
    loading,
    signUp,
    signIn,
    signOut,
    refreshToken,
    resendVerification
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}
