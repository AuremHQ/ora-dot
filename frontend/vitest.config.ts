import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// ORA Dot frontend tests: jsdom + @testing-library/react.
// Run: npm test (vitest run). CI runs it on every PR.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
