import os
import sqlite3
import sys

sys.path.insert(0, "backend")
from ora_dot import multiuser_migration as mig


def test_atomic_restore_retries_transient_winerror5(tmp_path, monkeypatch):
    db = tmp_path/"ora.sqlite3"; backup = tmp_path/"backup.sqlite3"
    for p,val in [(db,"old"),(backup,"new")]:
        c=sqlite3.connect(str(p)); c.execute("CREATE TABLE t(v TEXT)"); c.execute("INSERT INTO t VALUES(?)",(val,)); c.commit(); c.close()
    real=os.replace; calls={"n":0}
    def flaky(src,dst):
        calls["n"]+=1
        if calls["n"]<=2: raise PermissionError(5,"Access is denied")
        return real(src,dst)
    monkeypatch.setattr(mig.os,"replace",flaky)
    monkeypatch.setattr(mig.time,"sleep",lambda s:None)
    mig._atomic_restore(db,backup)
    c=sqlite3.connect(str(db)); assert c.execute("SELECT v FROM t").fetchone()[0]=="new"; c.close()
    assert calls["n"]==3

def test_atomic_restore_permanent_lock_still_refuses(tmp_path, monkeypatch):
    import pytest
    from ora_dot.user_wall import MigrationError
    db = tmp_path/"ora.sqlite3"; backup = tmp_path/"backup.sqlite3"
    db.write_bytes(b"old"); backup.write_bytes(b"new")
    def locked(src,dst): raise PermissionError(5,"Access is denied")
    monkeypatch.setattr(mig.os,"replace",locked)
    monkeypatch.setattr(mig.time,"sleep",lambda s:None)
    with pytest.raises(MigrationError, match="REFUSE"):
        mig._atomic_restore(db,backup)
    assert db.read_bytes()==b"old"
