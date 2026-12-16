"""Owner recovery from the local console — the only recovery path.

Run on the owner's own computer, where the database file lives:

    python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 recover-owner
    python -m ora_dot.auth_v2.cli --db <data_dir>/ora.sqlite3 create-invite

The password is read with getpass (never argv, never env, never
logged). There is deliberately no network route to recovery:
holding the DB file locally is the proof of ownership, the same
trust model as the desktop-token file in access.py.
"""

import argparse
import getpass
import sys
from pathlib import Path

from .service import AuthError, AuthService, ValidationError


def recover_owner(db_path, name, password) -> dict:
    return AuthService(Path(db_path)).recover_owner(name, password)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ora_dot.auth_v2.cli")
    parser.add_argument("--db", required=True,
                        help="path to ora.sqlite3 in the data dir")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("recover-owner",
                         help="create the owner, or reset the owner "
                              "password and revoke all sessions")
    rec.add_argument("--name", default=None)
    sub.add_parser("create-invite",
                   help="print a one-time 24h invite token")
    args = parser.parse_args(argv)

    svc = AuthService(Path(args.db))
    try:
        if args.command == "recover-owner":
            name = args.name or input("Owner name: ").strip()
            password = getpass.getpass("New owner password (min 10): ")
            confirm = getpass.getpass("Repeat password: ")
            if password != confirm:
                print("passwords do not match", file=sys.stderr)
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
            print(f"one-time, expires {invite['expires_at']}",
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
        raise AuthError("no owner yet — run recover-owner first")
    return row[0]


if __name__ == "__main__":
    raise SystemExit(main())
