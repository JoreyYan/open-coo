/**
 * useSessionId Hook
 *
 * Manages browser session ID for tracking unregistered users.
 * Session ID is stored in localStorage and persists across page refreshes.
 */

import { useEffect, useState } from 'react';

export function useSessionId(): string {
  const [sessionId, setSessionId] = useState<string>('');

  useEffect(() => {
    // Only run in browser
    if (typeof window === 'undefined') return;

    // Get existing session ID from localStorage
    let id = localStorage.getItem('soai_session_id');

    if (!id) {
      // Create new session ID
      id = `session_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`;
      localStorage.setItem('soai_session_id', id);
    }

    setSessionId(id);
  }, []);

  return sessionId;
}
