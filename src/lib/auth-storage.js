const STORAGE_USERS_KEY = "devpilot_registered_users";
const STORAGE_SESSION_KEY = "devpilot_active_session";
const STORAGE_TOKEN_KEY = "devpilot_access_token";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

// Strictly in-memory BYOK settings (never persisted to localStorage or URLs)
let memoryByokConfig = {
    provider: "gemini",
    apiKey: "",
    model: "",
};

// Pre-seeded default account (used by local Replay mode)
const DEFAULT_USERS = [
    {
        id: "usr_lead_01",
        email: "operator@devpilot.ai",
        name: "Lead Architect",
        provider: "email",
        role: "System Operator",
        tokenBalance: 150000,
        tokenLimit: 150000,
        createdAt: new Date().toISOString(),
    },
];

export const authStorage = {
    getUsers() {
        if (typeof window === "undefined")
            return DEFAULT_USERS;
        try {
            const stored = localStorage.getItem(STORAGE_USERS_KEY);
            if (!stored) {
                localStorage.setItem(STORAGE_USERS_KEY, JSON.stringify(DEFAULT_USERS));
                return DEFAULT_USERS;
            }
            return JSON.parse(stored);
        }
        catch {
            return DEFAULT_USERS;
        }
    },
    saveUser(user) {
        if (typeof window === "undefined")
            return;
        const users = this.getUsers();
        const existingIndex = users.findIndex((u) => u.email.toLowerCase() === user.email.toLowerCase());
        if (existingIndex >= 0) {
            users[existingIndex] = user;
        }
        else {
            users.push(user);
        }
        localStorage.setItem(STORAGE_USERS_KEY, JSON.stringify(users));
    },
    getSession() {
        if (typeof window === "undefined")
            return null;
        try {
            const stored = localStorage.getItem(STORAGE_SESSION_KEY);
            return stored ? JSON.parse(stored) : null;
        }
        catch {
            return null;
        }
    },
    setSession(user) {
        if (typeof window === "undefined")
            return;
        localStorage.setItem(STORAGE_SESSION_KEY, JSON.stringify(user));
    },
    getAccessToken() {
        if (typeof window === "undefined")
            return null;
        try {
            return localStorage.getItem(STORAGE_TOKEN_KEY);
        }
        catch {
            return null;
        }
    },
    setAccessToken(token) {
        if (typeof window === "undefined")
            return;
        localStorage.setItem(STORAGE_TOKEN_KEY, token);
    },
    clearSession() {
        memoryByokConfig = { provider: "gemini", apiKey: "", model: "" };
        if (typeof window === "undefined")
            return;
        localStorage.removeItem(STORAGE_SESSION_KEY);
        localStorage.removeItem(STORAGE_TOKEN_KEY);
    },
    getByokConfig() {
        return { ...memoryByokConfig };
    },
    setByokConfig(next) {
        memoryByokConfig = {
            provider: next.provider || "gemini",
            apiKey: (next.apiKey || "").trim(),
            model: (next.model || "").trim(),
        };
        return { ...memoryByokConfig };
    },
    clearByokConfig() {
        memoryByokConfig = { provider: "gemini", apiKey: "", model: "" };
    },
    // Real backend authentication (used in SSE mode)
    async apiLogin(email, password) {
        const res = await fetch(`${API_URL}/auth/login`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, password }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            throw new Error(data.detail || "Authentication failed");
        }
        this.setAccessToken(data.accessToken);
        this.setSession(data.user);
        return data.user;
    },
    async apiSignup(email, password, name) {
        const res = await fetch(`${API_URL}/auth/signup`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, password, name }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            throw new Error(data.detail || "Account creation failed");
        }
        this.setAccessToken(data.accessToken);
        this.setSession(data.user);
        return data.user;
    },
    async apiFetchMe() {
        const token = this.getAccessToken();
        if (!token)
            return null;
        try {
            const res = await fetch(`${API_URL}/auth/me`, {
                headers: { Authorization: `Bearer ${token}` },
            });
            if (!res.ok) {
                if (res.status === 401) {
                    this.clearSession();
                }
                return null;
            }
            const user = await res.json();
            this.setSession(user);
            return user;
        }
        catch {
            return null;
        }
    },
    // Offline Replay Mode Sign In
    signIn(email) {
        const users = this.getUsers();
        let user = users.find((u) => u.email.toLowerCase() === email.toLowerCase());
        if (!user) {
            const name = email.split("@")[0] || "Operator";
            user = {
                id: `usr_${Date.now()}`,
                email,
                name: name.charAt(0).toUpperCase() + name.slice(1),
                provider: "email",
                role: "System Operator",
                tokenBalance: 150000,
                tokenLimit: 150000,
                createdAt: new Date().toISOString(),
            };
            this.saveUser(user);
        }
        this.setSession(user);
        return user;
    },
    signUp(email) {
        const name = email.split("@")[0] || "Operator";
        const user = {
            id: `usr_${Date.now()}`,
            email,
            name: name.charAt(0).toUpperCase() + name.slice(1),
            provider: "email",
            role: "System Operator",
            tokenBalance: 150000,
            tokenLimit: 150000,
            createdAt: new Date().toISOString(),
        };
        this.saveUser(user);
        this.setSession(user);
        return user;
    },
    socialLogin(provider) {
        const defaultEmail = provider === "google" ? "architect@google.dev" : "octocat@github.dev";
        const name = provider === "google" ? "Google Operator" : "GitHub Operator";
        const user = {
            id: `usr_${provider}_${Date.now()}`,
            email: defaultEmail,
            name,
            provider,
            role: "Lead Architect",
            tokenBalance: 150000,
            tokenLimit: 150000,
            createdAt: new Date().toISOString(),
        };
        this.saveUser(user);
        this.setSession(user);
        return user;
    },
};
