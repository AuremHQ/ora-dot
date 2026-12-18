"""V7 speaker recognition (Teji 2026-12-18 15:56, VOICE+VISION v1.2).

SACH LABEL: ye saare test MOCK/FAKE embedding par hain — asal speaker
model download bina Teji GO ke NAHI hua, asal awaaz pehchan ka proof
ye NAHI hai. Jo prove hota hai: enrollment flow, encrypted embedding
vault (sirf embedding, raw audio zero-retention), max 8 speakers,
full/guest/custom permissions, HIGH/MED/LOW tiers, 30s hysteresis,
guest personal refuse + hard-gate never + guest haan = NO + audit,
delete drill 0 residue, fallback me lockout banned.
"""

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import speaker_recognition as sr

FIXTURE = json.loads(
    (Path(__file__).parent / "voice_fixtures"
     / "speaker_mock_fixture.json").read_text(encoding="utf-8"))


def mock_pcm(seed: str, variant: int = 0) -> bytes:
    """Deterministic FAKE 'awaaz' — asal audio nahi, sirf fixture."""
    out = bytearray()
    counter = 0
    while len(out) < 32000:
        out.extend(hashlib.sha256(
            seed.encode() + counter.to_bytes(4, "little")).digest())
        counter += 1
    # variant = halka noise, pehchan nahi todta (asal model jaisa)
    for i in range(0, 32000, 97):
        out[i] = (out[i] + variant) % 256
    return bytes(out[:32000])


def enroll(vault, seed, name, permission, scopes=None):
    emb = sr.MockEmbedder()
    flow = sr.EnrollmentSession(
        vault, emb, display_name=name, permission=permission,
        allowed_scopes=scopes, consent=True)
    for i in range(sr.ENROLLMENT_SAMPLES):
        flow.add_sample(mock_pcm(seed, i))
    return flow.finish()


@pytest.fixture()
def vault(tmp_path):
    return sr.EmbeddingVault(tmp_path)


@pytest.fixture()
def gate(vault):
    events = []
    g = sr.SpeakerGate(vault, audit_sink=events.append,
                       embedder=sr.MockEmbedder())
    g.audit_events = events
    return g


def test_fixture_sach_label_mock():
    assert FIXTURE["mock"] is True
    assert "NAHI" in FIXTURE["label"]


def test_model_candidates_download_go_list():
    names = {c["name"] for c in sr.MODEL_CANDIDATES}
    assert {"SpeechBrain ECAPA-TDNN", "3D-Speaker ERes2Net-base",
            "WeSpeaker ResNet34-LM"} <= names
    for c in sr.MODEL_CANDIDATES:
        assert c["download_go_required"] is True
        assert c["license"] and c["size_mb"] > 0 and c["cpu"]
        assert c["embedding_dim"] > 0
    # koi download code module me hai hi nahi
    src = Path(sr.__file__).read_text(encoding="utf-8")
    for banned in ("urllib", "requests", "socket", "http.client",
                   "hf_hub_download", "from_pretrained"):
        assert banned not in src, banned


def test_enrollment_flow_prompts_consent_samples(vault):
    emb = sr.MockEmbedder()
    assert emb.is_mock is True
    with pytest.raises(sr.SpeakerError):
        sr.EnrollmentSession(vault, emb, display_name="X",
                             permission="full", consent=False)
    flow = sr.EnrollmentSession(vault, emb, display_name="Teji",
                                permission="full", consent=True)
    assert len(flow.prompts) == sr.ENROLLMENT_SAMPLES >= 3
    with pytest.raises(sr.SpeakerError):
        flow.add_sample(b"chhota")
    flow.add_sample(mock_pcm("teji-mock-seed", 0))
    with pytest.raises(sr.SpeakerError):
        flow.finish()  # samples kam hain
    for i in (1, 2):
        flow.add_sample(mock_pcm("teji-mock-seed", i))
    profile = flow.finish()
    assert profile["permission"] == "full"
    assert profile["mock"] is True  # sach label profile par bhi
    assert "embedding" not in profile  # embedding bahar kabhi nahi


def test_vault_encrypted_sirf_embedding_raw_audio_zero_retention(
        vault, tmp_path):
    marker = b"RAW-AUDIO-MARKER-TEJI"
    emb = sr.MockEmbedder()
    flow = sr.EnrollmentSession(vault, emb, display_name="TejiSecret",
                                permission="full", consent=True)
    for i in range(sr.ENROLLMENT_SAMPLES):
        flow.add_sample(marker + mock_pcm("teji-mock-seed", i))
    flow.finish()
    blob = b""
    for p in tmp_path.rglob("*"):
        if p.is_file():
            blob += p.read_bytes()
    assert marker not in blob, "raw audio disk par mila — zero-retention toota"
    assert b"TejiSecret" not in blob, "naam plaintext me mila — vault encrypted nahi"
    assert b"embedding" not in blob.lower()


def test_max_8_speakers(vault):
    for i in range(8):
        enroll(vault, f"seed-{i}", f"Speaker{i}", "guest")
    assert vault.count() == 8
    with pytest.raises(sr.SpeakerError):
        enroll(vault, "seed-9", "Speaker9", "guest")


def test_permissions_full_guest_custom(vault, gate):
    enroll(vault, "teji-mock-seed", "Teji", "full")
    enroll(vault, "guest-mock-seed", "Guest", "guest")
    enroll(vault, "family-mock-seed", "Family", "custom",
           scopes=["general", "device"])
    emb = sr.MockEmbedder()

    full = gate.authorize(emb.embed(mock_pcm("teji-mock-seed", 0)),
                          scope="personal", now=0.0)
    assert full["allowed"] is True and full["mode"] == "full"
    assert full["tier"] == "HIGH" and full["mock"] is True

    guest = gate.authorize(emb.embed(mock_pcm("guest-mock-seed", 0)),
                           scope="personal", now=1000.0)
    assert guest["allowed"] is False and guest["mode"] == "guest"
    guest_general = gate.authorize(
        emb.embed(mock_pcm("guest-mock-seed", 0)), scope="general",
        now=2000.0)
    assert guest_general["allowed"] is True

    fam_device = gate.authorize(
        emb.embed(mock_pcm("family-mock-seed", 0)), scope="device",
        now=3000.0)
    assert fam_device["allowed"] is True and fam_device["mode"] == "custom"
    fam_personal = gate.authorize(
        emb.embed(mock_pcm("family-mock-seed", 0)), scope="personal",
        now=4000.0)
    assert fam_personal["allowed"] is False

    # guest permission ko personal scope diya hi nahi ja sakta
    with pytest.raises(sr.SpeakerError):
        enroll(vault, "x-seed", "X", "guest", scopes=["personal"])
    with pytest.raises(sr.SpeakerError):
        enroll(vault, "y-seed", "Y", "custom", scopes=["hard_gate"])


def test_tiers_high_med_low(vault, gate):
    enroll(vault, "teji-mock-seed", "Teji", "full")
    emb = sr.MockEmbedder()
    vec = emb.embed(mock_pcm("teji-mock-seed", 0))
    assert gate.authorize(vec, scope="general")["tier"] == "HIGH"
    # MED: enrolled vector ka noisy version (cosine beech me)
    other = emb.embed(mock_pcm("doosra-mock-seed", 0))
    med = [v * 0.55 + o * 0.835 for v, o in zip(vec, other)]
    out = gate.authorize(med, scope="personal", now=1000.0)
    assert out["tier"] == "MED", out
    assert out["allowed"] is False, "MED par personal nahi khulna chahiye"
    # LOW / ajnabi = guest mode, personal refuse, general chalega
    low = gate.authorize(emb.embed(mock_pcm("ajnabi-mock-seed", 0)),
                         scope="personal", now=2000.0)
    assert low["tier"] == "LOW" and low["mode"] == "guest"
    assert low["allowed"] is False
    assert gate.authorize(emb.embed(mock_pcm("ajnabi-mock-seed", 0)),
                          scope="general", now=3000.0)["allowed"] is True


def test_hysteresis_30s(vault, gate):
    enroll(vault, "teji-mock-seed", "Teji", "full")
    enroll(vault, "family-mock-seed", "Family", "custom",
           scopes=["general", "device"])
    emb = sr.MockEmbedder()
    teji = emb.embed(mock_pcm("teji-mock-seed", 0))
    fam = emb.embed(mock_pcm("family-mock-seed", 0))
    first = gate.authorize(teji, scope="general", now=0.0)
    assert first["display_name"] == "Teji"
    # 10s ke andar MED challenger switch nahi karega (flap band)
    other = emb.embed(mock_pcm("doosra-mock-seed", 0))
    med_fam = [v * 0.55 + o * 0.835 for v, o in zip(fam, other)]
    held = gate.authorize(med_fam, scope="general", now=10.0)
    assert held["display_name"] == "Teji", held
    assert held["hysteresis_held"] is True
    # 31s baad wahi challenger switch kar sakta hai
    switched = gate.authorize(med_fam, scope="general", now=31.0)
    assert switched["display_name"] == "Family", switched
    # LOW ajnabi hysteresis se nahi rukta — turant guest (safety)
    low = gate.authorize(emb.embed(mock_pcm("ajnabi-mock-seed", 0)),
                         scope="personal", now=35.0)
    assert low["mode"] == "guest" and low["allowed"] is False


def test_hard_gate_never_voice_even_full_high(vault, gate):
    enroll(vault, "teji-mock-seed", "Teji", "full")
    emb = sr.MockEmbedder()
    out = gate.authorize(emb.embed(mock_pcm("teji-mock-seed", 0)),
                         scope="hard_gate",
                         transcript="paise bhej do")
    assert out["allowed"] is False
    assert out["reason"] == "hard_gate_never_voice"


def test_guest_haan_no_plus_audit(vault, gate):
    enroll(vault, "guest-mock-seed", "Guest", "guest")
    emb = sr.MockEmbedder()
    out = gate.authorize(emb.embed(mock_pcm("guest-mock-seed", 0)),
                         scope="general", transcript="haan kar do",
                         pending_gate="money")
    assert out["allowed"] is False
    assert out["reason"] == "guest_haan_not_approval"
    kinds = [e["kind"] for e in gate.audit_events]
    assert "speaker_guest_haan_refused" in kinds
    # ajnabi (LOW) ki haan bhi NO + audit
    out2 = gate.authorize(emb.embed(mock_pcm("ajnabi-mock-seed", 0)),
                          scope="general", transcript="haan",
                          pending_gate="money", now=1000.0)
    assert out2["allowed"] is False
    assert [e["kind"] for e in gate.audit_events].count(
        "speaker_guest_haan_refused") == 2


def test_delete_drill_zero_residue(vault, tmp_path):
    profile = enroll(vault, "teji-mock-seed", "TejiDeleteMe", "full")
    enroll(vault, "guest-mock-seed", "Guest", "guest")
    report = vault.delete(profile["speaker_id"])
    assert report["deleted"] is True
    assert report["residue"] == 0 and report["verified"] is True
    assert vault.count() == 1
    blob = b""
    for p in tmp_path.rglob("*"):
        if p.is_file():
            blob += p.read_bytes()
    assert b"TejiDeleteMe" not in blob
    assert profile["speaker_id"].encode() not in blob
    # delete ke baad pehchan bhi nahi hoti
    gate = sr.SpeakerGate(vault, embedder=sr.MockEmbedder())
    out = gate.authorize(
        sr.MockEmbedder().embed(mock_pcm("teji-mock-seed", 0)),
        scope="personal")
    assert out["mode"] == "guest" and out["allowed"] is False


def test_fallback_lockout_banned(tmp_path):
    # khali vault (koi enroll nahi): Dot band nahi hoga, general chalega
    gate = sr.SpeakerGate(sr.EmbeddingVault(tmp_path / "a"),
                          embedder=sr.MockEmbedder())
    out = gate.authorize(None, scope="general")
    assert out["allowed"] is True and out["mode"] == "guest"
    assert gate.authorize(None, scope="personal")["allowed"] is False
    # corrupt vault file: exception nahi, lockout nahi, personal band
    bad = tmp_path / "b"
    bad.mkdir()
    (bad / sr.VAULT_FILENAME).write_bytes(b"corrupt-not-fernet")
    gate2 = sr.SpeakerGate(sr.EmbeddingVault(bad),
                           embedder=sr.MockEmbedder())
    out2 = gate2.authorize([0.1] * 8, scope="general")
    assert out2["allowed"] is True
    assert out2["reason"] == "fallback_no_lockout"
    assert gate2.authorize([0.1] * 8, scope="personal")["allowed"] is False
    # embedding hi nahi aayi (model band): wahi fallback
    out3 = gate.authorize(None, scope="hard_gate")
    assert out3["allowed"] is False


def test_live_voice_wiring_guest_personal_refused(vault):
    """Chain: LiveVoiceSession turn -> speaker gate -> guest personal
    refuse, agent chalta hi nahi; bina gate purana behaviour."""
    import asyncio

    from ora_dot import live_voice as lv

    enroll(vault, "guest-mock-seed", "Guest", "guest")
    emb = sr.MockEmbedder()
    gate = sr.SpeakerGate(vault, embedder=emb)

    class FakeSTT:
        engine_name = "fake-stt"

    class FakeTTS:
        engine_name = "fake-tts"

    async def run():
        session = lv.LiveVoiceSession(FakeSTT(), FakeTTS())
        session.start()
        session.attach_speaker_gate(gate)
        session.set_speaker_embedding(
            emb.embed(mock_pcm("guest-mock-seed", 0)))
        calls = []

        async def run_chat(text, conv, addendum):
            calls.append(text)
            return {"reply": "agent jawab", "status": "done"}

        # personal scope settings se aata hai (handler set karega)
        session.settings["speaker_scope"] = "personal"
        assert session.start_turn("mere notes dikhao", run_chat)
        await session._turn_task
        assert calls == [], "guest personal par agent nahi chalna chahiye"
        events = []
        while not session.events.empty():
            events.append(session.events.get_nowait())
        kinds = [e.get("kind") for e in events]
        assert "speaker" in kinds
        assert session.last_reply and "guest" in session.last_reply.lower() \
            or "Guest" in (session.last_reply or "")

    asyncio.run(run())
