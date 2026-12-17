"""Clone approval quoting + raw tool JSON leak (Teji screenshot 2026-12-16).

Live failure: approval card command
  git clone --depth 1 https://github.com/AuremHQ/ora-dot.git 'C:\\Users\\tejis\\ora-dot'
cmd.exe (shell auto) single-quote ko quote nahi manta — quote path ka
hissa ban gaya: fatal: could not create leading directories of
"'C:\\Users\\tejis\\ora-dot'": Invalid argument.
Saath me model ka raw {"name": "shell", "arguments": {...}} JSON
chat me dikh gaya.
"""

import sys
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from ora_dot import capability_routing as cr


def test_clone_command_quoting_matches_its_shell(tmp_path):
    action = cr.clone_approval_action(
        "https://github.com/AuremHQ/ora-dot repo clone karke scan karo",
        workdir=tmp_path,
    )
    assert action is not None
    command = action["args"]["command"]
    # Single-quoted path sirf PowerShell me sahi hai; auto/cmd me
    # quote literal path ban jata hai (live Invalid argument).
    if "'" in command:
        assert action["args"].get("shell") == "powershell", command
    assert "AuremHQ/ora-dot" in command
    assert str(tmp_path) in command


def test_clone_windows_path_not_single_quoted_for_cmd():
    # Windows workdir par bhi wahi rule: ya double quote, ya shell
    # explicitly powershell. POSIX shlex.quote + auto shell = bug.
    action = cr.clone_approval_action(
        "AuremHQ/ora-dot clone karo",
        workdir=PureWindowsPath(r"C:\Users\tejis"),
    )
    assert action is not None
    command = action["args"]["command"]
    # POSIX test runner par Path forward-slash bana deta hai, asal
    # Windows par backslash aata hai — dono me rule ek hi hai.
    assert ("C:\\Users\\tejis\\ora-dot" in command
            or "C:/Users/tejis/ora-dot" in command)
    if "'" in command:
        assert action["args"].get("shell") == "powershell", command


def test_existing_nonempty_folder_is_never_overwritten(tmp_path):
    dest = tmp_path / "ora-dot"
    dest.mkdir()
    (dest / "keep.txt").write_text("mera kaam", encoding="utf-8")
    action = cr.clone_approval_action(
        "AuremHQ/ora-dot clone karke scan karo", workdir=tmp_path)
    assert action is not None
    # Clone approval nahi khulna chahiye — folder pehle se hai.
    assert action.get("existing") is True
    assert "command" not in action.get("args", {})
    assert (dest / "keep.txt").read_text(encoding="utf-8") == "mera kaam"


def test_raw_shell_tool_json_never_shows_in_chat():
    from ora_dot import agent

    raw = ('{"name": "shell", "arguments": {"command": '
           '"git clone --depth 1 https://github.com/AuremHQ/ora-dot.git '
           'C:\\\\Users\\\\tejis\\\\ora-dot", "cwd": "C:\\\\Users\\\\tejis", '
           '"shell": "powershell", "timeout_s": 300}}')
    cleaned = agent.sanitize_user_reply(raw)
    assert '"name"' not in cleaned
    assert "git clone" not in cleaned
    assert "arguments" not in cleaned
