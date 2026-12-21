#!/usr/bin/env python3
"""Kernel registry: versioned solver directories, activation pointer, per-version params.

The panel/gateway (host_app.py) is the stable control plane and never restarts when
kernels change. Every solving request resolves the active version at request time and
launches that version's scripts as subprocesses, so activating another version takes
effect on the very next request while in-flight requests keep their original version.
"""
import json
import os
import re
import subprocess
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
KERNELS_DIR = os.path.join(BASE, "kernels")
CONFIG_DIR = os.path.join(BASE, "config")
ACTIVE_FILE = os.path.join(CONFIG_DIR, "active_kernel.json")
PARAMS_DIR = os.path.join(CONFIG_DIR, "kernels")
LOG_DIR = os.path.join(BASE, "logs")
RUNS_FILE = os.path.join(LOG_DIR, "runs.jsonl")
PROXY_FILE = os.path.join(BASE, "cn_proxies.txt")
CUSTOM_FILE = os.path.join(BASE, "custom_proxies.txt")
SUBS_FILE = os.path.join(CONFIG_DIR, "subscriptions.json")
KERNEL_FILES = ("kernel.json", "run_checkin.mjs", "key.py", "kernel_solve.py", "refresh_proxies.py")

# Per-version, panel-editable parameters. Values are pushed to kernel subprocesses as env.
DEFAULT_PARAMS = {
    "configTimeoutSec": 15,
    "sampleConfigTimeoutSec": 10,
    "dataTimeoutSec": 15,
    "cnCheckWorkers": 16,
    "sampleCheckWorkers": 48,
    "dataCheckWorkers": 8,
    "oldCheckWorkers": 16,
    "sampleSize": 900,
    "logRetention": 2000,
    "xiaomiK": "3dc42a135a8d45118034d1ab68213073",
    "customProxies": "",
}
PARAM_ENV = {
    "configTimeoutSec": "CONFIG_TIMEOUT_SEC",
    "sampleConfigTimeoutSec": "SAMPLE_CONFIG_TIMEOUT_SEC",
    "dataTimeoutSec": "DATA_TIMEOUT_SEC",
    "cnCheckWorkers": "CN_CHECK_WORKERS",
    "sampleCheckWorkers": "SAMPLE_CHECK_WORKERS",
    "dataCheckWorkers": "DATA_CHECK_WORKERS",
    "oldCheckWorkers": "OLD_CHECK_WORKERS",
    "sampleSize": "SAMPLE_SIZE",
    "xiaomiK": "XIAOMI_K",
    "customProxies": "CUSTOM_PROXIES",
}
PARAM_BOUNDS = {
    "configTimeoutSec": (3, 60),
    "sampleConfigTimeoutSec": (3, 60),
    "dataTimeoutSec": (3, 60),
    "cnCheckWorkers": (1, 128),
    "sampleCheckWorkers": (1, 256),
    "dataCheckWorkers": (1, 128),
    "oldCheckWorkers": (1, 128),
    "sampleSize": (0, 20000),
    "logRetention": (100, 50000),
}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_lock = threading.Lock()


def _atomic_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def valid_name(name):
    return bool(isinstance(name, str) and NAME_RE.match(name) and ".." not in name)


def kernel_dir(version):
    if not valid_name(version):
        return None
    return os.path.join(KERNELS_DIR, version)


def _meta(version):
    d = kernel_dir(version)
    if not d:
        return None
    m = _read_json(os.path.join(d, "kernel.json"), None)
    if not isinstance(m, dict):
        return None
    m.setdefault("version", version)
    m["version"] = version
    m["dir"] = d
    m["healthy"] = all(os.path.isfile(os.path.join(d, f)) for f in KERNEL_FILES)
    return m


def list_kernels():
    out = []
    try:
        names = sorted(os.listdir(KERNELS_DIR))
    except OSError:
        return out
    for name in names:
        if not valid_name(name) or not os.path.isdir(os.path.join(KERNELS_DIR, name)):
            continue
        m = _meta(name)
        if m:
            out.append(m)
    out.sort(key=lambda m: str(m.get("installedAt", "")), reverse=True)
    return out


def active_version():
    d = _read_json(ACTIVE_FILE, {})
    v = d.get("version") if isinstance(d, dict) else ""
    if valid_name(v) and os.path.isfile(os.path.join(kernel_dir(v), "kernel.json")):
        return v
    # No valid pointer: fall back to the newest healthy kernel, without overwriting
    # an explicit pointer that simply points at a missing version (admin may restore it).
    for m in list_kernels():
        if m.get("healthy"):
            return m["version"]
    return ""


# The registry keeps exactly three slots: previous (rollback), current (active),
# next (the installed update candidate). Anything else is pruned.
SLOTS = ("previous", "current", "next")


def _active_data():
    d = _read_json(ACTIVE_FILE, {})
    return d if isinstance(d, dict) else {}


def _write_active(current, previous="", next_version="", activated_at=None):
    d = _active_data()
    data = {
        "version": current or "",
        "previous": previous or "",
        "next": next_version or "",
        "activatedAt": activated_at or d.get("activatedAt") or int(time.time()),
    }
    with _lock:
        _atomic_json(ACTIVE_FILE, data)
    return data


def roles():
    """Return the three validated slots; stale pointers are reported as empty."""
    installed = {m["version"] for m in list_kernels()}
    cur = active_version()
    d = _active_data()
    prev = str(d.get("previous") or "")
    nxt = str(d.get("next") or "")
    if prev not in installed or prev == cur:
        prev = ""
    if nxt not in installed or nxt == cur or nxt == prev:
        nxt = ""
    return {"current": cur, "previous": prev, "next": nxt}


def _remove_dir(version):
    d = kernel_dir(version)
    if not d or not os.path.isdir(d):
        return False
    import shutil
    for link in ("node_modules", "models"):
        p = os.path.join(d, link)
        if os.path.islink(p):
            os.unlink(p)
    shutil.rmtree(d, ignore_errors=True)
    p = params_path(version)
    if p and os.path.isfile(p):
        os.unlink(p)
    return True


def prune():
    """Keep only previous/current/next; delete every other version and its params."""
    r = roles()
    keep = {r[k] for k in ("previous", "current", "next") if r[k]}
    removed = []
    for m in list_kernels():
        if m["version"] not in keep:
            if _remove_dir(m["version"]):
                removed.append(m["version"])
    d = _active_data()
    want = {"version": r["current"], "previous": r["previous"], "next": r["next"]}
    if any(d.get(k, "") != v for k, v in want.items()):
        _write_active(r["current"], r["previous"], r["next"])
    return removed


def after_install(version):
    """Called after a new kernel version is installed (CLI install.sh or panel API).

    Never activates it: it becomes the `next` candidate, replacing any older one,
    then the registry is pruned back to three versions.
    """
    if not valid_name(version) or not _meta(version):
        return {"success": False, "error": "kernel not found"}
    r = roles()
    cur = r["current"]
    if not cur:
        _write_active(version, "", "")
    elif version not in (cur, r["previous"], r["next"]):
        _write_active(cur, r["previous"], version)
    prune()
    return {"success": True, "version": cur or version, "active": roles()["current"]}


def activate(version):
    m = _meta(version)
    if not m:
        return {"success": False, "error": "kernel not found"}
    if not m["healthy"]:
        return {"success": False, "error": "kernel incomplete"}
    r = roles()
    cur = r["current"]
    if version == cur:
        return {"success": True, "version": version}
    if version == r["next"]:          # update to the next version
        prev, nxt = cur, ""
    elif version == r["previous"]:    # roll back, old current becomes next
        prev, nxt = "", cur
    else:                            # activating an arbitrary installed version
        prev, nxt = cur, ""
    _write_active(version, prev, nxt)
    prune()
    return {"success": True, "version": version}


def register(src_dir, version, meta):
    """Install a kernel version from a source directory (used by install.sh / API)."""
    if not valid_name(version):
        return {"success": False, "error": "invalid version name"}
    d = kernel_dir(version)
    os.makedirs(d, exist_ok=True)
    import shutil
    for name in KERNEL_FILES:
        if name == "kernel.json":
            continue
        src = os.path.join(src_dir, name)
        if not os.path.isfile(src):
            shutil.rmtree(d, ignore_errors=True)
            return {"success": False, "error": "missing " + name}
        shutil.copy2(src, os.path.join(d, name))
    for link, target in (("node_modules", os.path.join(BASE, "node_modules")),
                         ("models", os.path.join(BASE, "models"))):
        p = os.path.join(d, link)
        if os.path.islink(p) or os.path.isfile(p):
            os.unlink(p)
        elif os.path.isdir(p):
            continue
        try:
            os.symlink(target, p)
        except OSError:
            pass
    payload = dict(meta or {})
    payload["version"] = version
    payload.setdefault("installedAt", int(time.time()))
    _atomic_json(os.path.join(d, "kernel.json"), payload)
    return {"success": True, "version": version, "dir": d}


def fetch_kernel(branch="main"):
    """Download a branch's kernel files from GitHub and install them as a new version.

    Installed but NOT activated: the admin switches to it from the panel after checking.
    """
    import hashlib
    import shutil
    import tarfile
    import tempfile
    import urllib.request
    if not isinstance(branch, str) or not NAME_RE.match(branch) or ".." in branch:
        return {"success": False, "error": "invalid branch"}
    repo = os.environ.get("SOLVER_REPO", "Vardven/miclub-checkin-solver")
    url = "https://codeload.github.com/%s/tar.gz/refs/heads/%s" % (repo, branch)
    tmp = tempfile.mkdtemp(prefix="solver-kernel-")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "miclub-checkin-solver-panel"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read(20 * 1024 * 1024)
        if len(data) >= 20 * 1024 * 1024:
            return {"success": False, "error": "archive too large"}
        tgz = os.path.join(tmp, "r.tar.gz")
        with open(tgz, "wb") as f:
            f.write(data)
        with tarfile.open(tgz) as tf:
            tf.extractall(os.path.join(tmp, "src"), filter="data")
        roots = [d for d in os.listdir(os.path.join(tmp, "src"))
                 if os.path.isdir(os.path.join(tmp, "src", d))]
        if not roots:
            return {"success": False, "error": "empty archive"}
        src = os.path.join(tmp, "src", roots[0])
        files = [f for f in KERNEL_FILES if f != "kernel.json"]
        for name in files:
            if not os.path.isfile(os.path.join(src, name)):
                return {"success": False, "error": "archive missing " + name}
        h = hashlib.sha256()
        for name in files:
            with open(os.path.join(src, name), "rb") as f:
                h.update(f.read())
        version = "%s-%s" % (branch, h.hexdigest()[:8])
        if os.path.isfile(os.path.join(kernel_dir(version), "kernel.json")):
            after_install(version)  # converge slots even when nothing new was fetched
            return {"success": True, "version": version, "alreadyInstalled": True}
        r = register(src, version, {"branch": branch, "commit": "", "source": "panel"})
        if r.get("success"):
            r["alreadyInstalled"] = False
            after_install(version)
        return r
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": str(exc)[:300]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def remove(version):
    if version == active_version():
        return {"success": False, "error": "cannot remove active kernel"}
    if not _remove_dir(version):
        return {"success": False, "error": "kernel not found"}
    prune()  # clear a previous/next slot that pointed at the removed version
    return {"success": True}


def params_path(version):
    return os.path.join(PARAMS_DIR, version + ".json") if valid_name(version) else None


def read_params(version):
    saved = _read_json(params_path(version), {}) if params_path(version) else {}
    if not isinstance(saved, dict):
        saved = {}
    out = dict(DEFAULT_PARAMS)
    for k, v in saved.items():
        if k in DEFAULT_PARAMS:
            out[k] = v
    return out


def write_params(version, patch):
    if not valid_name(version) or not _meta(version):
        return {"success": False, "error": "kernel not found"}
    if not isinstance(patch, dict):
        return {"success": False, "error": "invalid payload"}
    cur = read_params(version)
    errors = []
    for k, v in patch.items():
        if k not in DEFAULT_PARAMS:
            continue
        lo, hi = PARAM_BOUNDS.get(k, (None, None))
        if lo is not None:
            try:
                iv = int(v)
            except (TypeError, ValueError):
                errors.append(k)
                continue
            cur[k] = max(lo, min(hi, iv))
        else:
            cur[k] = str(v)[:4000]
    if errors:
        return {"success": False, "error": "invalid numeric: " + ", ".join(errors)}
    with _lock:
        _atomic_json(params_path(version), cur)
    return {"success": True, "params": cur}


def spawn_env(version, base_env=None, extra=None):
    env = dict(base_env if base_env is not None else os.environ)
    p = read_params(version)
    for key, env_name in PARAM_ENV.items():
        if p.get(key) not in (None, ""):
            env[env_name] = str(p[key])
    env["SOLVER_HOME"] = BASE
    env["SOLVER_KERNEL_VERSION"] = version
    env["CUSTOM_PROXIES_FILE"] = CUSTOM_FILE
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def resolve(version=None):
    v = version or active_version()
    d = kernel_dir(v)
    if not d or not os.path.isfile(os.path.join(d, "kernel.json")):
        return None
    return {"version": v, "dir": d, "meta": _meta(v), "env": spawn_env(v)}


def script(version, name):
    d = kernel_dir(version)
    return os.path.join(d, name) if d else None


def record_run(entry):
    """Append one structured solve record (used by the panel log & metrics)."""
    row = {"ts": int(time.time() * 1000)}
    row.update(entry or {})
    os.makedirs(LOG_DIR, exist_ok=True)
    limit = int(read_params(active_version()).get("logRetention", 2000))
    with _lock:
        try:
            with open(RUNS_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            return
        try:
            with open(RUNS_FILE, encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > limit:
                tmp = RUNS_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines[-limit:])
                os.replace(tmp, RUNS_FILE)
        except OSError:
            pass


def read_runs(limit=200, query="", result=None, version=None):
    try:
        with open(RUNS_FILE, encoding="utf-8") as f:
            lines = f.readlines()[-max(200, int(limit) * 5):]
    except OSError:
        return []
    out = []
    q = (query or "").lower()
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if result and ("success" if r.get("success") else "fail") != result:
            continue
        if version and r.get("version") != version:
            continue
        if q and q not in json.dumps(r, ensure_ascii=False).lower():
            continue
        out.append(r)
        if len(out) >= int(limit):
            break
    return out


def metrics():
    rows = read_runs(limit=5000)
    today = time.strftime("%Y-%m-%d", time.localtime())
    todays = [r for r in rows if time.strftime("%Y-%m-%d", time.localtime(r.get("ts", 0) / 1000)) == today]
    ok = [r for r in todays if r.get("success")]
    ms = [r.get("ms", 0) for r in ok if isinstance(r.get("ms"), (int, float))]
    return {
        "total": len(rows), "today": len(todays), "todaySuccess": len(ok),
        "todaySuccessRate": round(len(ok) / len(todays), 3) if todays else None,
        "avgMs": int(sum(ms) / len(ms)) if ms else None,
        "activeVersion": active_version(),
    }


# ---- Global (version-independent) panel settings -------------------------------
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")
DEFAULT_SETTINGS = {
    "securityMode": "all",     # all | localhost | whitelist
    "ipWhitelist": "",         # comma / whitespace separated IPs
}
SECURITY_MODES = ("all", "localhost", "whitelist")


def read_settings():
    saved = _read_json(SETTINGS_FILE, {})
    if not isinstance(saved, dict):
        saved = {}
    out = dict(DEFAULT_SETTINGS)
    for k, v in saved.items():
        if k in DEFAULT_SETTINGS:
            out[k] = v
    if out["securityMode"] not in SECURITY_MODES:
        out["securityMode"] = "all"
    return out


def write_settings(patch):
    if not isinstance(patch, dict):
        return {"success": False, "error": "invalid payload"}
    cur = read_settings()
    if "securityMode" in patch:
        mode = str(patch["securityMode"])
        if mode not in SECURITY_MODES:
            return {"success": False, "error": "invalid securityMode"}
        cur["securityMode"] = mode
    if "ipWhitelist" in patch:
        cur["ipWhitelist"] = str(patch["ipWhitelist"])[:2000]
    with _lock:
        _atomic_json(SETTINGS_FILE, cur)
    return {"success": True, "settings": cur}


def panel_allowed(ip):
    """Access guard for the web panel / management API only.

    The two solving endpoints (/solve, /xiaomi/checkin-token) are never restricted
    so tightening the panel cannot break the Cloudflare Worker caller.
    """
    s = read_settings()
    mode = s["securityMode"]
    local = ip in ("127.0.0.1", "::1", "localhost") or str(ip).startswith("127.")
    if local:
        return True
    if mode == "localhost":
        return False
    if mode == "whitelist":
        allowed = {x.strip() for x in re.split(r"[,\s]+", s["ipWhitelist"]) if x.strip()}
        return ip in allowed
    return True


def status():
    v = active_version()
    m = _meta(v)
    try:
        proxies = sum(1 for l in open(PROXY_FILE) if l.strip() and not l.startswith("#"))
    except OSError:
        proxies = 0
    try:
        custom = sum(1 for l in open(CUSTOM_FILE) if l.strip() and not l.startswith("#"))
    except OSError:
        custom = 0
    return {
        "ok": True,
        "activeVersion": v,
        "roles": roles(),
        "kernel": {k: m.get(k) for k in ("version", "branch", "commit", "installedAt", "healthy")} if m else None,
        "kernels": len(list_kernels()),
        "proxies": proxies,
        "customProxies": custom,
        "metrics": metrics(),
    }
