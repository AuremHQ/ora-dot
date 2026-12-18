"""Owner bootstrap / recovery from the local console — G6.

Run on the owner's own computer, where the database file lives:

    # Pehli baar (owner nahi hai to hi chalega):
    python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 bootstrap-owner

    # Owner lock ho gaya / password bhool gaya:
    python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 recover-owner

    # Haalat dekho (koi secret nahi):
    python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 status

    python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 create-invite

Rules:
- Password getpass se (kabhi argv/env/log nahi), do baar confirm.
- bootstrap-owner sirf tab jab owner hai hi nahi; owner pehle se hai
  to saaf mana — galti se dusra owner kabhi nahi banta.
- recover-owner pehle maujooda owner dikhata hai aur RECOVER type
  karwana padta hai; password badalte hi owner ke saare session +
  reset token revoke. Naam kisi member se takraye to saaf error.
- Dono audit log me likhte hain (auth_v2_audit_events, bina secret).
- Network route koi nahi hai: DB file haath me hona hi proof hai,
  desktop-token wala hi trust model. Link/email se owner recovery
  kabhi nahi hogi — jiske haath link laga wo owner ban jata.
"""

import argparse
import getpass
import json
import sys
from pathlib import Path

from .service import AuthError, AuthService, ValidationError


def recover_owner(db_path, name, password) -> dict:
    return AuthService(Path(db_path)).recover_owner(name, password)


def _ask_password() -> str | None:
    password = getpass.getpass("Owner password (10+ chars): ")
    confirm = getpass.getpass("Repeat password: ")
    if password != confirm:
        print("passwords do not match", file=sys.stderr)
        return None
    return password


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ora_dot.auth_v2.cli")
    parser.add_argument("--db", required=True,
                        help="path to ora.sqlite3 in the data dir")
    sub = parser.add_subparsers(dest="command", required=True)
    boot = sub.add_parser(
        "bootstrap-owner",
        help="create the FIRST owner (fails if an owner exists)")
    boot.add_argument("--name", default=None)
    rec = sub.add_parser(
        "recover-owner",
        help="reset the owner password and revoke all sessions "
             "(local console only)")
    rec.add_argument("--name", default=None)
    sub.add_parser("status", help="owner/users/sessions, no secrets")
    sub.add_parser("create-invite",
                   help="print a one-time 24h invite token")
    args = parser.parse_args(argv)

    svc = AuthService(Path(args.db))
    try:
        if args.command == "status":
            print(json.dumps(svc.owner_status(), indent=2))
            return 0
        if args.command == "bootstrap-owner":
            status = svc.owner_status()
            if status["owner_exists"]:
                print("an owner already exists "
                      f"({status['owner']['name']}, id "
                      f"{status['owner']['id']}) — bootstrap "
                      "will not run. If you forgot the password, run "
                      "recover-owner.", file=sys.stderr)
                return 1
            name = args.name or input("Owner name: ").strip()
            password = _ask_password()
            if password is None:
                return 2
            user = svc.bootstrap_owner(name, password)
            print(f"owner ready: {user['name']} (id {user['id']}). "
                  "Now create an invite: create-invite or the admin panel.")
            return 0
        if args.command == "recover-owner":
            status = svc.owner_status()
            if status["owner_exists"]:
                print(f"Existing owner: {status['owner']['name']} "
                      f"(id {status['owner']['id']}). Password "
                      "will change and ALL owner sessions will be revoked."
                      "")
                if input("Are you sure? type RECOVER: ").strip() != "RECOVER":
                    print("stopped; nothing changed", file=sys.stderr)
                    return 2
            name = args.name or input("Owner name: ").strip()
            password = _ask_password()
            if password is None:
                return 2
            user = svc.recover_owner(name, password)
            print(f"owner ready: {user['name']} (id {user['id']}); "
                  "all old sessions revoked")
            return 0
        if args.command == "create-invite":
            owners = [u for u in svc.list_users(_owner_id(svc))
                      if u["role"] == "owner"]
            invite = svc.create_invite(owners[0]["id"])
            print(invite["token"])
            print(f"one-time, expires {invite['expires_at']}. "
                  "Link: <public_url>/invite#token=<token above>",
                  file=sys.stderr)
            return 0
    except (AuthError, ValidationError) as e:
        print(str(e), file=sys.stderr)
        return 1
    return 2


def _owner_id(svc: AuthService) -> int:
    row = svc._conn().execute(
        "SELECT id FROM auth_v2_users WHERE role='owner'"
        " ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise AuthError("no owner yet — run bootstrap-owner first")
    return row[0]


if __name__ == "__main__":
    raise SystemExit(main())
