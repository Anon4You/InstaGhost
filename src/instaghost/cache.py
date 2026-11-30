"""Cached profile info and gateway job files."""

import json
import os
import shutil

from . import config, gateway
from .config import profile_cache_path

PROFILE_FIELDS = (
    "username", "full_name", "biography", "external_url", "posts",
    "followers", "following", "userid", "is_private", "is_verified",
    "fetched_at",
)


def load_profile(username):
    """Return cached basic info marked as cached, or None."""
    path = profile_cache_path(username)
    if not path.exists():
        return None
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, dict) or any(key not in data for key in PROFILE_FIELDS):
            return None
        data['cached'] = True
        return data
    except Exception:
        return None


def save_profile(username, info):
    path = profile_cache_path(username)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, 'w') as f:
            json.dump(info, f)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _clear_profiles():
    removed = 0
    try:
        paths = list(config.CONFIG_DIR.glob("profile-*.json"))
        paths += list(config.CONFIG_DIR.glob("profile-*.json.tmp"))
    except OSError:
        return 0
    for path in paths:
        try:
            path.unlink()
            if path.suffix == ".json":
                removed += 1
        except OSError:
            pass
    return removed


def _clear_jobs():
    removed = 0
    try:
        with gateway.job_lock():
            for path in gateway.JOB_ROOT.iterdir():
                try:
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                    removed += 1
                except OSError:
                    pass
    except OSError:
        return 0
    return removed


def clear_cache():
    """Delete profile reports and gateway job files. Returns (profiles, jobs)."""
    return _clear_profiles(), _clear_jobs()
