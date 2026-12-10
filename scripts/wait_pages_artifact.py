"""Wait for this run's uploaded Pages artifact to appear in the REST API."""
from __future__ import annotations

import json
import os
import re
import sys
from time import sleep as _sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def wait_for_artifact(repository, run_id, artifact_id, token, *, opener=urlopen, sleep=_sleep):
    """Require an exact, unexpired github-pages artifact in the current run."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(repository)):
        raise ValueError("GITHUB_REPOSITORY must identify an owner/repository")
    if not re.fullmatch(r"[1-9][0-9]*", str(run_id)):
        raise ValueError("GITHUB_RUN_ID must be a positive integer")
    if not re.fullmatch(r"[1-9][0-9]*", str(artifact_id)):
        raise ValueError("ARTIFACT_ID is missing or invalid; check the Pages upload output")
    if not token or any(char in str(token) for char in "\r\n"):
        raise ValueError("GH_TOKEN is missing or invalid; Actions read access is required")
    run_id, artifact_id = str(run_id), str(artifact_id)
    request = Request(
        f"https://api.github.com/repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100",
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "livevideo-pages-artifact-check"},
    )
    reason = "the expected artifact is not visible"
    for attempt in range(1, 7):
        try:
            with opener(request, timeout=30) as response:
                payload = json.load(response)
            artifacts = payload.get("artifacts") if isinstance(payload, dict) else None
            if not isinstance(artifacts, list):
                reason = "the GitHub artifacts response is invalid"
            elif any(isinstance(item, dict) and str(item.get("id")) == artifact_id
                     and item.get("name") == "github-pages" and item.get("expired") is False
                     for item in artifacts):
                return {"pages_artifact_ready": True, "artifact_id": int(artifact_id),
                        "run_id": int(run_id), "attempts": attempt}
            else:
                reason = "the exact unexpired github-pages artifact is not visible"
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise RuntimeError(
                    f"Cannot list this run's Pages artifact (HTTP {exc.code}); check GH_TOKEN and actions: read permission"
                ) from None
            reason = f"the GitHub artifacts request returned HTTP {exc.code}"
        except (OSError, UnicodeError, ValueError):
            # Avoid logging response bodies or exception messages that could
            # contain credentials supplied by a transport or test double.
            reason = "the GitHub artifacts request or JSON response could not be read"
        if attempt < 6:
            sleep(5)
    raise RuntimeError(
        f"Pages artifact {artifact_id} was not ready in workflow run {run_id} after 6 checks: {reason}"
    )


def main():
    try:
        result = wait_for_artifact(
            os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_RUN_ID", ""),
            os.environ.get("ARTIFACT_ID", ""), os.environ.get("GH_TOKEN", ""),
        )
    except (ValueError, RuntimeError) as exc:
        print("Pages artifact readiness check failed: " + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
