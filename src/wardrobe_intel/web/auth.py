"""Single-user web login: one username and a password hash in the workspace.

``<workspace>/web-auth.json`` holds the username and a Werkzeug password hash
(scrypt with a random salt); the plain password is never stored. The file is
re-read on every login, so changing or clearing it takes effect immediately.
The access token keeps working as a fallback (scripts, private networks).
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

AUTH_FILE = "web-auth.json"
USERNAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MIN_PASSWORD = 8


class AuthError(ValueError):
    """Invalid username/password or unreadable auth file."""


def auth_path(workspace: Path) -> Path:
    return Path(workspace) / AUTH_FILE


def load_auth(workspace: Path) -> dict | None:
    """The configured login, or ``None`` when absent or unreadable."""
    path = auth_path(workspace)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("username"), str)
        or not isinstance(data.get("password_hash"), str)
    ):
        return None
    return data


def check_login(workspace: Path, username: str, password: str) -> str | None:
    """Return the configured username when the credentials match, else ``None``."""
    auth = load_auth(workspace)
    if auth is None:
        return None
    # Check the password even when the username is wrong: no timing shortcut.
    try:
        password_ok = check_password_hash(auth["password_hash"], password)
    except (ValueError, TypeError):
        password_ok = False
    user_ok = hmac.compare_digest(username.encode("utf-8"), auth["username"].encode("utf-8"))
    return auth["username"] if user_ok and password_ok else None


def set_user(workspace: Path, username: str, password: str) -> dict:
    """Create or replace the single login; the plain password is not kept."""
    username = username.strip()
    if not USERNAME.match(username):
        raise AuthError("用户名只能包含字母、数字、下划线、点和连字符（1-64 位）")
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"密码至少 {MIN_PASSWORD} 位")
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    auth = {
        "username": username,
        "password_hash": generate_password_hash(password),
        "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    payload = json.dumps(auth, ensure_ascii=False, indent=2) + "\n"
    # Write a private temporary file (0600 from creation), then replace atomically.
    handle, temporary = tempfile.mkstemp(prefix=".web-auth-", dir=workspace)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(payload)
        with contextlib.suppress(OSError):
            os.chmod(temporary, 0o600)
        os.replace(temporary, auth_path(workspace))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    return auth


def clear_user(workspace: Path) -> bool:
    """Remove the configured login; return whether there was one."""
    path = auth_path(workspace)
    if not path.is_file():
        return False
    path.unlink()
    return True
