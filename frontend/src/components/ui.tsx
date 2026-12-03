import { ReactNode, useCallback, useEffect, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { AlertCircle, CheckCircle2, Inbox, Loader2 } from 'lucide-react'
import { api, errText, useApp } from '../lib/store'

export function useFetch<T>(url: string | null, params: object = {}) {
  const version = useApp(s => s.version)
  const [s, set] = useState<{ data?: T; error?: string; loading: boolean }>({ loading: true })
  const key = JSON.stringify(params)
  const [n, setN] = useState(0)
  useEffect(() => { if (!url) return; let live = true; set(p => ({ ...p, loading: true, error: undefined }))
    api.get(url, { params: JSON.parse(key) }).then(r => live && set({ data: r.data, loading: false }), e => live && set({ error: errText(e), loading: false }))
    return () => { live = false } }, [url, key, version, n])
  return { ...s, reload: useCallback(() => setN(x => x + 1), []) }
}

export const Page = ({ title, sub, actions, children }: { title: string; sub?: string; actions?: ReactNode; children: ReactNode }) => (
  <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: .22 }} className="p-4 md:p-7 max-w-[1440px] mx-auto">
    <div className="flex flex-wrap items-end justify-between gap-3 mb-6"><div><h1 className="text-[22px] font-semibold tracking-tight">{title}</h1>{sub && <p className="text-muted mt-1">{sub}</p>}</div>{actions}</div>
    {children}
  </motion.div>)

export const Card = ({ title, hint, action, className = '', children }: { title?: string; hint?: string; action?: ReactNode; className?: string; children: ReactNode }) => (
  <section className={`card p-5 min-w-0 ${className}`}>{title && <header className="flex justify-between items-start gap-3 mb-4"><div><h3 className="font-semibold">{title}</h3>{hint && <p className="text-xs text-muted mt-0.5">{hint}</p>}</div>{action}</header>}{children}</section>)

export const Empty = ({ title, text, icon: I = Inbox, children }: { title: string; text?: string; icon?: any; children?: ReactNode }) => (
  <div className="flex flex-col items-center justify-center text-center py-12 px-6"><div className="h-11 w-11 rounded-xl bg-brand-50 text-brand-500 grid place-items-center mb-3"><I size={20} /></div><p className="font-medium">{title}</p>{text && <p className="text-muted text-[13px] mt-1 max-w-sm">{text}</p>}{children && <div className="mt-4">{children}</div>}</div>)

export const ErrorBox = ({ text, retry }: { text: string; retry?: () => void }) => (
  <div role="alert" className="card border-rose-200 bg-rose-50 text-rose-700 p-4 flex items-center gap-3"><AlertCircle size={18} /><span className="flex-1">{text}</span>{retry && <button className="btn" onClick={retry}>Retry</button>}</div>)

export const Skeleton = ({ className = '' }) => <div className={`animate-pulse rounded-2xl bg-line/70 ${className}`} />
export const Spinner = ({ size = 16 }) => <Loader2 size={size} className="animate-spin" />

const tones: Record<string, string> = { important: 'bg-amber-50 text-amber-700', lead: 'bg-emerald-50 text-emerald-700', promotion: 'bg-pink-50 text-pink-700', social: 'bg-sky-50 text-sky-700', newsletter: 'bg-violet-50 text-violet-700', personal: 'bg-teal-50 text-teal-700', transactional: 'bg-cyan-50 text-cyan-700', general: 'bg-slate-100 text-slate-600' }
export const Badge = ({ kind }: { kind: string }) => <span className={`inline-block rounded-md px-1.5 py-0.5 text-[11px] font-medium capitalize ${tones[kind] || tones.general}`}>{kind}</span>
export const Provider = ({ p, size = 28 }: { p: string; size?: number }) => <span title={p} style={{ width: size, height: size, fontSize: size * .45 }} className={`shrink-0 grid place-items-center rounded-lg font-bold ${p === 'gmail' ? 'bg-rose-50 text-rose-600' : 'bg-sky-50 text-sky-700'}`}>{p === 'gmail' ? 'G' : 'O'}</span>
export const Avatar = ({ name, size = 36 }: { name: string; size?: number }) => { const h = [...name].reduce((a, c) => a + c.charCodeAt(0), 0) % 360; return <span style={{ width: size, height: size, background: `hsl(${h} 60% 93%)`, color: `hsl(${h} 45% 35%)` }} className="shrink-0 grid place-items-center rounded-full font-semibold">{(name.trim()[0] || '?').toUpperCase()}</span> }

export const Toasts = () => { const t = useApp(s => s.toasts); return <div aria-live="polite" className="fixed bottom-5 right-5 z-50 space-y-2"><AnimatePresence>{t.map(x => <motion.div key={x.id} initial={{ opacity: 0, x: 20 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: 20 }} className="card shadow-pop px-4 py-3 flex gap-2.5 items-center max-w-sm">{x.bad ? <AlertCircle size={17} className="text-rose-600" /> : <CheckCircle2 size={17} className="text-emerald-600" />}{x.text}</motion.div>)}</AnimatePresence></div> }

export const Confirm = ({ open, title, text, onYes, onNo }: { open: boolean; title: string; text: string; onYes: () => void; onNo: () => void }) => <AnimatePresence>{open && <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="fixed inset-0 z-40 bg-ink/30 backdrop-blur-sm grid place-items-center p-4" onClick={onNo}><motion.div role="dialog" aria-modal initial={{ scale: .96 }} animate={{ scale: 1 }} className="card shadow-pop p-6 max-w-sm w-full" onClick={e => e.stopPropagation()}><h3 className="font-semibold text-base">{title}</h3><p className="text-muted mt-2">{text}</p><div className="flex justify-end gap-2 mt-6"><button className="btn" onClick={onNo} autoFocus>Cancel</button><button className="btn-primary !bg-rose-600 !border-rose-600" onClick={onYes}>Confirm</button></div></motion.div></motion.div>}</AnimatePresence>

export const ago = (d: string | null) => { if (!d) return 'Never'; const s = (Date.now() - +new Date(d)) / 1000; return s < 60 ? 'Just now' : s < 3600 ? `${s / 60 | 0}m ago` : s < 86400 ? `${s / 3600 | 0}h ago` : new Date(d).toLocaleDateString() }
