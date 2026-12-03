// ORA Dot — minimal lint: typescript-eslint recommended + the stable
// core react-hooks rules (rules-of-hooks, exhaustive-deps). Flat config
// (eslint 10). No stylistic rules, no mass-reformat.
// Run: npm run lint. CI runs it on every PR (see .github/workflows/ci.yml).
//
// Deliberately NOT enabled: react-hooks v7's "recommended-latest" adds
// set-state-in-effect / refs / purity as errors, which flag 26
// pre-existing patterns across 12 files (App, ApprovalCard,
// BrowserAgentPane, ChatHistoryPanel, CommandPalette, ComposerVoice,
// DocumentsPane, ProjectsBar, SkillsPane, ToastCenter, VaultPane,
// VoicePane, useLiveVoice). That code builds, passes tests and runs on
// Teji's PC; refactoring it to satisfy the new rules is out of scope
// for the test floor. If those rules are wanted later, enable them in
// a separate PR that fixes the 26 sites together.
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";

export default tseslint.config(
  { ignores: ["dist", "node_modules"] },
  ...tseslint.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
    },
  },
);
