"use client";
import React, { createContext, useContext, useEffect, useState } from "react";
const ThemeContext = createContext({
    theme: "dark",
    toggleTheme: () => { },
    setTheme: () => { },
});
export function ThemeProvider({ children }) {
    const [theme, setThemeState] = useState("dark");
    useEffect(() => {
        // Check saved theme or system preference
        const saved = localStorage.getItem("devpilot_color_scheme");
        if (saved === "light" || saved === "dark") {
            setThemeState(saved);
            applyTheme(saved);
        }
        else {
            applyTheme("dark");
        }
    }, []);
    const applyTheme = (t) => {
        const root = document.documentElement;
        if (t === "light") {
            root.classList.remove("dark");
            root.classList.add("light");
        }
        else {
            root.classList.remove("light");
            root.classList.add("dark");
        }
        // Update meta color-scheme per modern web best practices
        let meta = document.querySelector('meta[name="color-scheme"]');
        if (!meta) {
            meta = document.createElement("meta");
            meta.name = "color-scheme";
            document.head.appendChild(meta);
        }
        meta.content = t;
    };
    const setTheme = (t) => {
        setThemeState(t);
        localStorage.setItem("devpilot_color_scheme", t);
        applyTheme(t);
    };
    const toggleTheme = () => {
        const next = theme === "dark" ? "light" : "dark";
        setTheme(next);
    };
    return (<ThemeContext.Provider value={{ theme, toggleTheme, setTheme }}>
      {children}
    </ThemeContext.Provider>);
}
export function useTheme() {
    return useContext(ThemeContext);
}
