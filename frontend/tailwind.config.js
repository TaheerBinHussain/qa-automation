/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: { DEFAULT: "#1c2230", soft: "#4a5366", muted: "#6b7385" },
        line: "#e3e7ef",
        surface: "#f7f8fa",
        brand: { DEFAULT: "#2f55d4", dark: "#2442a8", soft: "#eaf0ff" },
        good: "#0ca30c", warn: "#fab219", serious: "#ec835a", critical: "#d03b3b",
      },
    },
  },
  plugins: [],
};
