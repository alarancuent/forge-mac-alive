#!/usr/bin/env python3
"""The outside watcher of the forge Mac (forge-core, owner rulings R32-D72 / R32-D73).

COPIED into the owner's PUBLIC GitHub repo (see README.md there); the scheduled workflow
``.github/workflows/mac-alive-watch.yml`` runs it every 30 minutes. Standard library only.

The Mac commits ``alive/mac.json`` (``{"alive_at": "<UTC time>"}``) every 5 minutes. This
script reads it through the contents API and compares it with now:

* older than ``STALE_AFTER_MINUTES`` (default 15) -> ONE Telegram message ("silent since ..."),
  then nothing more while it stays stale;
* fresh again after a stale message -> ONE Telegram message ("alive again ...");
* the file cannot be read -> counted; stale only after TWO failed runs in a row (one message).

State lives in ``alive/watch-state.json`` in the same repo (status + read failures), written
only when it changes, after the Telegram message went out: a refused send exits 1 and leaves
the state as it was, so the next run sends again. Tokens are read from the environment and
never printed; Telegram's address carries the bot token (its API's design), so an error prints
only the HTTP status, never the address or the exception text.

Environment: GITHUB_REPOSITORY, GITHUB_TOKEN, GITHUB_REF_NAME (default main),
TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, STALE_AFTER_MINUTES (optional), ALIVE_PATH and
STATE_PATH (optional).
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

Http = Callable[[str, str, dict[str, str], "bytes | None"], tuple[int, bytes]]

API = "https://api.github.com"
DEFAULT_ALIVE = "alive/mac.json"
DEFAULT_STATE = "alive/watch-state.json"
FAILURES_BEFORE_STALE = 2


def urllib_http(
    method: str, url: str, headers: dict[str, str], body: bytes | None
) -> tuple[int, bytes]:
    """One HTTP call. Never raises: a network failure is status 0. The URL is never printed."""
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""
    except (urllib.error.URLError, OSError):
        return 0, b""


def _minute(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def _parse(text: str) -> datetime:
    at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=UTC)


class Repo:
    """The two small files, through the contents API with the workflow's GITHUB_TOKEN."""

    def __init__(self, http: Http, repo: str, token: str, branch: str) -> None:
        self._http = http
        self._repo = repo
        self._branch = branch
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "mac-alive-watch",
        }

    def _url(self, path: str) -> str:
        return f"{API}/repos/{self._repo}/contents/{path}"

    def read(self, path: str) -> tuple[int, Any, str | None]:
        """(status, parsed JSON content or None, sha or None)."""
        status, raw = self._http(
            "GET", f"{self._url(path)}?ref={self._branch}", self._headers, None
        )
        if status != 200:
            return status, None, None
        try:
            doc = json.loads(raw)
            content = json.loads(base64.b64decode(doc["content"]).decode())
            return status, content, str(doc.get("sha") or "") or None
        except (ValueError, KeyError, TypeError):
            return -1, None, None

    def write(self, path: str, content: Mapping[str, Any], sha: str | None, message: str) -> int:
        payload: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(
                (json.dumps(dict(content), sort_keys=True) + "\n").encode()
            ).decode(),
            "branch": self._branch,
        }
        if sha:
            payload["sha"] = sha
        status, _ = self._http(
            "PUT", self._url(path), {**self._headers, "Content-Type": "application/json"},
            json.dumps(payload).encode(),
        )  # fmt: skip
        return status


def decide(
    state: Mapping[str, Any], alive_at: datetime | None, now: datetime, stale_after: timedelta
) -> tuple[dict[str, Any], str | None]:
    """The next state and the one message to send (or None). ``alive_at`` None = unreadable."""
    status = str(state.get("status", "ok"))
    failures = int(state.get("read_failures", 0))
    if alive_at is None:
        failures += 1
        new = {**state, "status": status, "read_failures": failures}
        if failures >= FAILURES_BEFORE_STALE and status != "stale":
            new["status"] = "stale"
            new["stale_since"] = _minute(now)
            return new, (
                f"forge Mac: cannot read the Mac's alive file ({failures} runs in a row); "
                "treating the Mac as silent."
            )
        return new, None
    age = now - alive_at
    if age > stale_after:
        new = {**state, "status": "stale", "read_failures": 0, "last_alive_at": _minute(alive_at)}
        if status != "stale":
            new["stale_since"] = _minute(now)
            minutes = int(age.total_seconds() // 60)
            return new, (
                f"forge Mac: silent since {_minute(alive_at)} ({minutes} min). The Mac's kind "
                "cluster is production: check power, login and Docker."
            )
        return new, None
    new = {"status": "ok", "read_failures": 0, "last_alive_at": _minute(alive_at)}
    if status == "stale":
        since = state.get("last_alive_at")
        silent = ""
        if isinstance(since, str):
            minutes = int((alive_at - _parse(since)).total_seconds() // 60)
            silent = f" after about {minutes} min silent (last seen {since})"
        return new, f"forge Mac: alive again at {_minute(alive_at)}{silent}."
    return new, None


def _key(state: Mapping[str, Any]) -> tuple[str, int]:
    """What decides a write: the status and the failure count. A fresh timestamp on a quiet
    run changes neither, so a healthy Mac costs the repo no watcher commit."""
    return str(state.get("status", "ok")), int(state.get("read_failures", 0))


def send_telegram(http: Http, bot_token: str, chat_id: str, text: str) -> int:
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    status, _ = http(
        "POST", f"https://api.telegram.org/bot{bot_token}/sendMessage",
        {"Content-Type": "application/json"}, body,
    )  # fmt: skip
    return status


def run(env: Mapping[str, str], *, http: Http, now: datetime) -> int:
    missing = [
        name
        for name in ("GITHUB_REPOSITORY", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
        if not env.get(name)
    ]
    if missing:
        print(f"mac-alive-watch: missing environment: {', '.join(missing)}", file=sys.stderr)
        return 2
    stale_after = timedelta(minutes=float(env.get("STALE_AFTER_MINUTES") or 15))
    alive_path = env.get("ALIVE_PATH") or DEFAULT_ALIVE
    state_path = env.get("STATE_PATH") or DEFAULT_STATE
    repo = Repo(
        http, env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"], env.get("GITHUB_REF_NAME") or "main"
    )

    status, alive, _sha = repo.read(alive_path)
    alive_at: datetime | None = None
    if status == 200 and isinstance(alive, dict) and isinstance(alive.get("alive_at"), str):
        try:
            alive_at = _parse(alive["alive_at"])
        except ValueError:
            alive_at = None
    if alive_at is None:
        print(f"mac-alive-watch: cannot read {alive_path} (HTTP {status})")

    state_status, state, state_sha = repo.read(state_path)
    if state_status not in (200, 404):
        print(f"mac-alive-watch: cannot read {state_path} (HTTP {state_status}); exit 1")
        return 1
    current: dict[str, Any] = dict(state) if isinstance(state, dict) else {}
    new, message = decide(current, alive_at, now, stale_after)
    seen = _minute(alive_at) if alive_at else "unreadable"
    print(f"mac-alive-watch: {now:%Y-%m-%dT%H:%MZ} alive_at={seen} status={new['status']}")

    if message is not None:
        sent = send_telegram(http, env["TELEGRAM_BOT_TOKEN"], env["TELEGRAM_CHAT_ID"], message)
        if sent != 200:
            print(
                f"mac-alive-watch: Telegram refused the message (HTTP {sent}); state kept, exit 1"
            )
            return 1
        print(f"mac-alive-watch: sent: {message}")
    if _key(new) != _key(current):
        wrote = repo.write(state_path, new, state_sha, f"watch state: {new['status']}")
        if wrote not in (200, 201):
            print(f"mac-alive-watch: could not save {state_path} (HTTP {wrote}); exit 1")
            return 1
    return 0


def main() -> int:
    return run(os.environ, http=urllib_http, now=datetime.now(UTC))


if __name__ == "__main__":
    sys.exit(main())
