"""Shared by the other scripts: where the files are, and careful reading of versions."""
import json
import os
import re

REQUIREMENTS = os.environ.get("REQUIREMENTS", "backend/requirements.txt")
NPM_DIR = os.environ.get("NPM_DIR", "frontend")
DOCKERFILE = os.environ.get("DOCKERFILE", "Dockerfile")

# name[extras]==version, then optionally a marker, options or a comment
PIN_RE = re.compile(r"^(?P<name>[A-Za-z0-9][\w.-]*)(?P<extras>\s*\[[^\]]*\])?(?P<eq>\s*==\s*)(?P<version>[\w.!+-]+)(?P<rest>\s*(?:[;#\\].*|--.*)?)$")
# python and node only: other images don't have version tags that can be compared
FROM_RE = re.compile(r"^(?P<head>[ \t]*FROM[ \t]+(?:--platform=\S+[ \t]+)?)(?P<image>python|node):(?P<tag>[\w.-]+)(?P<digest>@\S+)?(?=\s|$)", re.MULTILINE | re.IGNORECASE)
SAFE_VERSION = re.compile(r"^\d[\w.!+-]*$")


def load(path, empty):
    """The JSON in `path`; `empty` if the file is missing or empty. A broken report raises: it must not look like "no updates"."""
    try:
        with open(path) as fh:
            content = fh.read().strip()
    except FileNotFoundError:
        return empty
    data = json.loads(content) if content else empty
    if isinstance(data, dict) and "error" in data and isinstance(data["error"], (dict, str)) and "latest" not in data["error"]:
        raise SystemExit(f"{path} is an error, not a report: {data['error']}")
    return data


def normal(name):
    """pip treats Foo_Bar, foo.bar and foo-bar as one name (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def numbers(version):
    """(1, 2, 3) for "1.2.3-beta"; for comparing."""
    m = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(p) for p in m.group().split(".")) if m else ()


def pip_updates(report, requirements_text):
    """{normal name: (name, current, latest)} for the packages the requirements file pins itself.

    Packages that only came along with others are left out: this workflow can't change them.
    """
    latest = {normal(p["name"]): p["latest_version"] for p in report}
    found = {}
    for line in requirements_text.splitlines():
        m = PIN_RE.match(line.strip())
        if not m or "--hash" in m["rest"] or m["rest"].strip().endswith("\\"):
            continue  # a hash can't be carried over to another version
        new = latest.get(normal(m["name"]))
        if new and new != m["version"] and SAFE_VERSION.match(new):
            found[normal(m["name"])] = (m["name"], m["version"], new)
    return found


SPEC_RE = re.compile(r"^(?P<range>[\^~]|>=)?(?P<version>\d+(?:\.\d+)*[\w.+-]*)$")


def npm_updates(report, package):
    """{name: (current, latest)} for the packages in package.json that have a plain version range."""
    found = {}
    for name, info in report.items():
        info = info[0] if isinstance(info, list) else info
        new = info.get("latest", "")
        for group in ("dependencies", "devDependencies", "optionalDependencies"):
            m = SPEC_RE.match(package.get(group, {}).get(name, ""))
            if m and SAFE_VERSION.match(new) and numbers(new) >= numbers(m["version"]):
                old = info.get("current") or m["version"]
                if new not in (old, m["version"]):
                    found[name] = (old, new)
    return found
