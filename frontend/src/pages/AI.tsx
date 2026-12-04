import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import * as I from 'lucide-react'
import { api, errText, Mail, useApp } from '../lib/store'
import { ago, Card, Confirm, Empty, ErrorBox, Page, Skeleton, Spinner, useFetch } from '../components/ui'

const Ref = ({ e }: { e: Mail }) => <Link to={`/mail/all?open=${e.id}`} className="flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-canvas text-xs"><I.Mail size={13} className="text-brand-500 shrink-0" /><span className="truncate flex-1"><b>{e.sender_name || e.sender}</b> · {e.subject || '(no subject)'}</span><span className="text-muted">{ago(e.date)}</span></Link>

const INSIGHT_STYLES: Record<string, { card: string; icon: string; count: string }> = {
  important_unread: { card: 'border-amber-100 bg-amber-50/40', icon: 'bg-amber-100 text-amber-700', count: 'text-amber-700' },
  leads: { card: 'border-emerald-100 bg-emerald-50/40', icon: 'bg-emerald-100 text-emerald-700', count: 'text-emerald-700' },
  needs_response: { card: 'border-violet-100 bg-violet-50/40', icon: 'bg-violet-100 text-violet-700', count: 'text-violet-700' },
}

export function InsightList() {
  const account = useApp(s => s.account)
  const { data, error, reload } = useFetch<any>('/ai/insights', account ? { account } : {})
  if (error) return <ErrorBox text={error} retry={reload} />
  if (!data) return <Skeleton className="h-32" />
  return <div className="grid lg:grid-cols-3 gap-4">{[['important_unread', 'Important & unread', I.Flag], ['leads', 'Potential leads', I.Target], ['needs_response', 'May need a response', I.Reply]].map(([k, t, Ic]: any) => {
    const tone = INSIGHT_STYLES[k]
    return <div key={k} className={`min-w-0 rounded-xl border p-3 ${tone.card}`}><p className="flex items-center gap-2 font-medium mb-2"><span className={`h-7 w-7 rounded-lg grid place-items-center ${tone.icon}`}><Ic size={15} /></span>{t}<span className={`ml-auto text-lg font-semibold ${tone.count}`}>{data[k].count}</span></p>{data[k].items.length ? data[k].items.map((e: Mail) => <Ref key={e.id} e={e} />) : <p className="text-xs text-muted py-3">{data.analyzed || k === 'important_unread' ? 'Nothing right now.' : 'Run AI analysis to populate this.'}</p>}</div>
  })}</div>
}

const PROMPTS = ['Summarize my unread emails', 'Which emails need an urgent response?', 'Give me a daily summary', 'Show potential business leads']
type RetrievalInfo = { mode: string; semantic_matches: number; keyword_matches: number; sources_sent: number }
type ChatMessage = { me: boolean; text: string; refs?: Mail[]; n?: number; retrieval?: RetrievalInfo; warning?: string }
type ChatHistoryEntry = { role: 'user' | 'assistant'; content: string }
type ChatStreamEvent = { type: string; text?: string; detail?: string; answer?: string; references?: Mail[]; searched?: number; retrieval?: RetrievalInfo; retrieval_warning?: string | null }

async function streamChat(question: string, account: number | null, history: ChatHistoryEntry[], onEvent: (event: ChatStreamEvent) => void) {
  const token = localStorage.getItem('mm_token')
  const response = await fetch('/api/ai/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ question, account, stream: true, history }),
  })
  if (response.status === 401) {
    localStorage.removeItem('mm_token')
    location.reload()
    throw new Error('Your session expired. Please sign in again.')
  }
  if (!response.ok) {
    const body = await response.text()
    let detail = `Request failed (${response.status})`
    try { detail = JSON.parse(body).detail || detail } catch { /* Keep the HTTP status message. */ }
    throw new Error(detail)
  }
  if (!response.body) throw new Error('The server did not provide a response stream.')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let completed = false
  const consume = (block: string) => {
    const data = block.split('\n').filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
    if (!data) return
    const event = JSON.parse(data) as ChatStreamEvent
    if (event.type === 'error') throw new Error(event.detail || 'Chat streaming failed.')
    if (event.type === 'done') completed = true
    onEvent(event)
  }
  while (true) {
    const { value, done } = await reader.read()
    buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, '\n')
    const blocks = buffer.split('\n\n')
    buffer = blocks.pop() || ''
    blocks.forEach(consume)
    if (done) break
  }
  if (buffer.trim()) consume(buffer)
  if (!completed) throw new Error('The chat stream ended before the answer was complete.')
}

export default function AIPage() {
  const s = useApp(); const [msgs, set] = useState<ChatMessage[]>([]); const [q, setQ] = useState(''); const [busy, setBusy] = useState(''); const [confirmReclassify, setConfirmReclassify] = useState(false); const end = useRef<HTMLDivElement>(null)
  const ask = async (text: string) => { if (!text.trim() || busy) return; set(m => [...m, { me: true, text }, { me: false, text: '' }]); const assistantIndex = msgs.length + 1; setQ(''); setBusy('chat')
    const updateAssistant = (update: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage>)) => set(messages => messages.map((message, index) => {
      if (index !== assistantIndex) return message
      return { ...message, ...(typeof update === 'function' ? update(message) : update) }
    }))
    const history = msgs.slice(-6).map((message): ChatHistoryEntry => ({
      role: message.me ? 'user' : 'assistant',
      content: message.text.length <= 4000
        ? message.text
        : `${message.text.slice(0, 3500)}\n[...]\n${message.text.slice(-480)}`,
    })).filter(message => message.content.trim())
    try { await streamChat(text, s.account, history, event => {
      if (event.type === 'meta') updateAssistant({ n: event.searched, retrieval: event.retrieval, warning: event.retrieval_warning || undefined })
      if (event.type === 'delta') updateAssistant(message => ({ text: message.text + (event.text || '') }))
      if (event.type === 'done') updateAssistant({ text: event.answer || 'not found', refs: event.references || [] })
      setTimeout(() => end.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 20)
    }) } catch (e) {
      const detail = e instanceof Error ? e.message : errText(e)
      updateAssistant(message => message.text ? { warning: detail } : { text: '⚠ ' + detail })
    }
    setBusy(''); setTimeout(() => end.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 50) }
  const analyze = async () => { setBusy('analyze'); try { const { data } = await api.post('/ai/classify', { account: s.account }); s.toast(data.processed ? `Analyzed ${data.processed} emails` : 'Everything is already analyzed'); s.set({ version: useApp.getState().version + 1 }) } catch (e) { s.toast(errText(e), true) } setBusy('') }
  const reclassifyAll = async () => { setBusy('reclassify'); setConfirmReclassify(false); try { await api.post('/ai/reclassify', { account: s.account }); s.toast('Reclassification started in the background') } catch (e) { s.toast(errText(e), true) } setBusy('') }
  return <Page title="AI Insights" sub="Powered by Groq, grounded in your synced email" actions={<div className="flex flex-wrap gap-2"><button className="btn" disabled={!!busy} onClick={() => setConfirmReclassify(true)}>{busy === 'reclassify' ? <Spinner /> : <I.RefreshCw size={15} />}Reclassify all</button><button className="btn-primary" disabled={!!busy} onClick={analyze}>{busy === 'analyze' ? <Spinner /> : <I.Wand2 size={15} />}Analyze next 10 emails</button></div>}>
    {!s.user?.ai_consent && <div className="card bg-amber-50 border-amber-200 p-4 mb-5 flex items-center gap-3"><I.ShieldAlert size={18} className="text-amber-600" /><span className="flex-1">AI is off. Email content is sent to Groq and indexed in Qdrant only after you give consent. Embeddings are generated locally.</span><Link to="/settings" className="btn">Open settings</Link></div>}
    <Card title="Needs your attention" className="mb-5"><InsightList /></Card>
    <Card title="Ask your inbox" hint="Answers use a retrieved set of relevant and recent emails, with sources">
      <div className="min-h-[220px] max-h-[460px] overflow-y-auto space-y-3 mb-4">{!msgs.length && <Empty icon={I.Sparkles} title="What would you like to know?"><div className="flex flex-wrap justify-center gap-2">{PROMPTS.map(p => <button key={p} className="btn !rounded-full !border-brand-100 !bg-brand-50/60 !text-brand-700 hover:!bg-brand-100" onClick={() => ask(p)}>{p}</button>)}</div></Empty>}
        {msgs.map((m, i) => <div key={i} className={`flex ${m.me ? 'justify-end' : ''}`}><div className={`rounded-2xl px-4 py-3 max-w-[85%] whitespace-pre-wrap shadow-sm ${m.me ? 'bg-gradient-to-br from-brand-500 to-brand-600 text-white' : 'bg-brand-50/40 border border-brand-100 border-l-2 border-l-brand-300'}`}>{m.text}{!!m.refs?.length && <div className="mt-3 pt-2 border-t border-brand-200">{m.refs.map(e => <Ref key={e.id} e={e} />)}</div>}{m.n !== undefined && m.retrieval?.mode !== 'postgresql_statistics' && <p className="text-[11px] text-muted mt-2">Looked at {m.n} emails</p>}{m.retrieval && <p className={`inline-flex rounded-full px-2 py-0.5 text-[11px] mt-2 ${m.retrieval.mode === 'postgresql_statistics' ? 'bg-violet-100 text-violet-700' : 'bg-sky-100 text-sky-700'}`}>{m.retrieval.mode === 'postgresql_statistics' ? 'Used PostgreSQL statistics' : `Search: ${m.retrieval.semantic_matches} vector matches · ${m.retrieval.keyword_matches} keyword matches`}</p>}{m.warning && <p className="text-xs text-amber-700 bg-amber-50 rounded-lg px-2 py-1 mt-2">⚠ {m.warning}</p>}</div></div>)}
        {busy === 'chat' && <p className="flex gap-2 text-brand-600"><Spinner />Generating answer…</p>}<div ref={end} /></div>
      <form className="flex gap-2" onSubmit={e => { e.preventDefault(); ask(q) }}><input className="input flex-1 !h-11" value={q} onChange={e => setQ(e.target.value)} placeholder="Ask about senders, projects, unread mail…" aria-label="Question" /><button className="btn-primary !h-11" disabled={!!busy || !q.trim()}><I.ArrowUp size={16} />Ask</button></form>
    </Card>
    <Confirm open={confirmReclassify} title="Reclassify all emails?" text="This reprocesses all synced emails for the selected account with AI. Content goes to Groq and configured Qdrant only while AI consent is enabled. Embeddings are generated locally." onNo={() => setConfirmReclassify(false)} onYes={reclassifyAll} />
  </Page>
}
