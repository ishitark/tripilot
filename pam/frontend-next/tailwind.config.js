/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: "class",
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        body: ["var(--font-body)", "system-ui", "sans-serif"],
        display: ["var(--font-display)", "var(--font-body)", "system-ui", "sans-serif"],
      },
      colors: {
        ink: "#0f172a",
        brand: "#4338ca",
        sunset: "#fb7185",
        paper: "#faf9f7",
        card: "#fafbff",
      },
    },
  },
  plugins: [],
};
