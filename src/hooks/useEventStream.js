"use client";
import { useState, useEffect, useRef, useCallback } from "react";
import { reduceMissionState } from "@/lib/mission-state";
import { authStorage } from "@/lib/auth-storage";
const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
export function useEventStream(options = {}) {
    const envSource = process.env.NEXT_PUBLIC_EVENT_SOURCE || "replay";
    const sourceType = options.sourceType || envSource;
    const missionId = options.missionId || "mission_001";
    const [allEvents, setAllEvents] = useState([]);
    const [streamedEvents, setStreamedEvents] = useState([]);
    const [currentIndex, setCurrentIndex] = useState(0);
    const [isPlaying, setIsPlaying] = useState(options.autoPlay ?? true);
    const [speed, setSpeed] = useState(1);
    const [isFinished, setIsFinished] = useState(false);
    const timerRef = useRef(null);
    // Replay Source: fetch events.jsonl
    useEffect(() => {
        let cancelled = false;
        if (sourceType === "replay") {
            fetch(`/runs/${missionId}/events.jsonl`)
                .then((res) => {
                if (!res.ok)
                    throw new Error(`HTTP error! status: ${res.status}`);
                return res.text();
            })
                .then((text) => {
                if (cancelled)
                    return;
                const lines = text
                    .split("\n")
                    .map((line) => line.trim())
                    .filter(Boolean);
                const parsed = [];
                for (const line of lines) {
                    try {
                        parsed.push(JSON.parse(line));
                    }
                    catch (e) {
                        console.warn("Failed to parse event line:", line, e);
                    }
                }
                setAllEvents(parsed);
                setStreamedEvents([]);
                setCurrentIndex(0);
                setIsFinished(false);
            })
                .catch((err) => {
                console.error("Error loading replay file:", err);
            });
        }
        else {
            // SSE Source: stream live events from backend with auto-reconnect and dedupe
            setAllEvents([]);
            setStreamedEvents([]);
            setCurrentIndex(0);
            setIsFinished(false);
            const token = authStorage.getAccessToken();
            if (!token) {
                console.info("[SSESource] Waiting for authenticated session before opening SSE stream.");
                return;
            }
            const url = `${API_URL}/missions/${missionId}/events?token=${encodeURIComponent(token)}`;
            console.info(`[SSESource] Connecting to ${API_URL}/missions/${missionId}/events`);
            const eventSource = new EventSource(url);
            eventSource.onmessage = (e) => {
                try {
                    const ev = JSON.parse(e.data);
                    setStreamedEvents((prev) => {
                        if (prev.some((existing) => existing.id === ev.id)) {
                            return prev;
                        }
                        return [...prev, ev];
                    });
                }
                catch (err) {
                    console.error("Failed to parse SSE event", err);
                }
            };
            eventSource.onerror = (err) => {
                // Keep EventSource open so browser auto-reconnects with Last-Event-ID
                console.warn("[SSESource] Connection interrupted; waiting for auto-reconnect.", err);
            };
            return () => {
                eventSource.close();
            };
        }
        return () => {
            cancelled = true;
        };
    }, [missionId, sourceType]);
    // Replay tick loop
    useEffect(() => {
        if (sourceType !== "replay")
            return;
        if (!isPlaying)
            return;
        if (allEvents.length === 0)
            return;
        if (currentIndex >= allEvents.length) {
            setIsFinished(true);
            setIsPlaying(false);
            return;
        }
        // Base delay between events (approx 1500ms, divided by speed)
        const baseDelay = 1600;
        const delay = Math.max(300, Math.floor(baseDelay / speed));
        timerRef.current = setTimeout(() => {
            const nextEvent = allEvents[currentIndex];
            if (nextEvent) {
                setStreamedEvents((prev) => [...prev, nextEvent]);
                setCurrentIndex((prev) => prev + 1);
            }
        }, delay);
        return () => {
            if (timerRef.current) {
                clearTimeout(timerRef.current);
            }
        };
    }, [sourceType, isPlaying, currentIndex, allEvents, speed]);
    const play = useCallback(() => {
        if (currentIndex >= allEvents.length) {
            // If at the end, restart from beginning
            setStreamedEvents([]);
            setCurrentIndex(0);
            setIsFinished(false);
        }
        setIsPlaying(true);
    }, [currentIndex, allEvents.length]);
    const pause = useCallback(() => {
        setIsPlaying(false);
    }, []);
    const restart = useCallback(() => {
        if (timerRef.current)
            clearTimeout(timerRef.current);
        setStreamedEvents([]);
        setCurrentIndex(0);
        setIsFinished(false);
        setIsPlaying(true);
    }, []);
    const step = useCallback(() => {
        if (currentIndex < allEvents.length) {
            const nextEvent = allEvents[currentIndex];
            setStreamedEvents((prev) => [...prev, nextEvent]);
            setCurrentIndex((prev) => prev + 1);
        }
    }, [currentIndex, allEvents]);
    // Handle human approval
    const postApproval = useCallback(async (approvalId, decision, notes) => {
        console.log(`[Approval API] POST /missions/${missionId}/approval`, {
            approvalId,
            decision,
            notes,
        });
        if (sourceType === "sse") {
            try {
                const token = authStorage.getAccessToken();
                await fetch(`${API_URL}/missions/${missionId}/approval`, {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        ...(token ? { Authorization: `Bearer ${token}` } : {}),
                    },
                    body: JSON.stringify({ approvalId, decision, notes }),
                });
            }
            catch (err) {
                console.warn("[Approval API] Failed to contact backend:", err);
            }
            return;
        }
        // In replay mode, synthesize approval event locally
        const now = new Date().toISOString();
        const syntheticEvent = decision === "approved"
            ? {
                id: Date.now(),
                ts: now,
                type: "approval_granted",
                agent: "orchestrator",
                data: {
                    approvalId,
                    approvedBy: "Human Operator (You)",
                    notes: notes || "Manual sign-off via DevPilot Mission Control",
                },
            }
            : {
                id: Date.now(),
                ts: now,
                type: "approval_rejected",
                agent: "orchestrator",
                data: {
                    approvalId,
                    rejectedBy: "Human Operator (You)",
                    reason: notes || "Rejected by user in approval card",
                },
            };
        setStreamedEvents((prev) => [...prev, syntheticEvent]);
    }, [missionId, sourceType]);
    // Submit clarification response
    const submitClarification = useCallback((questionId, answer) => {
        console.log(`[Clarification API] Answer to ${questionId}:`, answer);
        if (sourceType === "sse") {
            const token = authStorage.getAccessToken();
            fetch(`${API_URL}/missions/${missionId}/clarification`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    ...(token ? { Authorization: `Bearer ${token}` } : {}),
                },
                body: JSON.stringify({ questionId, answer }),
            }).catch((err) => {
                console.warn("[Clarification API] Failed to contact backend:", err);
            });
            return;
        }
        const now = new Date().toISOString();
        const clarificationAnswerEvent = {
            id: Date.now(),
            ts: now,
            type: "tool_result",
            agent: "shogun",
            data: {
                tool: "human_clarification",
                output: `User responded: "${answer}"`,
                verified: true,
            },
        };
        setStreamedEvents((prev) => [...prev, clarificationAnswerEvent]);
    }, [missionId, sourceType]);
    // Add ad-hoc user instruction
    const addUserInstruction = useCallback((instruction) => {
        if (sourceType === "sse") {
            const token = authStorage.getAccessToken();
            fetch(`${API_URL}/missions/${missionId}/instructions`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    ...(token ? { Authorization: `Bearer ${token}` } : {}),
                },
                body: JSON.stringify({ instruction }),
            }).catch((err) => {
                console.warn("[Instructions API] Failed to contact backend:", err);
            });
            return;
        }
        const now = new Date().toISOString();
        const event = {
            id: Date.now(),
            ts: now,
            type: "clarification_requested",
            agent: "shogun",
            data: {
                questionId: `user-${Date.now()}`,
                question: `Operator instruction: ${instruction}`,
                context: "Direct user intervention from DevPilot timeline input.",
            },
        };
        setStreamedEvents((prev) => [...prev, event]);
    }, [missionId, sourceType]);
    const currentEvent = streamedEvents[streamedEvents.length - 1] || null;
    const activeAgent = currentEvent?.agent || null;
    const missionState = reduceMissionState(streamedEvents);
    const sseFinished = sourceType === "sse" &&
        (missionState.status === "done" || missionState.status === "escalated");
    const effectiveIsFinished = sourceType === "sse" ? sseFinished : isFinished;
    const effectiveIsPlaying = sourceType === "sse" ? !sseFinished : isPlaying;
    return {
        events: streamedEvents,
        allEvents,
        currentEvent,
        activeAgent,
        isPlaying: effectiveIsPlaying,
        speed,
        isFinished: effectiveIsFinished,
        missionState,
        sourceType,
        play,
        pause,
        restart,
        step,
        setSpeed,
        postApproval,
        submitClarification,
        addUserInstruction,
    };
}
