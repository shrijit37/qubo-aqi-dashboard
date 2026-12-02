import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import AuthGate from './components/AuthGate'
import InteractionHardening from './components/InteractionHardening'
import Layout from './components/Layout'
import PwaUpdate from './components/PwaUpdate'
import Dashboard from './pages/Dashboard'
import Insights from './pages/Insights'
import { AuthProvider } from './hooks/useAuth'
import { LiveProvider } from './hooks/useLive'
import './styles.css'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <AuthGate>
          <LiveProvider>
            <Layout>
              <Routes>
                <Route path="/" element={<Dashboard />} />
                <Route path="/insights" element={<Insights />} />
                <Route path="/login" element={<Navigate to="/" replace />} />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Routes>
            </Layout>
          </LiveProvider>
        </AuthGate>
      </AuthProvider>
      <PwaUpdate />
      <InteractionHardening />
    </BrowserRouter>
  </StrictMode>
)
