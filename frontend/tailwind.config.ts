import type { Config } from "tailwindcss";

const token = (name: string) => `hsl(var(--${name}) / <alpha-value>)`;

const config: Config = {
  darkMode: ["class"],
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        border: token("border"),
        input: token("input"),
        ring: token("ring"),
        background: token("background"),
        foreground: token("foreground"),
        // Application chrome: title bar, navigation and status bar.
        chrome: token("chrome"),
        // Panels sit on the background; raised surfaces sit on panels.
        panel: token("panel"),
        raised: token("raised"),
        field: token("field"),
        primary: { DEFAULT: token("primary"), foreground: token("primary-foreground") },
        secondary: { DEFAULT: token("secondary"), foreground: token("secondary-foreground") },
        destructive: { DEFAULT: token("danger"), foreground: token("primary-foreground") },
        muted: { DEFAULT: token("muted"), foreground: token("muted-foreground") },
        accent: { DEFAULT: token("accent"), foreground: token("foreground") },
        card: { DEFAULT: token("panel"), foreground: token("foreground") },
        popover: { DEFAULT: token("raised"), foreground: token("foreground") },
        success: token("success"),
        warning: token("warning"),
        danger: token("danger"),
        info: token("info"),
      },
      borderRadius: { lg: "8px", md: "6px", sm: "4px" },
      fontFamily: {
        sans: ['"Segoe UI Variable Text"', '"Segoe UI"', "Inter", "system-ui", "sans-serif"],
        mono: ['"Cascadia Mono"', '"Cascadia Code"', "Consolas", "ui-monospace", "monospace"],
      },
      fontSize: {
        "2xs": ["11px", "16px"],
        xs: ["12px", "18px"],
        sm: ["13px", "20px"],
        base: ["14px", "22px"],
      },
      keyframes: {
        "fade-in": { from: { opacity: "0" }, to: { opacity: "1" } },
        "slide-in": { from: { transform: "translateX(16px)", opacity: "0" }, to: { transform: "translateX(0)", opacity: "1" } },
        "pop-in": { from: { transform: "scale(.98)", opacity: "0" }, to: { transform: "scale(1)", opacity: "1" } },
        shimmer: { from: { backgroundPosition: "200% 0" }, to: { backgroundPosition: "-200% 0" } },
        indeterminate: { "0%": { left: "-40%" }, "100%": { left: "100%" } },
        "toast-timer": { from: { transform: "scaleX(1)" }, to: { transform: "scaleX(0)" } },
      },
      animation: {
        "fade-in": "fade-in .15s ease-out",
        "slide-in": "slide-in .18s ease-out",
        "pop-in": "pop-in .14s ease-out",
        shimmer: "shimmer 1.6s infinite linear",
        indeterminate: "indeterminate 1.4s infinite ease-in-out",
        // Duration is set inline per toast.
        "toast-timer": "toast-timer 5s linear forwards",
      },
    },
  },
  plugins: [],
};

export default config;
