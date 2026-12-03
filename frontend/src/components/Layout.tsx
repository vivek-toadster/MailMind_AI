import { useEffect, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { AnimatePresence, motion } from 'framer-motion'
import * as I from 'lucide-react'
import { useApp } from '../lib/store'
import { Avatar, Provider, Toasts } from './ui'
import { Onboarding } from './Connect'

const nav = [['', [['/', 'Overview', I.LayoutDashboard], ['/mail/all', 'All Emails', I.Mails], ['/mail/inbox', 'Inbox', I.Inbox], ['/mail/important', 'Important', I.Flag], ['/leads', 'Leads', I.Target]]],
  ['Categories', [['/mail/promotions', 'Promotions', I.Tag], ['/mail/social', 'Social', I.Users], ['/mail/newsletters', 'Newsletters', I.Newspaper], ['/mail/sent', 'Sent', I.Send], ['/mail/drafts', 'Drafts', I.FileText], ['/mail/archived', 'Archived', I.Archive]]],
  ['Intelligence', [['/analytics', 'Analytics', I.BarChart3], ['/ai', 'AI Insights', I.Sparkles], ['/accounts', 'Connected Accounts', I.AtSign], ['/settings', 'Settings', I.Settings]]]] as const

function Menu({ label, children }: { label: React.ReactNode; children: (close: () => void) => React.ReactNode }) {
  const [o, set] = useState(false)
  return <div className="relative"><button onClick={() => set(!o)} aria-expanded={o}>{label}</button><AnimatePresence>{o && <><div className="fixed inset-0 z-20" onClick={() => set(false)} /><motion.div initial={{ opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} className="card shadow-pop absolute right-0 mt-2 w-72 p-1.5 z-30">{children(() => set(false))}</motion.div></>}</AnimatePresence></div>
}

export default function Layout({ logout }: { logout: () => void }) {
  const s = useApp(); const go = useNavigate(); const loc = useLocation()
  const [mini, setMini] = useState(false); const [mob, setMob] = useState(false); const [q, setQ] = useState('')
  const syncing = s.accounts?.some(a => a.status === 'syncing')
  useEffect(() => { s.loadAccounts() }, [])
  useEffect(() => { const t = setInterval(s.loadAccounts, syncing ? 2500 : 30000); return () => clearInterval(t) }, [syncing])
  useEffect(() => setMob(false), [loc.pathname])
  const alerts = s.accounts?.filter(a => a.status !== 'connected') ?? []
  const wide = !mini || mob
  const item = 'flex items-center gap-2.5 w-full rounded-lg px-2.5 py-2 text-[13px] hover:bg-canvas text-left'
  return <div className="flex h-screen overflow-hidden">
    {mob && <div className="fixed inset-0 bg-ink/30 z-30 lg:hidden" onClick={() => setMob(false)} />}
    <aside className={`${mob ? 'translate-x-0' : '-translate-x-full'} lg:translate-x-0 fixed lg:static z-40 h-full shrink-0 bg-white border-r border-line flex flex-col transition-all duration-200 ${wide ? 'w-60' : 'w-[68px]'}`}>
      <div className="h-16 flex items-center gap-2.5 px-4 shrink-0"><span className="h-9 w-9 shrink-0 rounded-xl bg-gradient-to-br from-brand-500 to-brand-700 text-white grid place-items-center shadow-card"><I.MailCheck size={18} /></span>{wide && <b className="text-[15px] tracking-tight">MailMind <span className="text-brand-500">AI</span></b>}</div>
      <nav className="flex-1 overflow-y-auto px-3 pb-3">{nav.map(([g, list]) => <div key={g} className="mb-3">{g && wide && <p className="px-2.5 mb-1 mt-2 text-[11px] font-medium text-muted/80">{g}</p>}{list.map(([to, label, Ic]) =>
        <NavLink key={to} to={to} end title={label} className={({ isActive }) => `flex items-center gap-3 rounded-lg h-9 px-3 mb-0.5 text-[13px] font-medium transition ${isActive ? 'bg-brand-50 text-brand-600' : 'text-muted hover:text-ink hover:bg-canvas'}`}><Ic size={17} className="shrink-0" />{wide && label}</NavLink>)}</div>)}</nav>
      <div className="border-t border-line p-3 space-y-1 max-h-52 overflow-y-auto">{s.accounts?.map(a => <button key={a.id} title={`${a.email} — ${a.status}`} onClick={() => s.set({ account: a.id })} className={`flex items-center gap-2 w-full p-1.5 rounded-lg hover:bg-canvas ${s.account === a.id ? 'bg-canvas' : ''}`}><Provider p={a.provider} />{wide && <span className="truncate text-xs flex-1 text-left">{a.email}</span>}<span className={`h-2 w-2 rounded-full shrink-0 ${a.status === 'connected' ? 'bg-emerald-500' : a.status === 'syncing' ? 'bg-amber-400 animate-pulse' : 'bg-rose-500'}`} /></button>)}
        <button onClick={() => setMini(!mini)} className="hidden lg:flex items-center gap-2 text-xs text-muted p-1.5 hover:text-ink"><I.PanelLeft size={16} />{wide && 'Collapse'}</button></div>
    </aside>
    <div className="flex-1 flex flex-col min-w-0">
      <header className="min-h-16 shrink-0 bg-white/90 backdrop-blur border-b border-line flex flex-wrap items-center gap-2 px-4 md:px-6 py-3">
        <button className="icon-btn lg:hidden" aria-label="Open menu" onClick={() => setMob(true)}><I.Menu size={18} /></button>
        <form className="relative flex-1 min-w-[160px] max-w-md" onSubmit={e => { e.preventDefault(); go(`/mail/all?q=${encodeURIComponent(q)}`) }}><I.Search size={15} className="absolute left-3 top-2.5 text-muted" /><input value={q} onChange={e => setQ(e.target.value)} aria-label="Search all email" placeholder="Search sender, subject, keywords…" className="input w-full !pl-9 !bg-canvas" /></form>
        <div className="flex-1" />
        <select aria-label="Account" className="input max-w-[190px]" value={s.account ?? ''} onChange={e => s.set({ account: e.target.value ? +e.target.value : null })}><option value="">All Accounts</option>{s.accounts?.map(a => <option key={a.id} value={a.id}>{a.email}</option>)}</select>
        <select aria-label="Date range" className="input" value={s.range} onChange={e => s.set({ range: e.target.value })}><option value="1">Today</option><option value="7">Last 7 days</option><option value="30">Last 30 days</option><option value="90">Last 90 days</option><option value="all">All time</option><option value="custom">Custom</option></select>
        {s.range === 'custom' && <><input type="date" aria-label="From" className="input" value={s.from} onChange={e => s.set({ from: e.target.value })} /><input type="date" aria-label="To" className="input" value={s.to} onChange={e => s.set({ to: e.target.value })} /></>}
        <Menu label={<span className="icon-btn relative" aria-label="Notifications"><I.Bell size={18} />{alerts.length > 0 && <i className="absolute top-1.5 right-1.5 h-2 w-2 rounded-full bg-rose-500" />}</span>}>{close => alerts.length ? alerts.map(a => <button key={a.id} className={item} onClick={() => { close(); go('/accounts') }}><Provider p={a.provider} /><span className="min-w-0"><b className="block truncate">{a.email}</b><span className="text-xs text-muted">{a.status === 'syncing' ? `Syncing… ${a.progress} messages` : a.error}</span></span></button>) : <p className="p-4 text-center text-muted">You're all caught up</p>}</Menu>
        <Menu label={<Avatar name={s.user?.email ?? '?'} size={34} />}>{close => <><p className="px-2.5 py-2 text-xs text-muted truncate">{s.user?.email}</p><button className={item} onClick={() => { close(); go('/settings') }}><I.Settings size={15} />Settings</button><button className={item} onClick={logout}><I.LogOut size={15} />Sign out</button></>}</Menu>
      </header>
      <main className="flex-1 overflow-y-auto">{s.accounts === null ? <div className="p-8 text-muted">Loading your workspace…</div> : s.accounts.length === 0 && loc.pathname !== '/settings' ? <Onboarding /> : <Outlet />}</main>
    </div><Toasts />
  </div>
}
