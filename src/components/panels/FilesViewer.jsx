"use client";
import React, { useState, useEffect } from "react";
import { FolderOpen, FileCode, Copy, Check } from "lucide-react";
import { authStorage } from "@/lib/auth-storage";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export function FilesViewer({ modifiedFiles = [], missionId = "mission_001", sourceType = "replay", refreshKey = 0 }) {
    const [selectedFile, setSelectedFile] = useState("");
    const [remoteFiles, setRemoteFiles] = useState([]);
    const [remoteRepo, setRemoteRepo] = useState("");
    const [loading, setLoading] = useState(false);
    const [copied, setCopied] = useState(false);

    useEffect(() => {
        if (sourceType !== "sse")
            return;
        const token = authStorage.getAccessToken();
        if (!token)
            return;
        let cancelled = false;
        setLoading(true);
        fetch(`${API_URL}/missions/${missionId}/files`, {
            headers: { Authorization: `Bearer ${token}` },
        })
            .then((res) => (res.ok ? res.json() : null))
            .then((data) => {
                if (cancelled || !data)
                    return;
                const list = Array.isArray(data.files) ? data.files : [];
                setRemoteFiles(list);
                setRemoteRepo(data.repo || "");
                setSelectedFile((prev) => {
                    if (prev && list.some((item) => item.path === prev))
                        return prev;
                    const firstChanged = list.find((item) => item.status === "created" || item.status === "modified");
                    return (firstChanged || list[0])?.path || "";
                });
            })
            .catch((err) => console.warn("Error loading mission files:", err))
            .finally(() => {
                if (!cancelled)
                    setLoading(false);
            });
        return () => {
            cancelled = true;
        };
    }, [missionId, sourceType, refreshKey]);

    const replayFiles = [
        {
            path: "src/api/webhook.ts",
            name: "webhook.ts",
            status: modifiedFiles.includes("src/api/webhook.ts") ? "modified" : "unchanged",
            additions: 32,
            deletions: 9,
        },
        {
            path: "src/config/stripe.ts",
            name: "stripe.ts",
            status: modifiedFiles.includes("src/config/stripe.ts") ? "modified" : "unchanged",
            additions: 10,
            deletions: 2,
        },
        {
            path: "tests/webhook_concurrency.test.ts",
            name: "webhook_concurrency.test.ts",
            status: "scanned",
            additions: 0,
            deletions: 0,
        },
        {
            path: "package.json",
            name: "package.json",
            status: "unchanged",
        },
        {
            path: "README.md",
            name: "README.md",
            status: "unchanged",
        },
    ];

    const files = sourceType === "sse"
        ? (() => {
            const byPath = new Map(remoteFiles.map((f) => [f.path, f]));
            for (const mPath of modifiedFiles) {
                if (!byPath.has(mPath)) {
                    byPath.set(mPath, {
                        path: mPath,
                        name: mPath.split("/").pop() || mPath,
                        status: "modified",
                        additions: 0,
                        deletions: 0,
                    });
                }
            }
            return Array.from(byPath.values());
        })()
        : replayFiles;

    const activePath = selectedFile || files[0]?.path || "";
    const activeEntry = files.find((f) => f.path === activePath) || null;
    const changedCount = files.filter((f) => f.status === "modified" || f.status === "created").length;

    const copyContent = () => {
        if (!activeEntry?.content)
            return;
        navigator.clipboard.writeText(activeEntry.content);
        setCopied(true);
        setTimeout(() => setCopied(false), 1800);
    };

    return (<div className="h-full flex flex-col bg-zinc-950 font-mono text-xs">
      {/* Files Header */}
      <div className="flex items-center justify-between px-3.5 py-2.5 border-b border-zinc-800 bg-zinc-900/60 shrink-0">
        <div className="flex items-center gap-2 text-zinc-300 truncate">
          <FolderOpen className="w-4 h-4 text-amber-400 shrink-0"/>
          <span className="font-semibold text-zinc-200 truncate">
            {remoteRepo ? `Files (${remoteRepo})` : "Repository Files"}
          </span>
        </div>
        <span className="rounded bg-zinc-800 px-2 py-0.5 text-[10px] text-zinc-400 shrink-0">
          {sourceType === "sse" ? `${changedCount} changed / ${files.length} total` : `${modifiedFiles.length} modified`}
        </span>
      </div>

      {/* File List */}
      <div className="flex-1 overflow-y-auto p-3 space-y-1.5 min-h-0">
        <div className="text-[10px] font-mono uppercase tracking-wider text-zinc-500 px-2 py-1">
          Working Tree
        </div>

        {files.length === 0 ? (<div className="p-6 text-center text-zinc-500">
            {loading ? "Loading repository files..." : "No repository files loaded for this mission yet."}
          </div>) : (files.map((f) => {
            const isSelected = activePath === f.path;
            const isModified = f.status === "modified";
            const isCreated = f.status === "created";
            return (<div key={f.path} onClick={() => setSelectedFile(f.path)} className={`flex items-center justify-between px-3 py-2 rounded-lg cursor-pointer transition-colors border ${isSelected
                    ? "bg-zinc-800/80 border-zinc-700 text-white"
                    : "bg-zinc-900/40 border-transparent hover:bg-zinc-900 hover:text-zinc-200 text-zinc-400"}`}>
              <div className="flex items-center gap-2.5 truncate">
                <FileCode className={`w-4 h-4 shrink-0 ${isCreated ? "text-emerald-400" : isModified ? "text-rose-400" : "text-zinc-500"}`}/>
                <span className="truncate">{f.path}</span>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {isCreated && (<span className="rounded bg-emerald-950/80 border border-emerald-700/80 px-1.5 py-0.5 text-[10px] text-emerald-300 font-semibold uppercase">
                    Created (+{f.additions ?? 0})
                  </span>)}
                {isModified && (<span className="rounded bg-rose-950/80 border border-rose-800/80 px-1.5 py-0.5 text-[10px] text-rose-400 font-semibold uppercase">
                    Modified (+{f.additions ?? 0} -{f.deletions ?? 0})
                  </span>)}
                {f.status === "scanned" && (<span className="rounded bg-emerald-950/80 border border-emerald-800/80 px-1.5 py-0.5 text-[10px] text-emerald-400 font-semibold">
                    Verified
                  </span>)}
              </div>
            </div>);
        }))}
      </div>

      {/* Selected File Preview */}
      {activeEntry?.content !== undefined && (<div className="border-t border-zinc-800 bg-black/70 flex flex-col max-h-[45%] shrink-0">
          <div className="flex items-center justify-between px-3 py-1.5 border-b border-zinc-800/80 bg-zinc-900/60 text-[10px] text-zinc-400">
            <span className="truncate">{activeEntry.path}</span>
            <button type="button" onClick={copyContent} className="inline-flex items-center gap-1 rounded bg-zinc-800 hover:bg-zinc-700 px-2 py-0.5 text-zinc-300">
              {copied ? <Check className="w-3 h-3 text-emerald-400"/> : <Copy className="w-3 h-3"/>}
              <span>{copied ? "Copied" : "Copy"}</span>
            </button>
          </div>
          <pre className="p-3 text-[11px] text-zinc-200 overflow-auto leading-relaxed whitespace-pre">
            {activeEntry.content || "(empty file)"}
          </pre>
        </div>)}

      {/* Selected File Details Footer */}
      <div className="p-3 border-t border-zinc-800 bg-zinc-900/50 shrink-0">
        <div className="text-[10px] text-zinc-500 font-mono uppercase mb-1">
          Selected Target:
        </div>
        <div className="text-xs text-zinc-200 font-mono flex items-center justify-between">
          <span className="truncate">{activePath || "None"}</span>
          <span className="text-[10px] text-emerald-400 shrink-0">
            {sourceType === "sse" ? "Sandbox snapshot" : "Git tracked"}
          </span>
        </div>
      </div>
    </div>);
}
