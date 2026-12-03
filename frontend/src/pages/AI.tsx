import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import * as I from 'lucide-react'
import { api, errText, Mail, useApp } from '../lib/store'
import { ago, Card, Confirm, Empty, ErrorBox, Page, Skeleton, Spinner, useFetch } from '../components/ui'

const Ref = ({ e }: { e: Mail }) => <Link to={`/mail/all?open=${e.id}`} className="flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-canvas text-xs"><I.Mail size={13} className="text-brand-500 shrink-0" /><span className="truncate flex-1"><b>{e.sender_name || e.sender}</b> · {e.subject || '(no subject)'}</span><span className="text-muted">{ago(e.date)}</span></Link>

export function InsightList() {
  const account = useApp(s => s.account)
  const { data, error, reload } = useFetch<any>('/ai/insights', account ? { account } : {})
  if (error) return <ErrorBox text={error} retry={reload} />
  if (!data) return <Skeleton className="h-32" />
  return <div className="grid lg:grid-cols-3 gap-4">{[['important_unread', 'Important & unread', I.Flag], ['leads', 'Potential leads', I.Target], ['needs_response', 'May need a response', I.Reply]].map(([k, t, Ic]: any) => <div key={k} className="min-w-0 rounded-xl border border-line p-3"><p className="flex items-center gap-2 font-medium mb-2"><Ic size={15} className="text-brand-500" />{t}<span className="ml-auto text-lg font-semibold">{data[k].count}</span></p>{data[k].items.length ? data[k].items.map((e: Mail) => <Ref key={e.id} e={e} />) : <p className="text-xs text-muted py-3">{data.analyzed || k === 'important_unread' ? 'Nothing right now.' : 'Run AI analysis to populate this.'}</p>}</div>)}</div>
}

const PROMPTS = ['Summarize my unread emails', 'Which emails need an urgent response?', 'Give me a daily summary', 'Show potential business leads']

export default function AIPage() {
  const s = useApp(); const [msgs, set] = useState<{ me: boolean; text: string; refs?: Mail[]; n?: number }[]>([]); const [q, setQ] = useState(''); const [busy, setBusy] = useState(''); const [confirmReclassify, setConfirmReclassify] = useState(false); const end = useRef<HTMLDivElement>(null)
  const ask = async (text: string) => { if (!text.trim() || busy) return; set(m => [...m, { me: true, text }]); setQ(''); setBusy('chat')
    try { const { data } = await api.post('/ai/chat', { question: text, account: s.account }); set(m => [...m, { me: false, text: data.answer, refs: data.references, n: data.searched }]) } catch (e) { set(m => [...m, { me: false, text: '⚠ ' + errText(e) }]) }
    setBusy(''); setTimeout(() => end.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 50) }
  const analyze = async () => { setBusy('analyze'); try { const { data } = await api.post('/ai/classify', { account: s.account }); s.toast(data.processed ? `Analyzed ${data.processed} emails` : 'Everything is already analyzed'); s.set({ version: useApp.getState().version + 1 }) } catch (e) { s.toast(errText(e), true) } setBusy('') }
  const reclassifyAll = async () => { setBusy('reclassify'); setConfirmReclassify(false); try { await api.post('/ai/reclassify', { account: s.account }); s.toast('Reclassification started in the background') } catch (e) { s.toast(errText(e), true) } setBusy('') }
  return <Page title="AI Insights" sub="Powered by Groq, grounded in your synced email" actions={<div className="flex flex-wrap gap-2"><button className="btn" disabled={!!busy} onClick={() => setConfirmReclassify(true)}>{busy === 'reclassify' ? <Spinner /> : <I.RefreshCw size={15} />}Reclassify all</button><button className="btn-primary" disabled={!!busy} onClick={analyze}>{busy === 'analyze' ? <Spinner /> : <I.Wand2 size={15} />}Analyze next 10 emails</button></div>}>
    {!s.user?.ai_consent && <div className="card bg-amber-50 border-amber-200 p-4 mb-5 flex items-center gap-3"><I.ShieldAlert size={18} className="text-amber-600" /><span className="flex-1">AI is off. Email content is sent to Groq, Gemini, and Qdrant only after you give consent.</span><Link to="/settings" className="btn">Open settings</Link></div>}
    <Card title="Needs your attention" className="mb-5"><InsightList /></Card>
    <Card title="Ask your inbox" hint="Answers use a retrieved set of relevant and recent emails, with sources">
      <div className="min-h-[220px] max-h-[460px] overflow-y-auto space-y-3 mb-4">{!msgs.length && <Empty icon={I.Sparkles} title="What would you like to know?"><div className="flex flex-wrap justify-center gap-2">{PROMPTS.map(p => <button key={p} className="btn !rounded-full" onClick={() => ask(p)}>{p}</button>)}</div></Empty>}
        {msgs.map((m, i) => <div key={i} className={`flex ${m.me ? 'justify-end' : ''}`}><div className={`rounded-2xl px-4 py-3 max-w-[85%] whitespace-pre-wrap ${m.me ? 'bg-brand-500 text-white' : 'bg-canvas border border-line'}`}>{m.text}{!!m.refs?.length && <div className="mt-3 pt-2 border-t border-line">{m.refs.map(e => <Ref key={e.id} e={e} />)}</div>}{m.n !== undefined && <p className="text-[11px] text-muted mt-2">Looked at {m.n} emails</p>}</div></div>)}
        {busy === 'chat' && <p className="flex gap-2 text-muted"><Spinner />Reading your emails…</p>}<div ref={end} /></div>
      <form className="flex gap-2" onSubmit={e => { e.preventDefault(); ask(q) }}><input className="input flex-1 !h-11" value={q} onChange={e => setQ(e.target.value)} placeholder="Ask about senders, projects, unread mail…" aria-label="Question" /><button className="btn-primary !h-11" disabled={!!busy || !q.trim()}><I.ArrowUp size={16} />Ask</button></form>
    </Card>
    <Confirm open={confirmReclassify} title="Reclassify all emails?" text="This reprocesses all synced emails for the selected account with AI. Content goes to Groq, Gemini, and configured Qdrant only while AI consent is enabled." onNo={() => setConfirmReclassify(false)} onYes={reclassifyAll} />
  </Page>
}
