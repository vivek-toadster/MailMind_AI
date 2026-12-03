import { useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { motion } from 'framer-motion'
import * as I from 'lucide-react'
import { api, errText, Mail, rangeParams, useApp } from '../lib/store'
import { ago, Avatar, Badge, Confirm, Empty, ErrorBox, Provider, Spinner, useFetch } from '../components/ui'

const run = (id: number, a: string) => a === 'read' || a === 'unread' ? api.patch(`/emails/${id}/read-status`, { is_read: a === 'read' }) : a === 'star' || a === 'unstar' ? api.patch(`/emails/${id}/star`, { starred: a === 'star' }) : a === 'archive' ? api.post(`/emails/${id}/archive`) : api.delete(`/emails/${id}`)

export default function MailPage() {
  const { view = 'all' } = useParams(); const [sp, setSp] = useSearchParams(); const s = useApp()
  const q = sp.get('q') || '', open = Number(sp.get('open')) || null
  const [page, setPage] = useState(1); const [sel, setSel] = useState<number[]>([]); const [busy, setBusy] = useState(false); const [del, setDel] = useState<number[] | null>(null)
  const [unread, setUnread] = useState(sp.get('unread') === '1'); const [cat, setCat] = useState('')
  useEffect(() => { setPage(1); setSel([]) }, [view, q, s.account, s.range, s.from, s.to, unread, cat])
  const list = useFetch<{ total: number; page_size: number; items: Mail[] }>('/emails', { view, q, page, unread, category: cat, ...rangeParams(s), ...(s.account ? { account: s.account } : {}) })
  const one = useFetch<Mail>(open ? `/emails/${open}` : null)
  const setOpen = (id: number | null) => { const n = new URLSearchParams(sp); id ? n.set('open', String(id)) : n.delete('open'); setSp(n) }
  const act = async (ids: number[], a: string) => { setBusy(true); let failed = ''; let ok = 0
    for (const id of ids) try { await run(id, a); ok++ } catch (e) { failed = errText(e) }
    failed ? s.toast(`${ids.length - ok} failed: ${failed}`, true) : s.toast(`${ok} updated`)
    if ((a === 'archive' || a === 'trash') && open && ids.includes(open)) setOpen(null)
    setSel([]); setBusy(false); s.set({ version: useApp.getState().version + 1 }); s.loadAccounts() }
  const ai = async (id: number) => { setBusy(true); try { await api.post('/ai/classify', { email_ids: [id] }); s.set({ version: useApp.getState().version + 1 }) } catch (e) { s.toast(errText(e), true) } setBusy(false) }
  const acc = (id: number) => s.accounts?.find(a => a.id === id)
  const items = list.data?.items ?? []; const m = open && one.data?.id === open ? one.data : null
  const Btn = ({ i: Ic, label, onClick }: any) => <button className="icon-btn" title={label} aria-label={label} disabled={busy} onClick={onClick}><Ic size={16} /></button>
  const pages = Math.max(1, Math.ceil((list.data?.total ?? 0) / 30))
  return <div className="flex h-full min-h-0 bg-white">
    <div className={`${open ? 'hidden md:flex' : 'flex'} flex-col w-full md:w-[390px] shrink-0 border-r border-line min-h-0`}>
      <div className="p-4 pb-2 border-b border-line">
        <div className="flex justify-between items-center"><div><h1 className="text-lg font-semibold capitalize">{q ? 'Search results' : view === 'all' ? 'All emails' : view}</h1><p className="text-xs text-muted">{list.data?.total ?? '…'} messages{q && ` for “${q}”`}</p></div>
          <Btn i={I.RefreshCw} label="Sync and refresh" onClick={async () => { try { await Promise.all(s.accounts!.filter(a => !s.account || a.id === s.account).map(a => api.post(`/accounts/${a.id}/sync`))); await s.loadAccounts(); list.reload(); s.toast('Sync started') } catch (e) { s.toast(errText(e), true) } }} /></div>
        <div className="flex items-center gap-1 mt-3 h-8"><input type="checkbox" aria-label="Select all" className="accent-brand-500 mr-2" checked={items.length > 0 && sel.length === items.length} onChange={e => setSel(e.target.checked ? items.map(x => x.id) : [])} />
          {sel.length ? <><span className="text-xs font-medium mr-auto">{sel.length} selected</span>{busy && <Spinner />}<Btn i={I.MailOpen} label="Mark read" onClick={() => act(sel, 'read')} /><Btn i={I.Mail} label="Mark unread" onClick={() => act(sel, 'unread')} /><Btn i={I.Star} label="Star" onClick={() => act(sel, 'star')} /><Btn i={I.Archive} label="Archive" onClick={() => act(sel, 'archive')} /><Btn i={I.Trash2} label="Trash" onClick={() => setDel(sel)} /></>
            : <><button onClick={() => setUnread(!unread)} className={`btn !h-7 !text-xs ${unread ? '!bg-brand-50 !border-brand-100 text-brand-600' : ''}`}>Unread only</button><select aria-label="Category" className="input !h-7 !text-xs ml-auto" value={cat} onChange={e => setCat(e.target.value)}><option value="">All categories</option>{['important', 'lead', 'promotion', 'social', 'newsletter', 'personal', 'transactional', 'general'].map(x => <option key={x}>{x}</option>)}</select></>}</div>
      </div>
      <div className="flex-1 overflow-y-auto">{list.error ? <div className="p-3"><ErrorBox text={list.error} retry={list.reload} /></div> : !list.data ? <div className="p-6 flex justify-center"><Spinner size={22} /></div> : !items.length ? <Empty title="No emails here" text={q ? 'Try different keywords or a wider date range.' : 'Nothing matches this folder, account and date range.'} /> : items.map(e =>
        <div key={e.id} className={`relative flex gap-3 px-4 py-3 border-b border-line cursor-pointer transition ${open === e.id ? 'bg-brand-50' : 'hover:bg-canvas'}`} onClick={() => setOpen(e.id)}>
          {!e.is_read && <i aria-label="Unread" className="absolute left-1.5 top-5 h-1.5 w-1.5 rounded-full bg-brand-500" />}
          <input type="checkbox" aria-label="Select email" className="accent-brand-500 self-start mt-2.5" checked={sel.includes(e.id)} onClick={x => x.stopPropagation()} onChange={() => setSel(sel.includes(e.id) ? sel.filter(x => x !== e.id) : [...sel, e.id])} />
          <Avatar name={e.sender_name || e.sender} />
          <button className="flex-1 min-w-0 text-left"><div className="flex gap-2"><span className={`truncate flex-1 ${e.is_read ? '' : 'font-semibold'}`}>{e.sender_name || e.sender}</span><span className="text-[11px] text-muted">{ago(e.date)}</span></div>
            <p className="text-[11px] text-muted truncate">{e.sender}</p><p className={`truncate text-[13px] mt-0.5 ${e.is_read ? '' : 'font-medium'}`}>{e.subject || '(no subject)'}</p><p className="truncate text-xs text-muted">{e.snippet}</p>
            <div className="flex items-center gap-1.5 mt-1.5"><Badge kind={e.category} />{e.important && e.category !== 'important' && <Badge kind="important" />}<span className="text-[11px] text-muted truncate flex-1">{acc(e.account_id)?.email}</span>{e.has_attachments && <I.Paperclip size={13} className="text-muted" />}</div></button>
          <button aria-label={e.starred ? 'Unstar' : 'Star'} className="self-start" onClick={x => { x.stopPropagation(); act([e.id], e.starred ? 'unstar' : 'star') }}><I.Star size={15} className={e.starred ? 'fill-amber-400 text-amber-400' : 'text-muted/50'} /></button>
        </div>)}</div>
      <div className="border-t border-line p-2 flex items-center justify-between text-xs text-muted"><button className="btn !h-7" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>Page {page} of {pages}<button className="btn !h-7" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button></div>
    </div>
    <div className={`${open ? 'flex' : 'hidden md:flex'} flex-1 flex-col min-w-0 bg-canvas`}>
      {!open ? <div className="m-auto"><Empty icon={I.MailOpen} title="Select an email" text="Its content, details and AI summary appear here." /></div> : one.error ? <div className="p-5"><ErrorBox text={one.error} retry={one.reload} /></div> : !m ? <div className="m-auto"><Spinner size={22} /></div> : <>
        <div className="h-14 shrink-0 bg-white border-b border-line flex items-center gap-1 px-3"><Btn i={I.ArrowLeft} label="Close" onClick={() => setOpen(null)} /><div className="flex-1" />{busy && <Spinner />}<Btn i={m.is_read ? I.Mail : I.MailOpen} label={m.is_read ? 'Mark unread' : 'Mark read'} onClick={() => act([m.id], m.is_read ? 'unread' : 'read')} /><Btn i={I.Star} label={m.starred ? 'Unstar' : 'Star'} onClick={() => act([m.id], m.starred ? 'unstar' : 'star')} /><Btn i={I.Archive} label="Archive" onClick={() => act([m.id], 'archive')} /><Btn i={I.Trash2} label="Trash" onClick={() => setDel([m.id])} /></div>
        <motion.article key={m.id} initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="flex-1 overflow-y-auto p-4 md:p-7"><div className="max-w-3xl mx-auto space-y-4">
          <h2 className="text-xl font-semibold tracking-tight break-words">{m.subject || '(no subject)'}</h2>
          <div className="flex gap-3"><Avatar name={m.sender_name || m.sender} size={42} /><div className="min-w-0 flex-1"><p className="font-semibold">{m.sender_name} <span className="font-normal text-muted break-all">&lt;{m.sender}&gt;</span></p><p className="text-xs text-muted break-all">To: {m.recipients || '—'}</p><p className="text-xs text-muted mt-0.5">{new Date(m.date).toLocaleString()}</p></div>{acc(m.account_id) && <Provider p={acc(m.account_id)!.provider} />}</div>
          <div className="rounded-2xl border border-brand-100 bg-brand-50/60 p-4"><div className="flex items-center gap-2"><I.Sparkles size={15} className="text-brand-500" /><b className="flex-1">AI summary</b><Badge kind={m.category} /><button className="btn !h-7 !text-xs" disabled={busy} onClick={() => ai(m.id)}>{m.ai ? 'Reprocess' : 'Analyze'}</button></div>
            {m.ai ? <><p className="mt-2 leading-relaxed">{m.ai.summary}</p><p className="mt-2 text-xs text-muted">Importance: <b className="capitalize">{m.ai.importance}</b> · {m.ai.explanation}</p></> : <p className="mt-2 text-xs text-muted">Not analyzed yet. Importance (from provider): {m.important ? 'high' : 'normal'}. Analyzing sends this email to Groq.</p>}</div>
          <div className="card p-5 md:p-7 whitespace-pre-wrap break-words leading-relaxed">{m.body || m.snippet || 'No text content.'}</div>
          {!!m.attachments?.length && <div className="flex flex-wrap gap-2">{m.attachments.map((a, i) => <div key={i} className="card px-3 py-2 flex items-center gap-2 text-xs"><I.Paperclip size={14} />{a.name}<span className="text-muted">{Math.ceil(a.size / 1024)} KB</span></div>)}</div>}
          <p className="text-xs text-muted">Account: {acc(m.account_id)?.email}</p>
        </div></motion.article></>}
    </div>
    <Confirm open={!!del} title="Move to trash?" text={`${del?.length} email(s) will be moved to trash in your mail provider.`} onNo={() => setDel(null)} onYes={() => { act(del!, 'trash'); setDel(null) }} />
  </div>
}
