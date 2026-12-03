import React, { useEffect, useState } from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { api, errText, useApp } from './lib/store'
import Layout from './components/Layout'
import Login from './pages/Login'
import Dashboard, { Analytics } from './pages/Dashboard'
import MailPage from './pages/Mail'
import AIPage from './pages/AI'
import { Accounts, Leads, Settings } from './pages/Other'
import { ErrorBox } from './components/ui'
import './index.css'

function App() {
  const [token, setToken] = useState(localStorage.getItem('mm_token')); const user = useApp(s => s.user); const [err, setErr] = useState('')
  const load = () => { setErr(''); api.get('/me').then(r => useApp.getState().set({ user: r.data }), e => setErr(errText(e))) }
  useEffect(() => { if (token) load() }, [token])
  if (!token) return <Login done={t => { localStorage.setItem('mm_token', t); setToken(t) }} />
  if (!user) return <div className="p-10 max-w-lg mx-auto">{err ? <ErrorBox text={err} retry={load} /> : 'Loading…'}</div>
  const logout = () => { localStorage.removeItem('mm_token'); location.href = '/' }
  return <Routes><Route element={<Layout logout={logout} />}><Route index element={<Dashboard />} /><Route path="mail/:view" element={<MailPage />} /><Route path="leads" element={<Leads />} /><Route path="analytics" element={<Analytics />} /><Route path="ai" element={<AIPage />} /><Route path="accounts" element={<Accounts />} /><Route path="settings" element={<Settings />} /><Route path="*" element={<Navigate to="/" />} /></Route></Routes>
}
ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode><BrowserRouter><App /></BrowserRouter></React.StrictMode>)
