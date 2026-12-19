"use client";
import React, { useState, useEffect, useCallback } from "react";
import { Play, Pause, RotateCcw, StepForward, Plus, CheckCircle2, AlertOctagon, Settings, Flame, Radio, X, KeyRound, LogOut, Coins } from "lucide-react";
import { authStorage } from "@/lib/auth-storage";
const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const REPLAY_MISSIONS = [
    {
        id: "mission_001",
        title: "Fix Stripe Webhook Idempotency & Auth Leak",
        status: "active",
        repo: "billing-service",
        time: "Just now",
    },
    {
        id: "mission_002",
        title: "Migrate Session Auth to WebAuthn Passkeys",
        status: "completed",
        repo: "identity-gateway",
        time: "2h ago",
    },
    {
        id: "mission_003",
        title: "Resolve Redis Memory OOM in Pipeline",
        status: "escalated",
        repo: "event-streamer",
        time: "Yesterday",
    },
];
function formatRelativeTime(iso) {
    const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diffSec < 60)
        return "Just now";
    if (diffSec < 3600)
        return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400)
        return `${Math.floor(diffSec / 3600)}h ago`;
    return `${Math.floor(diffSec / 86400)}d ago`;
}
export function Sidebar({ currentMissionId, onSelectMission, isPlaying, speed, isFinished, eventsCount, totalEventsCount, sourceType, onPlay, onPause, onRestart, onStep, onSetSpeed, currentUser, onSignOut, }) {
    const [showSettings, setShowSettings] = useState(false);
    const [sseMissions, setSseMissions] = useState([]);
    const [showNewForm, setShowNewForm] = useState(false);
    const [newTitle, setNewTitle] = useState("");
    const [newObjective, setNewObjective] = useState("");
    const [newRepoUrl, setNewRepoUrl] = useState("");
    const [llmProvider, setLlmProvider] = useState("gemini");
    const [showByok, setShowByok] = useState(false);
    const [byokKey, setByokKey] = useState("");
    const [byokModel, setByokModel] = useState("");
    const [githubToken, setGithubToken] = useState("");
    const [createError, setCreateError] = useState("");
    const [creating, setCreating] = useState(false);
    const fetchSseMissions = useCallback(async () => {
        if (sourceType !== "sse")
            return;
        const token = authStorage.getAccessToken();
        if (!token)
            return;
        try {
            const res = await fetch(`${API_URL}/missions`, {
                headers: { Authorization: `Bearer ${token}` },
            });
            if (!res.ok)
                return;
            const rows = await res.json();
            setSseMissions(rows.map((r) => ({
                id: r.id,
                title: r.title,
                status: r.status,
                repo: r.repo,
                time: formatRelativeTime(r.created_at),
            })));
        }
        catch (err) {
            console.warn("[Sidebar] Failed to load missions:", err);
        }
    }, [sourceType]);
    useEffect(() => {
        fetchSseMissions();
    }, [fetchSseMissions, currentMissionId, isFinished, currentUser]);
    const missions = sourceType === "sse" ? sseMissions : REPLAY_MISSIONS;
    const handleCreateMission = async (e) => {
        e.preventDefault();
        if (!newTitle.trim() || !newObjective.trim() || creating)
            return;
        setCreateError("");
        setCreating(true);
        try {
            const token = authStorage.getAccessToken();
            authStorage.setByokConfig({
                provider: llmProvider,
                apiKey: byokKey,
                model: byokModel,
            });
            const headers = {
                "Content-Type": "application/json",
                "X-LLM-Provider": llmProvider,
                ...(token ? { Authorization: `Bearer ${token}` } : {}),
            };
            if (byokKey.trim()) {
                headers["X-LLM-Api-Key"] = byokKey.trim();
            }
            if (byokModel.trim()) {
                headers["X-LLM-Model"] = byokModel.trim();
            }
            if (githubToken.trim()) {
                headers["X-GitHub-Token"] = githubToken.trim();
            }
            const res = await fetch(`${API_URL}/missions`, {
                method: "POST",
                headers,
                body: JSON.stringify({
                    title: newTitle.trim(),
                    objective: newObjective.trim(),
                    ...(newRepoUrl.trim() ? { repoUrl: newRepoUrl.trim() } : {}),
                }),
            });
            if (!res.ok) {
                const errData = await res.json().catch(() => ({}));
                setCreateError(errData.detail || "Failed to start mission");
                return;
            }
            const created = await res.json();
            setNewTitle("");
            setNewObjective("");
            setNewRepoUrl("");
            setShowNewForm(false);
            await fetchSseMissions();
            onSelectMission(created.id);
        }
        catch (err) {
            console.warn("[Sidebar] Failed to create mission:", err);
            setCreateError("Network error while creating mission");
        }
        finally {
            setCreating(false);
        }
    };
    return (<aside className="h-full flex flex-col justify-between dark:bg-zinc-950 bg-white border-r dark:border-zinc-800/80 border-zinc-200 w-72 shrink-0 font-mono text-xs select-none transition-colors">
      {/* Top Header & Brand */}
      <div>
        <div className="h-14 flex items-center justify-between px-4 border-b dark:border-zinc-800/80 border-zinc-200 dark:bg-zinc-900/40 bg-zinc-50 shrink-0">
          <div className="flex items-center gap-2.5">
            <div className="w-7 h-7 rounded-lg bg-gradient-to-br from-rose-600 via-rose-700 to-amber-600 flex items-center justify-center text-white font-bold shadow-glow text-sm">
              ⚔
            </div>
            <div>
              <div className="text-sm font-bold tracking-wider dark:text-zinc-100 text-zinc-900 flex items-center gap-1.5">
                DEVPILOT
                <span className="text-[9px] font-semibold text-rose-500 uppercase tracking-widest px-1 py-0.2 rounded dark:bg-rose-950 bg-rose-100 dark:border-rose-900/60 border-rose-300">
                  OPS
                </span>
              </div>
              <div className="text-[10px] dark:text-zinc-500 text-zinc-600 tracking-tight">
                Autonomous AI Engineering
              </div>
            </div>
          </div>
        </div>

        {/* New Mission Button */}
        <div className="p-3 space-y-2">
          <button onClick={() => {
            if (sourceType === "sse") {
                setShowNewForm((prev) => !prev);
            }
            else {
                onRestart();
            }
        }} className="w-full flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-rose-600 to-rose-700 hover:from-rose-500 hover:to-rose-600 text-white font-semibold py-2 px-3 text-xs shadow-glow transition-all active:scale-[0.98]">
            <Plus className="w-4 h-4"/>
            <span>+ New Mission</span>
          </button>

          {sourceType === "sse" && showNewForm && (<form onSubmit={handleCreateMission} className="rounded-xl border dark:border-zinc-800 border-zinc-200 dark:bg-zinc-900/90 bg-zinc-50 p-2.5 space-y-2">
              <div className="flex items-center justify-between text-[10px] font-bold uppercase tracking-wider dark:text-zinc-400 text-zinc-600">
                <span>Launch Mission</span>
                <button type="button" onClick={() => setShowNewForm(false)} className="text-zinc-500 hover:text-zinc-300">
                  <X className="w-3.5 h-3.5"/>
                </button>
              </div>
              <input type="text" value={newTitle} onChange={(e) => setNewTitle(e.target.value)} placeholder="Mission title" className="w-full rounded-lg border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-950 bg-white px-2.5 py-1.5 text-[11px] dark:text-zinc-100 text-zinc-900 placeholder-zinc-500 focus:border-rose-500 focus:outline-none" required/>
              <input type="text" value={newRepoUrl} onChange={(e) => setNewRepoUrl(e.target.value)} placeholder="GitHub URL or local path (optional)" className="w-full rounded-lg border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-950 bg-white px-2.5 py-1.5 text-[11px] dark:text-zinc-100 text-zinc-900 placeholder-zinc-500 focus:border-rose-500 focus:outline-none"/>
              <textarea value={newObjective} onChange={(e) => setNewObjective(e.target.value)} placeholder="Describe objective..." rows={2} className="w-full rounded-lg border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-950 bg-white px-2.5 py-1.5 text-[11px] dark:text-zinc-100 text-zinc-900 placeholder-zinc-500 focus:border-rose-500 focus:outline-none resize-none" required/>
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10px] dark:text-zinc-400 text-zinc-600">Provider:</span>
                <select value={llmProvider} onChange={(e) => setLlmProvider(e.target.value)} className="flex-1 rounded-lg border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-950 bg-white px-2 py-1 text-[11px] dark:text-zinc-100 text-zinc-900 focus:border-rose-500 focus:outline-none">
                  <option value="gemini">Gemini</option>
                  <option value="groq">Groq</option>
                </select>
                <button type="button" onClick={() => setShowByok((p) => !p)} className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[10px] transition-colors ${showByok || byokKey || githubToken ? "border-emerald-600/60 bg-emerald-950/40 text-emerald-300" : "dark:border-zinc-700 border-zinc-300 text-zinc-400 hover:text-zinc-200"}`} title="Optional personal LLM key or GitHub token (held in memory only)">
                  <KeyRound className="w-3 h-3"/>
                  <span>Keys</span>
                </button>
              </div>
              {showByok && (<div className="space-y-1.5 rounded-lg border dark:border-zinc-800 border-zinc-300 dark:bg-zinc-950/80 bg-white p-2">
                  <input type="password" value={byokKey} onChange={(e) => setByokKey(e.target.value)} placeholder={`Optional ${llmProvider.toUpperCase()} API key`} className="w-full rounded border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-900 bg-white px-2 py-1 text-[10px] dark:text-zinc-100 text-zinc-900 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"/>
                  <input type="text" value={byokModel} onChange={(e) => setByokModel(e.target.value)} placeholder="Optional model override" className="w-full rounded border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-900 bg-white px-2 py-1 text-[10px] dark:text-zinc-100 text-zinc-900 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"/>
                  <input type="password" value={githubToken} onChange={(e) => setGithubToken(e.target.value)} placeholder="Optional GitHub PAT (push/PR after approval)" className="w-full rounded border dark:border-zinc-700 border-zinc-300 dark:bg-zinc-900 bg-white px-2 py-1 text-[10px] dark:text-zinc-100 text-zinc-900 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"/>
                </div>)}
              {createError && (<div className="text-[10px] text-rose-400 bg-rose-950/40 border border-rose-800/60 rounded px-2 py-1">
                  {createError}
                </div>)}
              <button type="submit" disabled={creating || !newTitle.trim() || !newObjective.trim()} className="w-full rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 py-1.5 text-[11px] font-semibold text-white transition-colors">
                {creating ? "Starting..." : "Start Mission"}
              </button>
            </form>)}
        </div>

        {/* Replay Playback Controller Card */}
        <div className="mx-3 mb-4 rounded-xl border dark:border-zinc-800 border-zinc-200 dark:bg-zinc-900/60 bg-zinc-50 p-3 space-y-2.5 shadow-sm">
          <div className="flex items-center justify-between text-[11px] dark:text-zinc-400 text-zinc-600 font-semibold border-b dark:border-zinc-800/80 border-zinc-200 pb-1.5">
            <span className="flex items-center gap-1.5 dark:text-zinc-200 text-zinc-800">
              <Flame className="w-3.5 h-3.5 text-rose-500"/>
              Event Stream Control
            </span>
            <span className="text-[10px] dark:text-zinc-500 text-zinc-600 font-mono">
              {sourceType === "sse"
            ? `${eventsCount} events`
            : `${eventsCount}/${totalEventsCount || 22}`}
            </span>
          </div>

          {/* Progress Bar */}
          <div className="w-full dark:bg-zinc-800 bg-zinc-200 rounded-full h-1.5 overflow-hidden">
            <div className={`bg-gradient-to-r from-rose-500 to-amber-500 h-1.5 transition-all duration-300 ${sourceType === "sse" && !isFinished ? "animate-pulse" : ""}`} style={{
            width: sourceType === "sse"
                ? isFinished
                    ? "100%"
                    : eventsCount > 0
                        ? "65%"
                        : "15%"
                : `${totalEventsCount > 0
                    ? Math.min(100, (eventsCount / totalEventsCount) * 100)
                    : 0}%`,
        }}/>
          </div>

          {/* Controls: Play/Pause, Step, Restart (Replay) or Live Status (SSE) */}
          {sourceType === "sse" ? (<div className="flex items-center justify-between pt-1 text-[10px] dark:text-zinc-400 text-zinc-600">
              <span className="flex items-center gap-1.5">
                <span className={`h-2 w-2 rounded-full ${isFinished ? "bg-emerald-500" : "bg-rose-500 animate-pulse"}`}/>
                <span>{isFinished ? "Stream Complete" : "Live SSE Connected"}</span>
              </span>
              <span className="text-zinc-500">{currentMissionId}</span>
            </div>) : (<>
              <div className="flex items-center justify-between pt-1">
                <div className="flex items-center gap-1.5">
                  {isPlaying ? (<button onClick={onPause} className="flex items-center gap-1 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 px-2.5 py-1 text-xs transition-colors" title="Pause stream">
                      <Pause className="w-3.5 h-3.5 text-amber-400 fill-amber-400"/>
                      <span>Pause</span>
                    </button>) : (<button onClick={onPlay} className="flex items-center gap-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white px-2.5 py-1 text-xs font-semibold shadow-emeraldGlow transition-colors" title="Play stream">
                      <Play className="w-3.5 h-3.5 fill-current"/>
                      <span>{isFinished ? "Replay" : "Stream"}</span>
                    </button>)}

                  <button onClick={onStep} disabled={isPlaying || isFinished} className="flex items-center gap-1 rounded-lg bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 text-zinc-300 px-2 py-1 text-xs transition-colors" title="Advance single event">
                    <StepForward className="w-3.5 h-3.5"/>
                    <span>Step</span>
                  </button>
                </div>

                <button onClick={onRestart} className="p-1 rounded-lg hover:bg-zinc-800 text-zinc-400 hover:text-zinc-200 transition-colors" title="Reset stream">
                  <RotateCcw className="w-3.5 h-3.5"/>
                </button>
              </div>

              {/* Speed Selector (1x, 2x, 5x) */}
              <div className="flex items-center justify-between pt-1 border-t border-zinc-800/80 text-[10px]">
                <span className="text-zinc-500">Speed multiplier:</span>
                <div className="flex items-center gap-1 bg-zinc-950 rounded-lg p-0.5 border border-zinc-800">
                  {[1, 2, 5].map((s) => (<button key={s} onClick={() => onSetSpeed(s)} className={`px-2 py-0.5 rounded font-bold transition-all ${speed === s
                    ? "bg-rose-600 text-white shadow-glow"
                    : "text-zinc-400 hover:text-zinc-200"}`}>
                      {s}x
                    </button>))}
                </div>
              </div>
            </>)}
        </div>

        {/* Missions Navigation List */}
        <div className="px-3 space-y-1">
          <div className="text-[10px] uppercase font-bold tracking-wider dark:text-zinc-500 text-zinc-600 px-2 py-1">
            Past Missions
          </div>
          {missions.map((m) => {
            const isSelected = currentMissionId === m.id;
            return (<div key={m.id} onClick={() => onSelectMission(m.id)} className={`group flex flex-col gap-1 p-2.5 rounded-xl cursor-pointer transition-all border ${isSelected
                    ? "dark:bg-zinc-900 bg-zinc-100 dark:border-zinc-700/80 border-zinc-300 dark:text-zinc-100 text-zinc-900 shadow-sm"
                    : "bg-transparent border-transparent hover:bg-zinc-100 dark:hover:bg-zinc-900/50 dark:text-zinc-400 text-zinc-600 hover:text-zinc-900 dark:hover:text-zinc-200"}`}>
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-mono dark:text-zinc-500 text-zinc-600 group-hover:text-zinc-800 dark:group-hover:text-zinc-400">
                    {m.id}
                  </span>
                  <div className="flex items-center gap-1.5">
                    {m.status === "active" && (<span className="flex h-2 w-2 relative">
                        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-rose-400 opacity-75"></span>
                        <span className="relative inline-flex rounded-full h-2 w-2 bg-rose-500"></span>
                      </span>)}
                    {m.status === "completed" && (<CheckCircle2 className="w-3.5 h-3.5 text-emerald-500"/>)}
                    {m.status === "escalated" && (<AlertOctagon className="w-3.5 h-3.5 text-rose-500"/>)}
                    <span className="text-[10px] dark:text-zinc-500 text-zinc-600">{m.time}</span>
                  </div>
                </div>
                <div className="text-xs font-semibold truncate leading-tight">
                  {m.title}
                </div>
                <div className="text-[10px] dark:text-zinc-500 text-zinc-600">{m.repo}</div>
              </div>);
        })}
        </div>
      </div>

      {/* Bottom Settings & Status Bar */}
      <div className="border-t dark:border-zinc-800/80 border-zinc-200 dark:bg-zinc-900/60 bg-zinc-50 p-3 space-y-2">
        {currentUser && sourceType === "sse" && (<div className="flex items-center justify-between rounded-lg border dark:border-zinc-800 border-zinc-200 dark:bg-zinc-950/70 bg-white px-2.5 py-1.5 text-[10px]">
            <div className="min-w-0">
              <div className="font-semibold dark:text-zinc-200 text-zinc-800 truncate">{currentUser.name}</div>
              <div className="flex items-center gap-1 text-amber-400">
                <Coins className="w-3 h-3 shrink-0"/>
                <span>{(currentUser.tokenBalance ?? 0).toLocaleString()} tok</span>
              </div>
            </div>
            {onSignOut && (<button type="button" onClick={onSignOut} className="p-1 rounded hover:bg-zinc-200 dark:hover:bg-zinc-800 text-zinc-500 hover:text-rose-400 transition-colors" title="Sign out">
                <LogOut className="w-3.5 h-3.5"/>
              </button>)}
          </div>)}
        <div className="flex items-center justify-between text-[11px] dark:text-zinc-400 text-zinc-600">
          <div className="flex items-center gap-1.5">
            <Radio className={`w-3.5 h-3.5 ${sourceType === "replay" ? "text-amber-500" : "text-emerald-500"}`}/>
            <span className="capitalize">{sourceType} Mode</span>
          </div>

          <button onClick={() => setShowSettings(!showSettings)} className="p-1 rounded hover:bg-zinc-200 dark:hover:bg-zinc-800 dark:text-zinc-400 text-zinc-600 hover:text-zinc-900 dark:hover:text-zinc-200 transition-colors" title="Settings & Config">
            <Settings className="w-3.5 h-3.5"/>
          </button>
        </div>

        {showSettings && (<div className="rounded-lg border dark:border-zinc-800 border-zinc-300 dark:bg-black/80 bg-white p-2.5 text-[10px] space-y-1.5 dark:text-zinc-400 text-zinc-600 shadow-sm">
            <div className="flex justify-between items-center">
              <span>Event Source:</span>
              <span className="dark:text-zinc-200 text-zinc-800 font-bold uppercase">{sourceType}</span>
            </div>
            <div className="flex justify-between items-center">
              <span>Endpoint:</span>
              <span className="dark:text-zinc-400 text-zinc-600 truncate max-w-[120px]">
                {sourceType === "replay"
                ? "/runs/mission_001/events.jsonl"
                : `${API_URL}/missions/${currentMissionId}/events`}
              </span>
            </div>
            <div className="flex justify-between items-center">
              <span>Environment:</span>
              <span className="text-emerald-500 font-bold">localhost:3000</span>
            </div>
          </div>)}

        <div className="text-[10px] dark:text-zinc-500 text-zinc-600 text-center">
          DevPilot v1.0 • Samurai AI Architecture
        </div>
      </div>
    </aside>);
}
