# Multi-user gates G2–G6 — runbook (local taiyaari, merge lane ke baad)

> Status: LOCAL READY, kuch push/merge/deploy nahi hua. Merge lane
> #211–214 done hone par ye tree uske upar rebase karke draft PR.
> **Link bina leak proof kisi ko nahi** — §7 checklist poori pass
> hue bina pehla invite nahi jayega.

## Order (PC par, ek-ek karke, har step par ruk kar verify)

### G6 pehle — owner bootstrap (migration ko owner chahiye)
```powershell
python -m ora_dot.auth_v2.cli --db <data_dir>\ora.sqlite3 status
python -m ora_dot.auth_v2.cli --db <data_dir>\ora.sqlite3 bootstrap-owner
```
- Owner pehle se hai to bootstrap saaf mana karega.
- Password bhool jao to `recover-owner` (RECOVER type karna padega,
  saare owner session band, audit log me entry).
- Link/email se owner recovery kabhi nahi — sirf PC console.

### G2 — real-data migration (Dot BAND karke, Teji GO par)
```powershell
python -m ora_dot.multiuser_migration --db <data_dir>\ora.sqlite3 plan
python -m ora_dot.multiuser_migration --db <data_dir>\ora.sqlite3 apply `
  --backup-dir <data_dir>\backups-g2 --confirm-owner-id <plan wala id>
python -m ora_dot.multiuser_migration --db <data_dir>\ora.sqlite3 verify
```
- Plan dry-run hai, kuch likhta nahi. Unknown table dikhe to ruk jao,
  pehle decide karo wo user-scoped hai ya owner-only.
- Apply: master backup + sha256 manifest → user_id migration
  (purana data owner ke naam) → mu_notes merge → verify. Kuch bhi
  mismatch = FAIL + rollback command print.
- Rollback: `... rollback --backup <file> --confirm ROLLBACK`
  (current state ki backup pehle banti hai).
- Sach: `memory_items.key` abhi bhi globally UNIQUE hai — member
  owner wali key dobara nahi bana sakta. Table rebuild alag GO.
- Member chat abhi bhi temporary hai jab tak conversations par
  user_id ke saath chat persist wiring alag se na ho — migration
  column lagata hai, chat flow nahi badalta.

### G4 — tunnel IP lockout rule
- Default: koi proxy trusted nahi, forwarded header ignore.
- `local.env` me VPS ka Tailscale address daalo jahan se Caddy PC
  ko connect karta hai (exact IP Teji/PC par verify karke):
  `ORA_DOT_TRUSTED_PROXIES=<vps-tailscale-ip>`
- Uske baad rate-limit asal client IP par lagta hai. Ek user ke
  5 galat login sirf usi account ko lock karte hain; poora tunnel
  25 spray failures par lock hota hai.
- Galat IP daala to koi trusted nahi hoga (fail closed) — lockout
  shared bucket par rahega, bypass nahi hoga.

### G5 — encrypted backup
```powershell
python -m ora_dot.multiuser_backup --data-dir <data_dir> set-passphrase
python -m ora_dot.multiuser_backup --data-dir <data_dir> status
python -m ora_dot.multiuser_backup --data-dir <data_dir> run
```
- Passphrase 12+ character, getpass se, 0600 file sirf PC par.
  Password manager me likh lo — bhool gaye to backup nahi khulega.
- Daily backup apne aap (scheduler thread, restore-test turant,
  30 din retention). Backup folder default
  `<data_dir>\backups-multiuser`, `ORA_DOT_MU_BACKUP_DIR` se badlo.
  **Backup ko PC se alag jagah copy karna Teji ka kaam hai** —
  disk kharab hui to PC wala backup bhi gaya.
- Restore hamesha staging me:
  `... restore --file <backup> --to <staging-folder>` phir Dot band
  karke haath se swap. Deleted user restore par wapas nahi aata.
- Delete ka matlab: live data turant gaya, encrypted backups me
  zyada-se-zyada 30 din reh sakta hai. User ko pehle din batao.

### G3 — login / invite page
- Invite link admin panel se: `<public_url>/invite#token=...`
  (24h, one-time). Reset link: `/reset#token=...` (30 min).
- Token fragment me hai, server log me nahi jata, page khulte hi
  URL se strip ho jata hai.
- Member seedha `/` khole to pairing page aayega — use hamesha
  `/login` wala link do. Login ke baad app shell milta hai, data
  sirf apna.

## 7. Leak proof checklist (link dene se pehle, merged build par)
1. Draft PR merge (Teji per-PR GO) + PC deploy + health/UI verify.
2. G6 bootstrap, G2 plan→apply→verify (backup file haath me check).
3. G4 trusted proxy set + ek member test account invite se banao.
4. G5 passphrase set + `run` + `restore-test` pass.
5. Suite chalao:
   ```powershell
   python -m pytest tests/test_multiuser_leak_proof.py `
     tests/test_multiuser_gates_g2_g6.py -q
   $env:ORA_DOT_LEAK_PROOF_LIVE_URL="https://dot.auremcto.com"
   $env:ORA_DOT_LEAK_MEMBER_NAME="<test member>"
   $env:ORA_DOT_LEAK_MEMBER_PASSWORD="<us ka password>"
   python -m pytest tests/test_multiuser_leak_proof.py -q -k live
   ```
6. Haath se: member phone par login, owner ki chat/note/file maango
   (chat me bhi), admin panel kholne ki koshish, dusre member ka
   note — sab 404/mana. Owner ka apna kaam pehle jaisa chale.
7. Sab pass tabhi pehla asal invite. Ek bhi fail = link nahi,
   pehle fix + dobara proof.

## Teji ke faisle jo baki hain
- Trusted proxy exact IP (VPS Tailscale) verify karke local.env.
- Backup passphrase khud set karna + password manager me likhna.
- Backup copy PC se bahar kahan jayegi (dusri disk/cloud folder).
- G2 migration ka time window (Dot band rahega utni der).
- Member chat persist kab chahiye (abhi temporary hai).
