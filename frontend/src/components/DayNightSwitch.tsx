// Day/Night switcher (Teji, 2026-12-18): an animated switch like
// the reel — pill track, the knob morphs/slides from sun (day) to
// moon (night), with small stars/clouds detail. The real theme is
// changed by App's existing system (data-theme + localStorage
// "ora-dot-theme"); this is only its switch. aria-checked = light
// (day) on. Keyboard: it is a button, Enter/Space work natively.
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
