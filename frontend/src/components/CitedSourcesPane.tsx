/** Cited Sources — TARGET STATE (P2, not built yet). Claim-level
 * citations are the next build: every factual claim links to the exact
 * passage it came from. Today, Chat shows a source card for what the
 * run actually read (search / file read) — that is not a claim-level
 * citation, and this screen says so. The example below uses the real
 * Bluepeak / Northline facts from the brief, nothing invented. */
export default function CitedSourcesPane() {
  return (
    <div className="section-inner">
      <h2>Cited Sources</h2>
      <p className="hint">
        Every source Dot has cited, in one place — and what a citation
        will mean once P2 is built.
      </p>
      <div className="planned-note">
        <b>TARGET — P2, not built yet.</b> Claim-level citations do not
        exist today. This screen shows the target state: a claim with no
        source must look different from a claim with one.
      </div>
      <h3 style={{ fontSize: 15, marginBottom: 8 }}>
        How a cited answer will look (target state)
      </h3>
      <div className="answer">
        <span className="flag cited">Sourced — 2 documents</span>
        <p>
          <strong>Bluepeak</strong> proposal mein <strong>2 training sessions</strong> included
          hain.
        </p>
        <p>
          <strong>Northline</strong> proposal mein <strong>0 training sessions</strong> included
          hain. Training alag se <strong>$1,200 per day</strong> par hai.
        </p>
        <div className="sources" aria-label="Sources">
          <div className="src">
            <div className="src-title">Bluepeak proposal</div>
            <div className="src-pass">Training: 2 sessions included.</div>
          </div>
          <div className="src">
            <div className="src-title">Northline proposal</div>
            <div className="src-pass">
              Training: 0 included. Separate training rate $1,200 per day.
            </div>
          </div>
        </div>
      </div>
      <div className="answer uncited" style={{ marginTop: 12 }}>
        <span className="flag none">No sources — documents mein nahi mila</span>
        <p>
          A claim with no source looks like this: dashed border, weaker,
          clearly marked. An answer without a source is a guess — it must
          never look as certain as a sourced one.
        </p>
      </div>
      <p className="note">
        Until P2 lands, Chat shows a source card only for what the run
        actually read. If a run read nothing, its answer is shown
        uncited.
      </p>
    </div>
  );
}
