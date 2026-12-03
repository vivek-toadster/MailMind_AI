import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { useState } from 'react'
import { Card, Empty, Avatar } from '../components/ui'
import { BarChart3 } from 'lucide-react'

export const COLORS: Record<string, string> = { important: '#e5a00d', lead: '#12a574', promotion: '#e0529c', social: '#2f9ee0', newsletter: '#8b6cf0', personal: '#0f9f9a', general: '#a8adbd' }
const axis = { tickLine: false, axisLine: false, tick: { fontSize: 11, fill: '#6b7085' } }
const tip = <Tooltip contentStyle={{ borderRadius: 10, border: '1px solid #e9eaf0', fontSize: 12, boxShadow: '0 8px 24px -8px #0f122230' }} cursor={{ fill: '#f0f0ff80' }} />
const grid = <CartesianGrid stroke="#eef0f5" vertical={false} />
const Box = ({ ok, h = 250, children }: { ok: boolean; h?: number; children: any }) => ok ? <ResponsiveContainer width="100%" height={h}>{children}</ResponsiveContainer> : <Empty icon={BarChart3} title="Not enough data" text="Nothing to chart for this selection yet." />

export function bucket(series: any[], by: string) {
  const m = new Map<string, any>()
  for (const r of series) { const d = new Date(r.date + 'T00:00'); if (by === 'weekly') d.setDate(d.getDate() - ((d.getDay() + 6) % 7))
    const k = d.toLocaleDateString('en', by === 'monthly' ? { month: 'short', year: '2-digit' } : { month: 'short', day: 'numeric', ...(series.length > 365 ? { year: '2-digit' } : {}) })
    const v = m.get(k) || { name: k }; for (const f in r) if (f !== 'date') v[f] = (v[f] || 0) + r[f]; m.set(k, v) }
  return [...m.values()]
}

export function Activity({ d, className }: { d: any; className?: string }) {
  const [by, set] = useState('daily'); const data = bucket(d.series, by)
  return <Card className={className} title="Email activity" hint="Received vs sent" action={<div className="flex bg-canvas rounded-lg p-0.5">{['daily', 'weekly', 'monthly'].map(x => <button key={x} onClick={() => set(x)} className={`px-2.5 py-1 text-xs capitalize rounded-md ${by === x ? 'bg-white shadow-card font-medium' : 'text-muted'}`}>{x}</button>)}</div>}>
    <Box ok={d.kpis.total > 0} h={280}><AreaChart data={data} margin={{ left: -20 }}><defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#5b5bd6" stopOpacity={.22} /><stop offset="1" stopColor="#5b5bd6" stopOpacity={0} /></linearGradient></defs>{grid}<XAxis dataKey="name" {...axis} minTickGap={28} /><YAxis {...axis} allowDecimals={false} />{tip}<Legend iconType="circle" iconSize={8} wrapperStyle={{ fontSize: 12 }} /><Area type="monotone" name="Received" dataKey="received" stroke="#5b5bd6" strokeWidth={2} fill="url(#g)" /><Area type="monotone" name="Sent" dataKey="sent" stroke="#12a574" strokeWidth={2} fill="transparent" /></AreaChart></Box></Card>
}

export function Donut({ title, data, className }: { title: string; data: { name: string; value: number; color: string }[]; className?: string }) {
  const rows = data.filter(x => x.value > 0); const sum = rows.reduce((a, x) => a + x.value, 0)
  return <Card title={title} className={className}>{sum ? <><div className="relative"><Box ok h={180}><PieChart><Pie data={rows} dataKey="value" innerRadius={60} outerRadius={82} paddingAngle={2} stroke="none">{rows.map(r => <Cell key={r.name} fill={r.color} />)}</Pie>{tip}</PieChart></Box><div className="absolute inset-0 grid place-content-center text-center pointer-events-none"><b className="text-xl">{sum.toLocaleString()}</b><span className="text-[11px] text-muted">emails</span></div></div>
    <ul className="mt-3 space-y-1.5">{rows.map(r => <li key={r.name} className="flex items-center gap-2 text-xs"><i className="h-2 w-2 rounded-full" style={{ background: r.color }} /><span className="capitalize flex-1 truncate">{r.name}</span><b>{r.value}</b><span className="text-muted w-10 text-right">{Math.round(r.value / sum * 100)}%</span></li>)}</ul></> : <Empty title="No data" />}</Card>
}

export function Bars({ title, hint, labels, values, className }: { title: string; hint?: string; labels: string[]; values: number[]; className?: string }) {
  const max = Math.max(0, ...values)
  return <Card title={title} hint={max ? `Busiest: ${labels[values.indexOf(max)]}` : hint} className={className}><Box ok={max > 0} h={210}><BarChart data={labels.map((name, i) => ({ name, Emails: values[i] }))} margin={{ left: -24 }}>{grid}<XAxis dataKey="name" {...axis} /><YAxis {...axis} allowDecimals={false} />{tip}<Bar dataKey="Emails" radius={[5, 5, 0, 0]}>{values.map((v, i) => <Cell key={i} fill={v === max ? '#5b5bd6' : '#d5d5f7'} />)}</Bar></BarChart></Box></Card>
}

export const Trend = ({ title, d, field, color, className }: { title: string; d: any; field: string; color: string; className?: string }) => <Card title={title} hint="Per week" className={className}><Box ok={d.kpis[field] > 0} h={200}><LineChart data={bucket(d.series, 'weekly')} margin={{ left: -24 }}>{grid}<XAxis dataKey="name" {...axis} minTickGap={20} /><YAxis {...axis} allowDecimals={false} />{tip}<Line type="monotone" dataKey={field} name={title} stroke={color} strokeWidth={2} dot={false} /></LineChart></Box></Card>

export function Senders({ d, className }: { d: any; className?: string }) {
  return <Card title="Top senders" hint="Most frequent in this period" className={className}>{d.senders.length ? <ul className="space-y-3">{d.senders.slice(0, 6).map((s: any) => <li key={s.email} className="flex items-center gap-3"><Avatar name={s.name || s.email} size={30} /><div className="flex-1 min-w-0"><div className="flex justify-between gap-2 text-xs"><span className="truncate font-medium" title={s.email}>{s.name || s.email}</span><b>{s.count}</b></div><div className="h-1.5 bg-canvas rounded-full mt-1.5"><div className="h-full rounded-full bg-brand-500" style={{ width: `${s.count / d.senders[0].count * 100}%` }} /></div></div></li>)}</ul> : <Empty title="No senders yet" />}</Card>
}

export const distributions = (d: any) => ({
  read: [{ name: 'Read', value: d.kpis.read, color: '#5b5bd6' }, { name: 'Unread', value: d.kpis.unread, color: '#f0a429' }],
  cats: Object.keys(COLORS).map(k => ({ name: k, value: d.categories[k] || 0, color: COLORS[k] })),
  accounts: d.accounts.map((a: any, i: number) => ({ name: a.email, value: a.count, color: ['#5b5bd6', '#12a574', '#2f9ee0', '#e0529c', '#e5a00d', '#8b6cf0'][i % 6] })),
})
