# Camera guardrails — design (lane C)

> **Status: CODE EXISTS (design + fixture + pure logic). WIRED nahi hai,
> PROVEN nahi hai.** App me abhi kuch wire nahi hua, camera ka behaviour
> bilkul nahi badla. Merge Teji karega.
>
> Faisla: Teji, 2026-12-18 15:18 EST — **camera default ON, lekin
> privacy-suite pass shart hai.** Suite pass nahi to default ON nahi,
> voice-only chalega. Colours untouched. MediaPipe ka download GO abhi
> baki hai — is lane me **koi download nahi**, sirf stub signals.

## Chain (har link, koi link missing to camera ON nahi)

1. **User ask** — camera default ON (15:18 faisla).
2. **Privacy-suite gate** — 6 checks sab PASS tabhi default ON:
   killSwitch, visibleIndicator, framesDiskZero, meetingAutoOff,
   egressZero, cameraFailVoiceOnly. Ek fail / unknown / aadha result =
   poora suite fail (fail-closed). `isPrivacySuitePassed()`.
3. **Settings rok** — Settings → Privacy me camera toggle OFF hai to
   default ON bhi nahi chalega. User ki marzi default se upar.
4. **Meeting rok** — meeting chal rahi hai to camera auto-off.
5. **Hardware** — camera nahi / permission nahi / insecure page /
   device busy = voice-only, retry loop nahi.
6. **Indicator** — camera starting/live/stopping, teeno halat me
   "Camera on" indicator dikhega. Tracks band hone se pehle indicator
   chhup nahi sakta. Koi naya colour nahi — existing tokens.
7. **Frames** — frame sirf RAM me, signal nikalta hai, frame khatam.
   Disk writes **0**, egress bytes **0**. Signal me sirf
   `kind + confidence + atMs` ja sakta hai; frame/image/identity/base64
   wala signal reject.
8. **User ko dikhe** — mode + reason hamesha sach bolega
   (jaise `privacy-suite-not-passed`, `kill-switch-voice`,
   `meeting-active`, `camera-failed-device-busy`). Jhootha "camera on"
   kabhi nahi.

## Kill switch — teeno raaste, ek hi asar

| Raasta | Trigger | Asar |
|---|---|---|
| Voice | "camera band karo", "camera off", "stop camera" (`parseKillVoiceCommand`, Hinglish + English) | voice-only + `stop-tracks` |
| Esc | Escape key (global keydown, CameraPopup ke maujooda Esc pattern jaisa) | voice-only + `stop-tracks` |
| Settings | Settings → Privacy camera toggle OFF | voice-only + `stop-tracks` |

Kill ke baad **lock** lagta hai: meeting khatam hona, suite dobara pass
hona, ya koi background event camera wapas ON nahi karega. Sirf user ka
explicit enable (button/toggle/voice "camera on karo") hi la sakta hai —
aur woh bhi privacy-suite pass par hi.

`stop-tracks` ka matlab wiring lane ke liye saaf hai: har
`MediaStreamTrack.stop()` chalao, `srcObject = null`, camera light band
hona chahiye. Indicator uske baad hi hide hoga.

## Meeting auto-off

- Meeting start signal (stub interface se; asli detection baad ki lane)
  → turant voice-only + `stop-tracks`, reason `meeting-active`.
- Meeting end → camera **khud ON nahi** hoga. Explicit enable lagega.
  Wajah: meeting ke baad kamre me kaun hai, Dot ko nahi pata.

## Camera fail = voice-only

Permission denied, no device, insecure context, device busy, unknown —
sab par voice-only, reason screen par, **retry loop bilkul nahi**
(light blink aur permission spam dono privacy ke khilaf hain).
Voice kaam karta rahega; camera fail se Jarvis band nahi hoga.

## Stub signals interface (MediaPipe GO baki)

`CameraSignalSource` interface tayyar hai:
`subscribe(cb) -> unsubscribe`, `stop()`. Signal sirf teen type ke:
`presence`, `gesture`, `attention` — confidence 0..1 aur time ke saath.
Chehra pehchanna (identity) is interface me hai hi nahi, jaan-bujh kar.

MediaPipe (ya koi bhi engine) tabhi aayega jab Teji download ka GO de.
Engine is interface ke peeche lagega aur har frame
`createFrameGuard()` se guzrega, taaki disk-0 / egress-0 counters hi
proof banein. Tab tak `createStubSignalSource()` test/demo ke liye hai.

## Frames disk 0 + egress 0 drill (PC par, wiring ke baad)

Fixture test abhi stub par ye drill chalata hai: 100 frames →
`framesStored 0, diskWrites 0, egressBytes 0`, sirf 100 signals bahar.
Asli wiring ke baad PC par yahi drill dobara hoga:

1. Camera ON karo, indicator dikhna chahiye.
2. 1 minute chalao; Dot data folder me nayi image/video file **0**
   honi chahiye.
3. Network monitor me camera se juda outbound traffic **0**.
4. Voice se "camera band karo" → light band, indicator gayab,
   voice jawab deta rahe.
5. Esc aur Settings toggle se bhi wahi.
6. Meeting signal bhejo → camera band; meeting end → khud ON nahi.

Ye 6 kadam pass = privacy-suite pass = tabhi default ON live hoga.
Usse pehle default ON sirf kagaz par hai, code use rokta hai.

## Files (is PR me, sirf naye — kuch purana touch nahi)

- `frontend/src/cameraGuardrails.ts` — pure logic, koi camera nahi
  kholta, koi colour nahi, koi download nahi.
- `frontend/src/cameraGuardrails.test.ts` — privacy-suite fixture
  tests (RED pehle: module missing par fail, phir pass).
- `frontend/src/cameraPrivacyFixtures.json` — scenarios, kill voice
  commands, failure list.
- `docs/camera-guardrails.md` — ye design.

## Baki kaam (is lane ke bahar, alag GO/lane)

- UI wiring: App/VoicePane me gate + indicator + Esc + Settings toggle.
- Meeting detection ka asli signal.
- MediaPipe download (Teji GO) + engine ko stub interface ke peeche.
- PC drill upar wale 6 kadam, Teji ki aankh se PROVEN.
