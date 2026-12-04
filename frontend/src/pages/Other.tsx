import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import * as I from 'lucide-react'
import { api, errText, Mail, useApp } from '../lib/store'
import { ago, Avatar, Card, Confirm, Empty, ErrorBox, Page, Provider, Skeleton, useFetch } from '../components/ui'
import { ConnectButtons } from '../components/Connect'

export function Leads() {
  const s = useApp(); const [f, setF] = useState('all')
  const { data, error, reload } = useFetch<Mail[]>('/leads', s.account ? { account: s.account } : {})
  const rows = data?.filter(e => f === 'all' || (f === 'high' ? e.ai?.importance === 'high' : e.lead_status === f))
  const update = async (id: number, status: string) => { try { await api.patch(`/leads/${id}`, { status }); reload() } catch (e) { s.toast(errText(e), true) } }
  return <Page title="Leads" sub="Business opportunities identified by AI from real email content">
    <div className="flex flex-wrap gap-2 mb-4">{[['all', 'All Leads'], ['new', 'New'], ['high', 'High Priority'], ['contacted', 'Contacted'], ['follow_up', 'Follow-up Required']].map(([k, l]) => <button key={k} onClick={() => setF(k)} className={`btn !rounded-full ${f === k ? '!bg-ink !text-white !border-ink' : ''}`}>{l}</button>)}</div>
    {error ? <ErrorBox text={error} retry={reload} /> : !rows ? <Skeleton className="h-64" /> : !rows.length ? <Card><Empty icon={I.Target} title="No leads here" text="Leads appear after AI analysis finds a genuine business opportunity."><Link to="/ai" className="btn-primary">Analyze emails</Link></Empty></Card> :
      <div className="grid md:grid-cols-2 xl:grid-cols-3 gap-4">{rows.map(e => <Card key={e.id} className="flex flex-col gap-3 hover:shadow-pop transition">
        <div className="flex gap-3"><Avatar name={e.sender_name || e.sender} size={40} /><div className="min-w-0 flex-1"><b className="block truncate">{e.sender_name || e.sender}</b><span className="text-xs text-muted block truncate">{e.ai?.company || 'Company not stated'}</span><span className="text-xs text-muted block truncate">{e.sender}</span></div><span className={`h-fit rounded-md px-2 py-0.5 text-[11px] font-medium capitalize ${e.ai?.importance === 'high' ? 'bg-rose-50 text-rose-700' : 'bg-canvas text-muted'}`}>{e.ai?.importance}</span></div>
        <p className="font-medium line-clamp-2">{e.subject}</p><p className="text-xs text-muted bg-canvas rounded-lg p-2.5 flex-1">{e.ai?.explanation}</p>
        <p className="text-[11px] text-muted truncate">{s.accounts?.find(a => a.id === e.account_id)?.email} · {new Date(e.date).toLocaleDateString()}</p>
        <div className="flex gap-2"><select aria-label="Follow-up status" className="input flex-1" value={e.lead_status} onChange={x => update(e.id, x.target.value)}><option value="new">New</option><option value="contacted">Contacted</option><option value="follow_up">Follow-up required</option></select><Link className="btn" to={`/mail/all?open=${e.id}`}>Open email</Link></div></Card>)}</div>}
  </Page>
}

export function Accounts() {
  const s = useApp(); const [sp, setSp] = useSearchParams(); const [gone, setGone] = useState<number | null>(null); const [add, setAdd] = useState(false)
  useEffect(() => { if (sp.get('connected')) s.toast('Account connected. Syncing now.'); if (sp.get('error')) s.toast('Could not connect the account. Please try again.', true); if ([...sp].length) setSp({}, { replace: true }) }, [])
  const call = async (p: Promise<any>) => { try { await p; await s.loadAccounts(); s.set({ version: useApp.getState().version + 1 }) } catch (e) { s.toast(errText(e), true) } }
  return <Page title="Connected Accounts" sub="Gmail and Outlook, as many as you need" actions={<button className="btn-primary" onClick={() => setAdd(!add)}><I.Plus size={15} />Connect New Account</button>}>
    {add && <div className="mb-5 max-w-2xl"><ConnectButtons /></div>}
    <div className="grid lg:grid-cols-2 gap-4">{s.accounts!.map(a => <Card key={a.id}>
      <div className="flex items-center gap-3"><Provider p={a.provider} size={44} /><div className="min-w-0 flex-1"><b className="block truncate">{a.email}</b><span className={`text-xs capitalize ${a.status === 'connected' ? 'text-emerald-600' : a.status === 'syncing' ? 'text-amber-600' : 'text-rose-600'}`}>● {a.status === 'reauth' ? 'Reconnect required' : a.status}</span></div></div>
      {a.error && <p className="mt-3 text-xs bg-rose-50 text-rose-700 rounded-lg p-2.5">{a.error}</p>}
      <div className="grid grid-cols-3 gap-2 my-4">{[['Retrieved', a.status === 'syncing' ? `${a.progress}…` : a.total], ['Unread', a.unread], ['Last sync', ago(a.last_sync)]].map(([l, v]) => <div key={l} className="bg-canvas rounded-xl p-3"><p className="text-[11px] text-muted">{l}</p><b>{v}</b></div>)}</div>
      {a.indexing?.running && <p className="mb-4 text-xs text-muted">Embedding emails: {a.indexing.indexed} / {a.indexing.total}</p>}
      <div className="flex gap-2"><button className="btn" disabled={a.status === 'syncing'} onClick={() => call(api.post(`/accounts/${a.id}/sync`))}><I.RefreshCw size={14} className={a.status === 'syncing' ? 'animate-spin' : ''} />Sync</button><button className="btn text-rose-600 ml-auto" onClick={() => setGone(a.id)}><I.Unplug size={14} />Disconnect</button></div>
    </Card>)}</div>
    <Confirm open={!!gone} title="Disconnect account?" text="Its synced emails and AI results are removed from MailMind. Your mailbox is not changed." onNo={() => setGone(null)} onYes={() => { call(api.delete(`/accounts/${gone}`)); s.set({ account: null }); setGone(null) }} />
  </Page>
}

export function Settings() {
  const s = useApp(); const [wipe, setWipe] = useState(false)
  const consent = async (v: boolean) => { try { s.set({ user: (await api.patch('/me', { ai_consent: v })).data }); s.toast('Saved') } catch (e) { s.toast(errText(e), true) } }
  return <Page title="Settings"><div className="max-w-2xl space-y-4">
    <Card title="Profile"><p>{s.user?.email}</p></Card>
    <Card title="AI classification" hint="Control what leaves your server"><label className="flex gap-4 items-center cursor-pointer"><span className="flex-1">Allow email content to be sent to Groq and indexed in the configured Qdrant server. Embeddings are generated locally.</span><input type="checkbox" className="h-5 w-5 accent-brand-500" checked={!!s.user?.ai_consent} onChange={e => consent(e.target.checked)} /></label></Card>
    <Card title="Accounts & synchronization" hint="Sync runs on connect, at backend startup, and every 15 minutes while the backend is running. Manual sync is still available."><Link to="/accounts" className="btn">Manage accounts</Link></Card>
    <Card title="Security"><p className="text-muted">Passwords are hashed. OAuth tokens are encrypted and never sent to the browser. Sessions expire after 7 days.</p></Card>
    <Card title="Notifications"><p className="text-muted">Sync progress and account problems appear under the bell icon. Email or push notifications are not available yet.</p></Card>
    <Card title="Data management" hint="Removes all connected accounts and synced email from MailMind"><button className="btn text-rose-600" onClick={() => setWipe(true)}><I.Trash2 size={14} />Delete synced data</button></Card>
  </div><Confirm open={wipe} title="Delete all synced data?" text="This cannot be undone. Your mailboxes are not changed." onNo={() => setWipe(false)} onYes={async () => { setWipe(false); try { await api.delete('/data'); s.set({ account: null }); await s.loadAccounts(); s.toast('Data deleted') } catch (e) { s.toast(errText(e), true) } }} /></Page>
}
