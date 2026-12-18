"""Raw directory-dump guard (Teji 2026-12-17 18:21).

User ne refined Scanner prompt manga, Dot ne reply me
C:\\Users\\tejis (2567 items) ki poori file list dump kar di.
Root: _list_dir unbounded entries deta tha, model copy kar deta
tha, reply guard me dump detection nahi thi.
"""
from ora_dot.reply_quality import apply_reply_quality
from ora_dot.tools import _list_dir


def _dump_reply(n=300):
    names = " ".join(f"file{i}.ps1" for i in range(n))
    return (f"Scanner prompt ready hai.\n\n"
            f"C:\\Users\\tejis ({n} items): {names}")


def test_raw_listing_dump_replaced_with_summary():
    clean, info = apply_reply_quality(_dump_reply())
    assert "file299.ps1" not in clean
    assert "300" in clean
    assert "Scanner prompt ready hai" in clean
    assert info and info.get("dump_trimmed")


def test_normal_reply_with_few_filenames_untouched():
    reply = "Files: agent.py, tools.py, config.py — teeno check ho gaye."
    clean, _info = apply_reply_quality(reply)
    assert clean == reply


def test_list_dir_caps_entries(tmp_path):
    for i in range(150):
        (tmp_path / f"f{i:03d}.txt").write_text("x")

    class S:
        workdir = str(tmp_path)

    out = _list_dir(None, S(), {"path": "."})
    assert out["ok"] is True
    assert out["total"] == 150
    assert len(out["entries"]) <= 100
    assert out["truncated"] is True
