"use client";
import React from "react";
import { AgentBadge } from "@/components/ui/AgentBadge";
import { GitBranch, Flame, CheckCircle2, AlertOctagon, Sun, Moon, Maximize2, Minimize2, Coins } from "lucide-react";
import { useTheme } from "@/context/ThemeContext";
import { useFullscreen } from "@/hooks/useFullscreen";
export function Header({ missionState, activeAgent, isPlaying, onToggleTemple, currentUser }) {
    const { theme, toggleTheme } = useTheme();
    const { isFullscreen, toggleFullscreen } = useFullscreen();
    const getStatusBadge = () => {
        switch (missionState.status) {
            case "done":
                return (<span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/60 bg-emerald-950/80 dark:bg-emerald-950/80 px-2.5 py-0.5 font-mono text-[10px] sm:text-[11px] font-bold text-emerald-400 shadow-emeraldGlow whitespace-nowrap">
            <CheckCircle2 className="w-3 h-3 text-emerald-400 shrink-0"/>
            <span>MISSION ACCOMPLISHED</span>
          </span>);
            case "waiting_approval":
                return (<span className="inline-flex items-center gap-1.5 rounded-full border border-rose-500 bg-rose-950/90 px-2.5 py-0.5 font-mono text-[10px] sm:text-[11px] font-bold text-rose-300 animate-pulse shadow-glow whitespace-nowrap">
            <Flame className="w-3 h-3 text-rose-400 shrink-0"/>
            <span>PENDING SIGN-OFF</span>
          </span>);
            case "escalated":
                return (<span className="inline-flex items-center gap-1.5 rounded-full border border-rose-600 bg-rose-950 px-2.5 py-0.5 font-mono text-[10px] sm:text-[11px] font-bold text-rose-300 shadow-glow whitespace-nowrap">
            <AlertOctagon className="w-3 h-3 text-rose-400 shrink-0"/>
            <span>HUMAN ESCALATION</span>
          </span>);
            case "running":
            default:
                return (<span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/50 bg-amber-950/60 px-2.5 py-0.5 font-mono text-[10px] sm:text-[11px] font-bold text-amber-300 shadow-goldGlow/40 whitespace-nowrap">
            <span className="flex h-2 w-2 relative">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-75"></span>
              <span className="relative inline-flex rounded-full h-2 w-2 bg-amber-400"></span>
            </span>
            <span>ENGAGED // ACTIVE</span>
          </span>);
        }
    };
    return (<header className="h-14 flex items-center justify-between px-4 border-b dark:border-zinc-800/80 border-zinc-200 dark:bg-zinc-950/90 bg-white/95 backdrop-blur-md select-none shrink-0 w-full min-w-0 overflow-hidden transition-colors">
      {/* Left Info (Truncted properly to frame) */}
      <div className="flex flex-col min-w-0 flex-1 mr-3">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-xs dark:text-zinc-500 text-zinc-600 font-semibold shrink-0">
            {missionState.missionId}
          </span>
          <span className="dark:text-zinc-600 text-zinc-400 shrink-0">•</span>
          <h1 className="text-xs sm:text-sm font-bold dark:text-zinc-100 text-zinc-900 truncate">
            {missionState.title}
          </h1>
        </div>
        <div className="flex items-center gap-2 mt-0.5 text-[10px] sm:text-[11px] font-mono dark:text-zinc-400 text-zinc-600 min-w-0">
          <span className="flex items-center gap-1 dark:text-zinc-400 text-zinc-600 truncate">
            <GitBranch className="w-3 h-3 text-rose-500 shrink-0"/>
            <span className="truncate">{missionState.branch || "feat/fix-webhook-idempotency"}</span>
          </span>
          <span className="dark:text-zinc-600 text-zinc-400 shrink-0">•</span>
          <span className="shrink-0">Iter #{missionState.iteration}</span>
          {missionState.retryCount > 0 && (<>
              <span className="dark:text-zinc-600 text-zinc-400 shrink-0">•</span>
              <span className="text-rose-500 font-bold shrink-0">
                {missionState.retryCount} retries
              </span>
            </>)}
        </div>
      </div>

      {/* Right Agent & Status indicators */}
      <div className="flex items-center gap-2 shrink-0">
        {currentUser && (<div className="hidden lg:flex items-center gap-1.5 rounded-lg border dark:border-zinc-800 border-zinc-300 dark:bg-zinc-900/60 bg-zinc-100 px-2.5 py-1 text-[11px] font-mono dark:text-zinc-300 text-zinc-700" title={`Account token wallet for ${currentUser.email}`}>
            <Coins className="w-3.5 h-3.5 text-amber-400 shrink-0"/>
            <span>
              {(missionState.budget?.walletBalance ?? currentUser.tokenBalance ?? 0).toLocaleString()} tok
            </span>
            {missionState.budget?.byok && (<span className="rounded bg-emerald-950 border border-emerald-700/60 px-1 text-[9px] text-emerald-300 font-bold">
                BYOK
              </span>)}
          </div>)}
        {missionState.budget && (<div className="hidden md:flex flex-col gap-0.5 rounded-lg border dark:border-zinc-800 border-zinc-300 dark:bg-zinc-900/60 bg-zinc-100 px-2.5 py-1 min-w-[125px] font-mono" title={`FreeBudget: ${missionState.budget.used.toLocaleString()} / ${missionState.budget.total.toLocaleString()} tokens (${missionState.budget.calls}/${missionState.budget.maxCalls} calls)`}>
            <div className="flex items-center justify-between text-[9px] dark:text-zinc-400 text-zinc-600">
              <span>BUDGET</span>
              <span className={missionState.budget.warning ? "text-amber-400 font-bold" : ""}>
                {missionState.budget.calls}/{missionState.budget.maxCalls}
              </span>
            </div>
            <div className="w-full h-1 rounded-full dark:bg-zinc-800 bg-zinc-300 overflow-hidden">
              <div className={`h-full transition-all duration-300 ${missionState.budget.warning ? "bg-amber-500" : "bg-emerald-500"}`} style={{
                width: `${missionState.budget.total > 0
                    ? Math.min(100, (missionState.budget.used / missionState.budget.total) * 100)
                    : 0}%`,
            }}/>
            </div>
          </div>)}
        {/* Light / Dark Mode Toggle */}
        <button onClick={toggleTheme} className="flex items-center gap-1.5 rounded-lg border dark:border-zinc-800 border-zinc-300 dark:bg-zinc-900/60 bg-zinc-100 hover:bg-zinc-200 dark:hover:bg-zinc-800/80 px-2.5 py-1 text-xs font-mono dark:text-zinc-300 text-zinc-700 transition-colors shadow-sm shrink-0 cursor-pointer" title={`Switch to ${theme === "dark" ? "Light" : "Dark"} Mode`}>
          {theme === "dark" ? (<>
              <Sun className="w-3.5 h-3.5 text-amber-400"/>
              <span className="hidden md:inline text-[11px]">Light</span>
            </>) : (<>
              <Moon className="w-3.5 h-3.5 text-indigo-600"/>
              <span className="hidden md:inline text-[11px]">Dark</span>
            </>)}
        </button>

        {/* Fullscreen Toggle */}
        <button onClick={toggleFullscreen} className="flex items-center gap-1.5 rounded-lg border dark:border-zinc-800 border-zinc-300 dark:bg-zinc-900/60 bg-zinc-100 hover:bg-zinc-200 dark:hover:bg-zinc-800/80 px-2.5 py-1 text-xs font-mono dark:text-zinc-300 text-zinc-700 transition-colors shadow-sm shrink-0 cursor-pointer" title={isFullscreen ? "Exit Fullscreen (F)" : "Enter Fullscreen (F)"}>
          {isFullscreen ? (<>
              <Minimize2 className="w-3.5 h-3.5 text-rose-400"/>
              <span className="hidden md:inline text-[11px]">Exit Full</span>
            </>) : (<>
              <Maximize2 className="w-3.5 h-3.5 text-amber-400"/>
              <span className="hidden md:inline text-[11px]">Full Screen</span>
            </>)}
        </button>

        {onToggleTemple && (<button onClick={onToggleTemple} className="flex items-center gap-1.5 rounded-lg border border-amber-600/40 bg-amber-950/40 hover:bg-amber-900/60 px-2 py-1 text-xs font-mono text-amber-300 transition-colors shadow-goldGlow/30 shrink-0" title="Return to Kyoto Temple 3D Sanctuary">
            <span>⛩️</span>
            <span className="hidden xl:inline">Temple Dojo</span>
          </button>)}
        {activeAgent && (<div className="hidden 2xl:flex items-center gap-1.5 font-mono text-xs shrink-0">
            <span className="dark:text-zinc-500 text-zinc-500 text-[11px]">Active:</span>
            <AgentBadge agent={activeAgent} size="sm" isActive={isPlaying}/>
          </div>)}
        <div className="shrink-0">{getStatusBadge()}</div>
      </div>
    </header>);
}
