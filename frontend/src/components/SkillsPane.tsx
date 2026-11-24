/** Skills & Plugins — PLANNED, not built. The screen is designed and
 * labelled honestly; no skill installs and no loader runs here.
 *
 * Phase 2 record (Teji's hard rule — DO NOT LOSE): when the
 * plugin/skill loader is built, it MUST run a SkillSpector scan on
 * any skill/repo BEFORE install and gate on critical/high findings.
 * No skill installs unscanned. The scan result MUST be shown on the
 * install approval card. */
export default function SkillsPane() {
  return (
    <div className="section-inner">
      <h2>Skills &amp; Plugins</h2>
      <p className="hint">
        Built-in skills ship with Dot; extra skills come from a GitHub
        repo or a local folder — always with your approval first.
      </p>
      <div className="planned-note">
        <b>PLANNED — design preview.</b> Skills &amp; Plugins are not
        built yet. Nothing here installs or runs. Installing a plugin
        will always need your explicit approval first.
      </div>
      <div className="card">
        <b>Cinematic Skill — built-in</b>
        <span className="badge proposed">PLANNED</span>
        <small>
          Video trim/merge, auto-captions, Reels crop, banner templates,
          background removal, batch resize, audio cleanup. Ships with Dot
          — no setup needed once it lands.
        </small>
      </div>
      <div className="card">
        <b>Plugin / Skill Loader</b>
        <span className="badge proposed">PLANNED</span>
        <small>
          Add a skill from a GitHub repo URL or a local folder. Every
          install shows what the skill asks for and needs your approval.
          Every action a plugin takes still goes through the approval
          gate — and every skill is scanned for safety before install.
        </small>
      </div>
    </div>
  );
}
