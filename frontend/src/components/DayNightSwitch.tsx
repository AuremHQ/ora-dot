// Day/Night switcher (Teji, 2026-12-18): reel jaisa animated
// switch — pill track, knob sun (day) se moon (night) me
// morph/slide hota hai, stars/clouds ki chhoti detail ke saath.
// Asal theme App ka existing system badalta hai (data-theme +
// localStorage "ora-dot-theme"); ye sirf uska switch hai.
// aria-checked = light (day) on. Keyboard: button hai, Enter/Space
// native chalta hai.
export default function DayNightSwitch({
  theme,
  onToggle,
}: {
  theme: "dark" | "light";
  onToggle: () => void;
}) {
  const day = theme === "light";
  return (
    <button
      type="button"
      role="switch"
      aria-checked={day}
      className="daynight-switch"
      onClick={onToggle}
      aria-label={day ? "Switch to dark theme" : "Switch to light theme"}
      title={day ? "Switch to dark theme" : "Switch to light theme"}
    >
      <span className="daynight-stars" aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
      <span className="daynight-clouds" aria-hidden="true">
        <i />
        <i />
      </span>
      <span className="daynight-knob" aria-hidden="true">
        <span className="daynight-crater daynight-crater-a" />
        <span className="daynight-crater daynight-crater-b" />
        <span className="daynight-crater daynight-crater-c" />
      </span>
    </button>
  );
}
