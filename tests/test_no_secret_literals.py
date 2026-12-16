"""A scanner reads `whsec_` followed by base64 as a real signing secret, so no tracked file may hold one."""

import re
import subprocess
from pathlib import Path

from fake_secret import fake_whsec

ROOT = Path(__file__).resolve().parents[1]
PATTERN = re.compile(r"whsec_[A-Za-z0-9+/=]{8,}")
# Paths allowed to hold a literal. Add one only with a comment that says why. Empty on purpose.
ALLOWLIST: frozenset[str] = frozenset()


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)  # noqa: S607
    return [name for name in out.stdout.decode().split("\0") if name]


def test_no_tracked_file_holds_a_contiguous_webhook_secret():
    found = []
    for name in tracked_files():
        path = ROOT / name
        if name in ALLOWLIST or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="ignore")
        found += [f"{name}:{text.count(chr(10), 0, m.start()) + 1}" for m in PATTERN.finditer(text)]
    assert found == [], f"Build webhook secrets at run time with fake_secret.fake_whsec: {found}"


def test_the_helper_makes_a_secret_in_the_sent_form():
    secret = fake_whsec("example-label")
    assert PATTERN.fullmatch(secret)
    assert secret == fake_whsec("example-label")
