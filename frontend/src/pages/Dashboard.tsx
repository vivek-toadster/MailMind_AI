import { Link } from 'react-router-dom'
import { motion } from 'framer-motion'
import * as I from 'lucide-react'
import { Area, AreaChart, ResponsiveContainer } from 'recharts'
import { rangeParams, useApp } from '../lib/store'
import { Card, ErrorBox, Page, Skeleton, useFetch } from '../components/ui'
import { Activity, Bars, Donut, Senders, Trend, distributions } from './Charts'
import { InsightList } from './AI'

const KPIS = [['total', 'Total Emails', I.Mails, '#5b5bd6', 'all'], ['read', 'Read', I.MailOpen, '#12a574', 'all'], ['unread', 'Unread', I.Mail, '#f0a429', 'all?unread=1'], ['important', 'Important', I.Flag, '#e5700d', 'important'], ['leads', 'Potential Leads', I.Target, '#0f9f9a', 'leads'], ['promotions', 'Promotions', I.Tag, '#e0529c', 'promotions'], ['social', 'Social', I.Users, '#2f9ee0', 'social'], ['newsletters', 'Newsletters', I.Newspaper, '#8b6cf0', 'newsletters'], ['archived', 'Archived', I.Archive, '#7b8095', 'archived']] as const
const HOURS = Array.from({ length: 24 }, (_, i) => `${i}h`), WEEK = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function Kpi({ k, d, i }: { k: typeof KPIS[number]; d: any; i: number }) {
  const [f, label, Ic, color, to] = k; const v = d.kpis[f], prev = d.previous?.[f]
  const pct = prev ? Math.round((v - prev) / prev * 100) : null
  const spark = d.series.length >= 5 && v > 0
  return <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * .03 }}>
    <Link to={to === 'leads' ? '/leads' : `/mail/${to}`} className="card p-4 block hover:shadow-pop hover:-translate-y-0.5 transition h-full">
      <div className="flex items-center justify-between"><span className="text-xs font-medium text-muted">{label}</span><span className="h-7 w-7 rounded-lg grid place-items-center" style={{ color, background: color + '16' }}><Ic size={15} /></span></div>
      <div className="flex items-end justify-between gap-3 mt-2"><div><b className="text-[26px] leading-none font-semibold tracking-tight tabular-nums">{v.toLocaleString()}</b>
        <p className="text-[11px] mt-2 text-muted flex items-center gap-1">{pct === null ? 'No comparison data' : <><span className={`inline-flex items-center gap-0.5 font-semibold ${pct > 0 ? 'text-emerald-600' : pct < 0 ? 'text-rose-600' : ''}`}>{pct > 0 ? <I.TrendingUp size={12} /> : pct < 0 ? <I.TrendingDown size={12} /> : <I.Minus size={12} />}{Math.abs(pct)}%</span>vs previous</>}</p></div>
        {spark && <div className="hidden sm:block w-24 h-10"><ResponsiveContainer><AreaChart data={d.series}><Area dataKey={f} type="monotone" stroke={color} strokeWidth={1.5} fill={color} fillOpacity={.1} isAnimationActive={false} /></AreaChart></ResponsiveContainer></div>}</div>
    </Link></motion.div>
}

export function useDashboard() {
  const s = useApp()
  return useFetch<any>('/dashboard/overview', { ...rangeParams(s), ...(s.account ? { account: s.account } : {}), tz: -new Date().getTimezoneOffset() })
}

export default function Dashboard() {
  const { data: d, error, reload } = useDashboard(); const account = useApp(s => s.account); const accounts = useApp(s => s.accounts)!
  const syncing = accounts.filter(a => a.status === 'syncing')
  const dist = d && distributions(d)
  return <Page title="Overview" sub={account ? accounts.find(a => a.id === account)?.email : `Across ${accounts.length} connected account${accounts.length > 1 ? 's' : ''}`}>
    {syncing.length > 0 && <div className="card bg-brand-50 border-brand-100 p-3.5 mb-5 flex items-center gap-2.5 text-brand-700"><I.RefreshCw size={16} className="animate-spin" />Syncing {syncing.map(a => `${a.email} (${a.progress})`).join(', ')}</div>}
    {error && <ErrorBox text={error} retry={reload} />}
    {!d ? !error && <div className="grid grid-cols-2 lg:grid-cols-3 gap-4">{KPIS.map(k => <Skeleton key={k[0]} className="h-28" />)}</div> : <div className="space-y-5">
      <div className="grid grid-cols-2 xl:grid-cols-3 gap-3 md:gap-4">{KPIS.map((k, i) => <Kpi key={k[0]} k={k} d={d} i={i} />)}</div>
      <div className="grid xl:grid-cols-3 gap-5"><Activity d={d} className="xl:col-span-2" /><Donut title="Read vs unread" data={dist!.read} /></div>
      <div className="grid md:grid-cols-2 xl:grid-cols-3 gap-5"><Donut title="Category distribution" data={dist!.cats} /><Donut title="By account" data={dist!.accounts} /><Senders d={d} /></div>
      <div className="grid xl:grid-cols-3 gap-5"><Bars title="Busiest days" labels={WEEK} values={d.weekdays} /><Bars className="xl:col-span-2" title="Busiest hours" labels={HOURS} values={d.hours} /></div>
      <div className="grid xl:grid-cols-3 gap-5"><Bars title="Engagement" labels={['Received', 'Sent', 'Unread']} values={[d.received, d.sent, d.kpis.unread]} /><Trend className="xl:col-span-2" title="Promotions" d={d} field="promotions" color="#e0529c" /></div>
      <Card title="AI insights" hint="From your synced and analyzed email (all time)" action={<Link to="/ai" className="btn"><I.Sparkles size={14} />Ask AI</Link>}><InsightList /></Card>
    </div>}
  </Page>
}

export function Analytics() {
  const { data: d, error, reload } = useDashboard()
  const dist = d && distributions(d)
  return <Page title="Analytics" sub="Calculated from synced email records. Change account or date range in the top bar.">
    {error && <ErrorBox text={error} retry={reload} />}
    {!d ? !error && <Skeleton className="h-96" /> : <div className="space-y-5">
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">{[['Received', d.received], ['Sent', d.sent], ['Read ratio', d.kpis.total ? Math.round(d.kpis.read / d.kpis.total * 100) + '%' : '—'], ['Leads found', d.kpis.leads]].map(([l, v]) => <Card key={l as string}><p className="text-xs text-muted">{l}</p><b className="text-2xl font-semibold">{v}</b></Card>)}</div>
      <Activity d={d} />
      <div className="grid md:grid-cols-3 gap-5"><Donut title="Read vs unread" data={dist!.read} /><Donut title="Categories" data={dist!.cats} /><Donut title="Account volume" data={dist!.accounts} /></div>
      <div className="grid lg:grid-cols-2 gap-5"><Trend title="Promotions" d={d} field="promotions" color="#e0529c" /><Trend title="Lead discovery" d={d} field="leads" color="#12a574" /><Bars title="Busiest days" labels={WEEK} values={d.weekdays} /><Senders d={d} /></div>
      <Bars title="Busiest hours" labels={HOURS} values={d.hours} />
    </div>}
  </Page>
}
