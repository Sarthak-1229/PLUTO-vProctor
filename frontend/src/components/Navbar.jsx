import React, { useEffect, useState } from 'react'
import {
  Menu,
  X,
  ShieldCheck,
  Sliders,
  History,
  CheckCircle2,
  User,
  FileText,
  Compass,
  Shield,
  LogOut,
  LogIn,
  Video,
  TrendingUp,
  Briefcase,
  Lock,
} from 'lucide-react'
import plutoLogo from '../assets/logo.png'

export function Navbar({
  steps = [],
  currentStep,
  onStepClick,
  activePreset,
  onOpenSettings,
  onOpenDashboard,
  currentUser,
  authEnabled,
  currentPath = '/',
  onNavigate,
  onLogout,
  onboardingLocked = false,
}) {
  const [drawerOpen, setDrawerOpen] = useState(false)
  const currentIdx = Math.max(0, steps.findIndex((s) => s.id === currentStep))
  const currentStepObj = steps[currentIdx]
  const isAdmin = currentUser?.role === 'admin' || currentUser?.role === 'super_admin'
  const showSettingsTrigger = !authEnabled || isAdmin

  useEffect(() => {
    if (!drawerOpen) return undefined
    const onKeyDown = (e) => {
      if (e.key === 'Escape') setDrawerOpen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [drawerOpen])

  const go = (path) => {
    setDrawerOpen(false)
    if (onNavigate) onNavigate(path)
  }

  const navItems = currentUser
    ? [
        { path: '/', label: 'Mock Interview Studio', icon: Briefcase, locked: onboardingLocked },
        { path: '/rooms/join', label: 'Join Room', icon: Video, locked: onboardingLocked },
        { path: '/profile', label: 'Profile', icon: User, locked: false, highlight: onboardingLocked },
        { path: '/resumes', label: 'Resumes', icon: FileText, locked: onboardingLocked },
        { path: '/recommendations', label: 'Jobs', icon: Compass, locked: onboardingLocked },
        { path: '/roadmap', label: 'Roadmap', icon: TrendingUp, locked: onboardingLocked },
        ...(isAdmin ? [{ path: '/admin', label: 'Admin Console', icon: Shield, locked: false, adminTone: true }] : []),
      ]
    : [
        { path: '/', label: 'Mock Interview Studio', icon: Briefcase, locked: false },
      ]

  return (
    <>
      <header className="border-b-[3px] border-black bg-white sticky top-0 z-40 shadow-[0_4px_0_0_#000]">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between gap-3">
          {/* Left: Hamburger toggle + Brand */}
          <div className="flex items-center space-x-3 shrink-0">
            <button
              type="button"
              onClick={() => setDrawerOpen((o) => !o)}
              aria-label={drawerOpen ? 'Close navigation menu' : 'Open navigation menu'}
              aria-expanded={drawerOpen}
              aria-controls="pluto-side-drawer"
              data-testid="nav-drawer-toggle"
              className="p-2 rounded-xl bg-[#FFE600] hover:bg-[#ffdf00] border-2 border-black text-black shadow-[2px_2px_0px_0px_#000] active:translate-y-0.5 transition-all"
            >
              {drawerOpen ? <X className="w-5 h-5 stroke-[2.5]" /> : <Menu className="w-5 h-5 stroke-[2.5]" />}
            </button>

            <div
              className="flex items-center space-x-2.5 cursor-pointer"
              onClick={() => {
                setDrawerOpen(false)
                if (onboardingLocked) {
                  if (onNavigate) onNavigate('/profile?onboarding=1')
                  return
                }
                if (onNavigate) onNavigate('/')
                if (onStepClick) onStepClick('select')
              }}
            >
              <div className="w-10 h-10 border-2 border-black rounded-xl overflow-hidden bg-[#FFE600] flex items-center justify-center shadow-[2px_2px_0px_0px_#000] rotate-[-2deg]">
                <img src={plutoLogo} alt="PLUTO" className="w-8 h-8 object-contain" />
              </div>
              <div className="hidden sm:block">
                <div className="flex items-center space-x-1.5">
                  <span className="font-black text-lg text-black tracking-tight leading-none">PLUTO</span>
                  <span className="px-1.5 py-0.5 rounded bg-[#67E8F9] text-black border border-black text-[10px] font-black uppercase shadow-[1px_1px_0px_0px_#000]">
                    vProctor
                  </span>
                </div>
                <p className="text-[10px] font-bold text-slate-500 uppercase tracking-wider">
                  AI Video Interview &amp; Proctoring
                </p>
              </div>
            </div>
          </div>

          {/* Right: Compact active step pill only (never overflows header!) */}
          <div className="flex items-center space-x-2 shrink-0">
            {currentPath === '/' && currentStepObj && (
              <div
                data-testid="compact-step-pill"
                className="px-3 py-1.5 rounded-xl bg-[#FFE600] border-2 border-black font-mono text-xs font-black uppercase text-black shadow-[2px_2px_0px_0px_#000] flex items-center space-x-1.5"
              >
                <span>Step {currentIdx + 1}/{steps.length}:</span>
                <span className="hidden md:inline">
                  {currentStepObj.label.split('. ')[1] || currentStepObj.label}
                </span>
              </div>
            )}

            {onboardingLocked && (
              <button
                type="button"
                onClick={() => go('/profile?onboarding=1')}
                className="px-3 py-1.5 rounded-xl bg-[#FEF9C3] border-2 border-black text-[11px] font-black uppercase text-black shadow-[2px_2px_0px_0px_#000]"
              >
                Complete Profile
              </button>
            )}

            {!currentUser && onNavigate && (
              <button
                type="button"
                onClick={() => go('/login')}
                className="px-3 py-1.5 rounded-xl bg-[#FFE600] border-2 border-black text-xs font-black uppercase flex items-center space-x-1 shadow-[2px_2px_0px_0px_#000]"
              >
                <LogIn className="w-3.5 h-3.5" />
                <span>Sign In</span>
              </button>
            )}
          </div>
        </div>
      </header>

      {/* Backdrop overlay when left drawer is open */}
      {drawerOpen && (
        <div
          className="fixed inset-0 z-50 bg-black/50 backdrop-blur-[1px]"
          onClick={() => setDrawerOpen(false)}
          aria-hidden="true"
        />
      )}

      {/* Left Slide-Out Navigation Drawer */}
      <aside
        id="pluto-side-drawer"
        aria-label="Main navigation"
        aria-hidden={!drawerOpen}
        className={`fixed top-0 left-0 bottom-0 z-50 w-80 max-w-[85vw] bg-[#F4F0EA] border-r-[3px] border-black shadow-[6px_0_0_0_#000] flex flex-col transition-transform duration-200 ease-out ${
          drawerOpen ? 'translate-x-0' : '-translate-x-full pointer-events-none'
        }`}
      >
        {/* Drawer Header */}
        <div className="h-16 px-4 bg-[#FFE600] border-b-[3px] border-black flex items-center justify-between shrink-0">
          <div className="flex items-center space-x-2">
            <div className="w-9 h-9 border-2 border-black rounded-lg overflow-hidden bg-white flex items-center justify-center shadow-[2px_2px_0px_0px_#000]">
              <img src={plutoLogo} alt="PLUTO" className="w-7 h-7 object-contain" />
            </div>
            <div>
              <div className="font-black text-base text-black leading-none">PLUTO vProctor</div>
              <div className="text-[10px] font-black uppercase text-black/70">Navigation</div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setDrawerOpen(false)}
            aria-label="Close navigation menu"
            className="p-1.5 rounded-lg bg-white hover:bg-[#FECDD3] border-2 border-black"
          >
            <X className="w-4 h-4 stroke-[2.5]" />
          </button>
        </div>

        {/* Drawer Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-5">
          {/* User Identity Card */}
          {currentUser && (
            <div className="p-3 bg-white border-2 border-black rounded-xl shadow-[3px_3px_0px_0px_#000] space-y-1">
              <div className="text-xs font-black text-black truncate">{currentUser.full_name || currentUser.email}</div>
              <div className="text-[11px] font-bold text-slate-600 truncate">{currentUser.email}</div>
              <div className="flex items-center gap-1.5 pt-1">
                <span className="px-2 py-0.5 rounded bg-[#67E8F9] border border-black text-[10px] font-black uppercase">
                  {currentUser.role}
                </span>
                {onboardingLocked && (
                  <span className="px-2 py-0.5 rounded bg-[#FEF08A] border border-black text-[10px] font-black uppercase">
                    Setup Required
                  </span>
                )}
              </div>
            </div>
          )}

          {/* Main Navigation Links */}
          <nav className="space-y-2">
            <div className="text-[10px] font-black uppercase tracking-wider text-slate-600 px-1">Pages</div>
            {navItems.map((item) => {
              const Icon = item.icon
              const isActive =
                item.path === '/'
                  ? currentPath === '/'
                  : currentPath === item.path || currentPath.startsWith(`${item.path}/`)
              return (
                <button
                  key={item.path}
                  type="button"
                  onClick={() => go(item.locked ? '/profile?onboarding=1' : item.path)}
                  className={`w-full px-3 py-2.5 rounded-xl border-2 border-black text-xs font-black uppercase flex items-center justify-between transition-all ${
                    isActive
                      ? item.adminTone
                        ? 'bg-[#FECDD3] shadow-[3px_3px_0px_0px_#000]'
                        : 'bg-[#FFE600] shadow-[3px_3px_0px_0px_#000]'
                      : item.highlight
                      ? 'bg-[#FEF9C3] hover:bg-[#FFE600] shadow-[2px_2px_0px_0px_#000]'
                      : 'bg-white hover:bg-[#FFE600] shadow-[2px_2px_0px_0px_#000]'
                  } ${item.locked ? 'opacity-70' : ''}`}
                >
                  <span className="flex items-center space-x-2.5">
                    <Icon className="w-4 h-4 stroke-[2.5] shrink-0" />
                    <span>{item.label}</span>
                  </span>
                  {item.locked && <Lock className="w-3.5 h-3.5 shrink-0" />}
                </button>
              )
            })}
          </nav>

          {/* Compact Vertical Step Progress when in Mock Interview Studio */}
          {currentPath === '/' && steps.length > 0 && (
            <div className="space-y-2 pt-2 border-t-2 border-black/15">
              <div className="text-[10px] font-black uppercase tracking-wider text-slate-600 px-1">
                Interview Steps
              </div>
              <div className="space-y-1.5 font-mono">
                {steps.map((s, idx) => {
                  const isCompleted = idx < currentIdx
                  const isCurrent = s.id === currentStep
                  return (
                    <div
                      key={s.id}
                      className={`px-2.5 py-1.5 rounded-lg border-2 border-black text-[11px] font-bold flex items-center space-x-2 ${
                        isCurrent
                          ? 'bg-[#FFE600] text-black font-black shadow-[2px_2px_0px_0px_#000]'
                          : isCompleted
                          ? 'bg-[#DCFCE7] text-black'
                          : 'bg-white/70 text-slate-500 border-dashed'
                      }`}
                    >
                      {isCompleted ? (
                        <CheckCircle2 className="w-3.5 h-3.5 text-black stroke-[3] shrink-0" />
                      ) : (
                        <span className="w-4 text-center shrink-0">{idx + 1}.</span>
                      )}
                      <span className="uppercase truncate">{s.label.split('. ')[1] || s.label}</span>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {/* Utilities */}
          <div className="space-y-2 pt-2 border-t-2 border-black/15">
            <div className="text-[10px] font-black uppercase tracking-wider text-slate-600 px-1">Tools</div>
            <button
              type="button"
              onClick={() => {
                setDrawerOpen(false)
                if (onOpenDashboard) onOpenDashboard()
              }}
              className="w-full px-3 py-2 rounded-xl bg-white hover:bg-[#FFE600] border-2 border-black text-xs font-black uppercase flex items-center space-x-2.5 shadow-[2px_2px_0px_0px_#000]"
            >
              <History className="w-4 h-4 stroke-[2.5]" />
              <span>History</span>
            </button>

            {showSettingsTrigger && (
              <button
                type="button"
                onClick={() => {
                  setDrawerOpen(false)
                  if (onOpenSettings) onOpenSettings()
                }}
                className="w-full px-3 py-2 rounded-xl bg-white hover:bg-[#FFE600] border-2 border-black text-xs font-black uppercase flex items-center justify-between shadow-[2px_2px_0px_0px_#000]"
              >
                <span className="flex items-center space-x-2.5">
                  <Sliders className="w-4 h-4 stroke-[2.5]" />
                  <span>Settings</span>
                </span>
                <span className="inline-flex items-center space-x-1 px-1.5 py-0.5 rounded bg-[#F4F0EA] border border-black text-[10px] font-black uppercase">
                  <ShieldCheck className="w-3 h-3" />
                  <span>{activePreset}</span>
                </span>
              </button>
            )}
          </div>
        </div>

        {/* Drawer Footer: Auth Action */}
        <div className="p-4 border-t-[3px] border-black bg-white shrink-0">
          {currentUser ? (
            <button
              type="button"
              onClick={() => {
                setDrawerOpen(false)
                if (onLogout) onLogout()
              }}
              className="w-full px-4 py-2.5 rounded-xl bg-[#FEE2E2] hover:bg-[#FECACA] border-2 border-black text-xs font-black uppercase flex items-center justify-center space-x-2 shadow-[3px_3px_0px_0px_#000]"
            >
              <LogOut className="w-4 h-4 stroke-[2.5]" />
              <span>Sign Out</span>
            </button>
          ) : (
            onNavigate && (
              <button
                type="button"
                onClick={() => go('/login')}
                className="w-full px-4 py-2.5 rounded-xl bg-[#FFE600] hover:bg-[#ffdf00] border-2 border-black text-xs font-black uppercase flex items-center justify-center space-x-2 shadow-[3px_3px_0px_0px_#000]"
              >
                <LogIn className="w-4 h-4 stroke-[2.5]" />
                <span>Sign In</span>
              </button>
            )
          )}
        </div>
      </aside>
    </>
  )
}
