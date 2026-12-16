"""Phase 4+5: admin panel, encrypted backup, hardening.

Deliberately a NEW package: Phase 0-3 (auth/users/isolation) are being
built in parallel lanes, so nothing here edits main.py, App.tsx or any
existing module. Integration = mount ``api.build_admin_router(...)``
with the Phase 0-3 implementations of the interfaces in
``interfaces.py``. Until then the SQLite reference store in ``store.py``
implements those interfaces so every rule below is really tested, not
mocked away. See docs/phase45-admin-backup-hardening.md.
"""

from .interfaces import (  # noqa: F401
    ChatReader,
    SessionRevoker,
    UsageReader,
    UserDataPort,
    UserRecord,
    UserStore,
)
from .service import AdminError, AdminService  # noqa: F401
