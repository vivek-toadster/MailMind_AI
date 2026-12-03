import { useState } from 'react'
import { ArrowRight, Lock, RefreshCw, Sparkles } from 'lucide-react'
import { api, errText, useApp } from '../lib/store'
import { Provider, Spinner } from './ui'

export function ConnectButtons() {
  const toast = useApp(s => s.toast); const [busy, setBusy] = useState('')
  const go = async (p: string) => { setBusy(p); try { location.href = (await api.post(`/accounts/${p}/connect`)).data.url } catch (e) { toast(errText(e), true); setBusy('') } }
  return <div className="grid sm:grid-cols-2 gap-3 w-full">{[['gmail', 'Gmail', 'Google Workspace or personal'], ['outlook', 'Outlook', 'Microsoft 365 or Outlook.com']].map(([id, n, d]) =>
    <button key={id} disabled={!!busy} onClick={() => go(id)} className="card p-4 flex items-center gap-3 text-left hover:border-brand-500 hover:shadow-pop transition group"><Provider p={id} size={40} /><span className="flex-1"><b className="font-semibold block">Connect {n}</b><span className="text-xs text-muted">{d}</span></span>{busy === id ? <Spinner /> : <ArrowRight size={16} className="text-muted group-hover:text-brand-500 group-hover:translate-x-0.5 transition" />}</button>)}</div>
}

export const Onboarding = () => <div className="max-w-2xl mx-auto px-5 py-16 md:py-24 text-center">
  <span className="inline-flex items-center gap-1.5 rounded-full bg-brand-50 text-brand-600 px-3 py-1 text-xs font-medium"><Sparkles size={13} />Welcome to MailMind AI</span>
  <h1 className="text-3xl md:text-4xl font-semibold tracking-tight mt-5">All your inboxes, one clear picture</h1>
  <p className="text-muted text-[15px] mt-3 mb-9">Connect a Gmail or Outlook account to sync your real email. Your dashboard fills in as messages arrive.</p>
  <ConnectButtons />
  <div className="flex flex-wrap justify-center gap-6 mt-8 text-xs text-muted"><span className="flex gap-1.5"><Lock size={14} />Tokens encrypted on your server</span><span className="flex gap-1.5"><RefreshCw size={14} />Add as many accounts as you need</span></div>
</div>
