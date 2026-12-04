import axios from 'axios'
import { create } from 'zustand'

export type Account = { id: number; provider: 'gmail' | 'outlook'; email: string; status: string; error: string; progress: number; last_sync: string | null; total: number; unread: number; indexing?: { running: boolean; indexed: number; total: number } }
export type Mail = { id: number; account_id: number; sender_name: string; sender: string; subject: string; snippet: string; date: string; is_read: boolean; starred: boolean; folder: string; important: boolean; category: string; has_attachments: boolean; lead_status: string
  ai: null | { summary: string; explanation: string; importance: string; company: string; needs_response: boolean }
  body?: string; recipients?: string; attachments?: { name: string; size: number }[] }

export const api = axios.create({ baseURL: '/api' })
api.interceptors.request.use(c => { const t = localStorage.getItem('mm_token'); if (t) c.headers.Authorization = `Bearer ${t}`; return c })
api.interceptors.response.use(r => r, e => { if (e.response?.status === 401 && !e.config.url.startsWith('/auth')) { localStorage.removeItem('mm_token'); location.reload() } return Promise.reject(e) })
export const errText = (e: any): string => typeof e.response?.data?.detail === 'string' ? e.response.data.detail : e.response?.status === 422 ? 'Check the values you entered' : e.response ? `Request failed (${e.response.status})` : 'Cannot reach the server'

type State = { user: { email: string; ai_consent: boolean } | null; accounts: Account[] | null; account: number | null; range: string; from: string; to: string; version: number; toasts: { id: number; text: string; bad?: boolean }[]
  set: (p: Partial<State>) => void; toast: (text: string, bad?: boolean) => void; loadAccounts: () => Promise<void> }
export const useApp = create<State>((set, get) => ({
  user: null, accounts: null, account: null, range: '30', from: '', to: '', version: 0, toasts: [],
  set: p => set(p),
  toast: (text, bad) => { const id = Date.now() + Math.random(); set({ toasts: [...get().toasts, { id, text, bad }] }); setTimeout(() => set({ toasts: get().toasts.filter(t => t.id !== id) }), 4500) },
  loadAccounts: async () => { try { const { data } = await api.get('/accounts'); const before = get().accounts
    const finished = before?.some(a => a.status === 'syncing' && data.find((b: Account) => b.id === a.id)?.status !== 'syncing')
    set({ accounts: data, ...(finished ? { version: get().version + 1 } : {}) }) } catch (e) { get().toast(errText(e), true) } },
}))

export function rangeParams(s: { range: string; from: string; to: string }) {
  if (s.range === 'all') return {}
  if (s.range === 'custom') return { ...(s.from ? { start: new Date(s.from + 'T00:00').toISOString() } : {}), ...(s.to ? { end: new Date(new Date(s.to + 'T00:00').getTime() + 864e5).toISOString() } : {}) }
  const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - (+s.range - 1)); return { start: d.toISOString() }
}
