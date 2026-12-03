import { useState } from 'react'
import { motion } from 'framer-motion'
import { MailCheck, Sparkles, Target, BarChart3 } from 'lucide-react'
import { api, errText } from '../lib/store'
import { Spinner } from '../components/ui'

export default function Login({ done }: { done: (token: string) => void }) {
  const [reg, setReg] = useState(false); const [email, setE] = useState(''); const [password, setP] = useState(''); const [err, setErr] = useState(''); const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => { e.preventDefault(); setBusy(true); setErr(''); try { done((await api.post(reg ? '/auth/register' : '/auth/login', { email, password })).data.token) } catch (x) { setErr(errText(x)) } setBusy(false) }
  return <div className="min-h-screen grid lg:grid-cols-2 bg-white">
    <div className="hidden lg:flex flex-col justify-between bg-[#12132b] text-white p-12">
      <div className="flex items-center gap-2.5 font-semibold text-base"><span className="h-9 w-9 rounded-xl bg-brand-500 grid place-items-center"><MailCheck size={18} /></span>MailMind AI</div>
      <div><h2 className="text-4xl font-semibold tracking-tight leading-tight max-w-md">Email intelligence for every inbox you own.</h2>
        <div className="mt-10 space-y-5">{[[BarChart3, 'Unified analytics', 'Volume, senders and trends across accounts'], [Target, 'Lead discovery', 'Spot real opportunities in your mail'], [Sparkles, 'Ask your inbox', 'Answers with links to the source emails']].map(([Ic, t, d]: any) => <div key={t} className="flex gap-4"><span className="h-10 w-10 rounded-xl bg-white/10 grid place-items-center"><Ic size={18} /></span><div><b>{t}</b><p className="text-white/60">{d}</p></div></div>)}</div></div>
      <p className="text-white/40 text-xs">Gmail · Outlook</p>
    </div>
    <div className="grid place-items-center p-6"><motion.form initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} onSubmit={submit} className="w-full max-w-sm space-y-4">
      <div><h1 className="text-2xl font-semibold tracking-tight">{reg ? 'Create your account' : 'Welcome back'}</h1><p className="text-muted mt-1">{reg ? 'Start by creating your MailMind login.' : 'Sign in to your workspace.'}</p></div>
      <label className="block font-medium">Email<input required type="email" className="input w-full !h-11 mt-1.5 font-normal" value={email} onChange={e => setE(e.target.value)} /></label>
      <label className="block font-medium">Password<input required type="password" minLength={8} className="input w-full !h-11 mt-1.5 font-normal" value={password} onChange={e => setP(e.target.value)} placeholder="At least 8 characters" /></label>
      {err && <p role="alert" className="text-rose-600">{err}</p>}
      <button className="btn-primary w-full !h-11" disabled={busy}>{busy && <Spinner />}{reg ? 'Create account' : 'Sign in'}</button>
      <p className="text-center text-muted">{reg ? 'Already registered?' : 'New here?'} <button type="button" className="text-brand-500 font-medium" onClick={() => { setReg(!reg); setErr('') }}>{reg ? 'Sign in' : 'Create account'}</button></p>
    </motion.form></div>
  </div>
}
