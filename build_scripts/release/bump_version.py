"""Moves the source to its next version: number, lock file, changelog.

Run by the Release workflow, once to build the packages and again to commit
what they were built from, so the same commit must always give the same result.
Leaves the release's notes in dist/release-notes.md.
"""

import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASE_COMMIT = r"^chore.*: release [0-9]"
SECTIONS = {
    "feat": "Features",
    "fix": "Bug Fixes",
    "perf": "Performance Improvements",
    "docs": "Documentation",
}


def _run(*command: str) -> str:
    return subprocess.run(
        command, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True
    ).stdout.strip()


def release_notes(subjects: list[str]) -> str:
    """Group conventional commit subjects by type; types users never notice are left out."""
    found: dict[str, list[str]] = {kind: [] for kind in SECTIONS}
    for subject in subjects:
        match = re.match(r"(\w+)(?:\([^)]*\))?!?: (.+)", subject)
        if match and match[1] in found:
            # Numbers from PiKaraoke's pull requests would link to the wrong repository.
            found[match[1]].append(re.sub(r" \(#\d+\)$", "", match[2]))
    return "\n\n".join(
        f"### {SECTIONS[kind]}\n\n" + "\n".join(f"- {line}" for line in lines)
        for kind, lines in found.items()
        if lines
    )


def main(bump: str) -> None:
    last_release = _run("git", "log", "-1", "-E", f"--grep={RELEASE_COMMIT}", "--format=%H")
    subjects = _run("git", "log", "--format=%s", f"{last_release}..HEAD").splitlines()
    notes = release_notes(subjects)

    # --frozen: only a uv of the version that wrote the lock file would leave the
    # rest of it alone, so Ganja's own entry is changed here instead.
    version = _run("uv", "version", "--frozen", "--short", "--bump", bump)
    lock = ROOT / "uv.lock"
    lock.write_text(
        re.sub(r'(name = "ganja"\nversion = )"[^"]+"', rf'\1"{version}"', lock.read_text())
    )
    (ROOT / "ganja/version.py").write_text(f'__version__ = "{version}"\n')

    changelog = ROOT / "ganja/CHANGELOG.md"
    title, older = changelog.read_text().split("\n", 1)
    changelog.write_text(f"{title}\n\n## {version} ({date.today()})\n\n{notes}\n{older}")

    (ROOT / "dist").mkdir(exist_ok=True)
    (ROOT / "dist/release-notes.md").write_text(notes + "\n")
    print(version)


if __name__ == "__main__":
    main(sys.argv[1])
