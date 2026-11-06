"""Guard against a tool-transport bug: a regex word boundary typed as backslash-b can arrive in a
file as a literal backspace byte (0x08), silently breaking the regex. Fail on any stray control
character in tracked or untracked text files."""

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".sh", ".html", ".toml", ".txt", ".sql"}
ALLOWED = {9, 10, 13}  # tab, newline, carriage return


def _candidate_files():
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return [REPO / f for f in out if Path(f).suffix in TEXT_SUFFIXES]


def test_no_stray_control_characters():
    offenders = []
    for path in _candidate_files():
        if not path.is_file():
            continue
        data = path.read_bytes()
        bad = sorted({c for c in data if c < 32 and c not in ALLOWED})
        if bad:
            offenders.append(f"{path.relative_to(REPO)}: bytes {bad}")
    assert not offenders, "control characters found (is a regex backslash-b a backspace?):\n" + (
        "\n".join(offenders)
    )
