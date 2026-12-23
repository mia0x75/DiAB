#!/usr/bin/env python3
"""Offline regression test for the polling loop in .github/workflows/trigger.yml."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/trigger.yml"
REPOS = ROOT / ".github/workflows/repos.json"
FAKE_GH = Path(__file__).with_name("fake_gh.py")


def release_script():
    text = WORKFLOW.read_text()
    match = re.search(
        r"(?ms)^      - name: check for new releases\n"
        r"        id: check-releases\n"
        r"        run: \|\n(.*?)^      - name: trigger build\n",
        text,
    )
    assert match, "run block not found in trigger.yml"
    return textwrap.dedent(match.group(1))


def main():
    roadrunner = next(
        repo for repo in json.loads(REPOS.read_text())
        if repo["owner"] == "roadrunner-server" and repo["repo"] == "roadrunner"
    )
    major, minor, patch = map(int, roadrunner["version"][1:].split("."))
    newer_roadrunner_version = f"v{major}.{minor}.{patch + 1}"

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / ".github/workflows").mkdir(parents=True)
        (tmp / ".github/workflows/repos.json").write_bytes(REPOS.read_bytes())
        check = tmp / "check.sh"
        check.write_text("#!/bin/bash\n" + release_script())
        gh = tmp / "gh"
        gh.write_text(
            "#!/bin/bash\n"
            f'exec python3 "{FAKE_GH}" "$@"\n'
        )
        gh.chmod(0o755)
        out = tmp / "out"

        def run(fail=None, update=None, value=None):
            out.write_text("")
            env = {
                **os.environ,
                "PATH": f"{tmp}:" + os.environ["PATH"],
                "REPOS": str(tmp / ".github/workflows/repos.json"),
                "GITHUB_OUTPUT": str(out),
                "FAIL_REPO": fail or "",
                "UPDATE_REPO": update or "",
                "UPDATE_VALUE": value or "",
            }
            subprocess.run(["bash", str(check)], cwd=tmp, env=env,
                           check=True, capture_output=True, text=True)
            return dict(line.split("=", 1) for line in
                        out.read_text().splitlines() if "=" in line)

        assert run() == {}, "unchanged versions must not dispatch"
        result = run(update="hexojs/hexo-cli", value="v4.3.3")
        assert result["eventType"] == "Auto Build hexo", result
        # RoadRunner's old date-based tags are not release versions anymore.
        assert run(update="roadrunner-server/roadrunner",
                   value="v2025.1.15") == {}, "date-based RoadRunner tags must be ignored"
        result = run(update="roadrunner-server/roadrunner",
                     value=newer_roadrunner_version)
        assert result["eventType"] == "Auto Build roadrunner", result
        # A failed upstream query must not hide later updates.
        result = run(fail="dolthub/dolt", update="hexojs/hexo-cli",
                     value="v4.3.3")
        assert result["eventType"] == "Auto Build hexo", result
        # Commit hashes are not versions; a new hash must dispatch.
        result = run(update="Wind4/vlmcsd", value="0000000" + "0" * 33)
        assert result["eventType"] == "Auto Build vlmcsd", result
        print("trigger selection: PASS")


if __name__ == "__main__":
    main()
