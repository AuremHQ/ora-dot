import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// Responsive fit (Teji 2026-12-18 screenshot): Camera panel mobile
// par right side se screen ke bahar ja raha tha. Root cause:
// card-expand animation `transform: none` fill-both ke saath popup
// ke inline translateX(-50%) centering ko hamesha override kar raha
// tha, isliye left:50% + width:94vw panel aadha bahar tha.
// Rule: koi panel/modal/menu viewport se bahar nahi, left-right
// scroller nahi — mobile (~360-430px) aur desktop dono.
const css = readFileSync(join(import.meta.dirname, "styles.css"), "utf8");
const read = (p: string) =>
  readFileSync(join(import.meta.dirname, p), "utf8");

const POPUPS = [
  "components/CameraPopup.tsx",
  "components/FixBotCard.tsx",
  "components/ForgeProgressPopup.tsx",
];

describe("responsive fit — kuch screen se bahar nahi", () => {
  it("card-expand animation transform override nahi karta (centering bachta hai)", () => {
    const frames =
      css.match(/@keyframes\s+card-expand\s*\{([\s\S]*?)\n\}/)?.[1] ?? "";
    expect(frames).not.toMatch(/transform\s*:/);
    expect(frames).toMatch(/scale:\s*0\.9\d/);
    expect(frames).toMatch(/translate:\s*0\s+6px/);
  });

  it.each(POPUPS)("%s viewport ke andar centered hai", (file) => {
    const src = read(file);
    // left:50% + translateX centering animation se toot sakta hai;
    // left/right 0 + auto margin kabhi bahar nahi jata.
    expect(src).not.toMatch(/left:\s*"50%"/);
    expect(src).not.toMatch(/translateX\(-50%\)/);
    expect(src).toMatch(/left:\s*0/);
    expect(src).toMatch(/right:\s*0/);
    expect(src).toMatch(/marginLeft:\s*"auto"/);
    expect(src).toMatch(/marginRight:\s*"auto"/);
    expect(src).toMatch(/width:[^,]*min\(\d+vw,\s*\d+px\)/);
    expect(src).toMatch(/maxHeight:\s*"calc\(100dvh - 24px\)"/);
    expect(src).toMatch(/overflowY:\s*"auto"/);
  });

  it("menus ki min-width viewport se badi nahi ho sakti", () => {
    for (const sel of [".prompt-menu", ".export-choices", ".plus-menu"]) {
      const block =
        css.match(
          new RegExp(`\\${sel}\\s*\\{([^}]*)\\}`),
        )?.[1] ?? "";
      expect(block, `${sel} block missing`).not.toBe("");
      expect(block).toMatch(
        /min-width:\s*min\(\d+px,\s*calc\(100vw - 32px\)\)/,
      );
    }
  });

  it("plus-menu submenu mobile par side me nahi, upar khulta hai", () => {
    const mobile =
      css.match(/@media \(max-width: 767px\) \{([\s\S]*?)\n\}/g)?.join("\n") ??
      "";
    expect(mobile).toMatch(/\.plus-menu \.prompt-menu/);
    expect(mobile).toMatch(/left:\s*0/);
  });

  it("mobile drawer width viewport ke andar capped hai", () => {
    const side = css.match(/\.side \{\s*position: fixed;([^}]*)\}/)?.[1] ?? "";
    expect(side).toMatch(/max-width:\s*88vw/);
  });

  it("body par horizontal scroller safety net hai", () => {
    const body = css.match(/\nbody \{([^}]*)\}/)?.[1] ?? "";
    expect(body).toMatch(/overflow-x:\s*clip/);
  });
});
