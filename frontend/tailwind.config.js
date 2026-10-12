/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["var(--font-sans)", "ui-sans-serif", "system-ui", "Segoe UI", "Helvetica", "Arial", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      colors: {
        // Petrol on cool paper: calm and exact, and clear of the result colours (green, amber, red) and the AI violet.
        ink: { DEFAULT: "#17212b", soft: "#44505c", muted: "#6b7783" },
        line: "#dde3e8",
        surface: "#f4f6f8",
        brand: { DEFAULT: "#0b5c75", dark: "#084659", soft: "#e3f0f4" },
        good: "#1a7f37", warn: "#b45309", serious: "#c2410c", critical: "#b42318",
      },
    },
  },
  plugins: [],
};
