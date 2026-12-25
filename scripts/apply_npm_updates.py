#!/usr/bin/env python3
"""Set the versions from npm-outdated.json in package.json, keeping ^ and ~.

It uses the versions you approved. npm-check-updates, used before, looked them up again, so something
published while the approval was waiting went in without having been listed.
"""
import json
import os

from deps_common import NPM_DIR, SPEC_RE, load, npm_updates


def bump(package, report):
    updates = npm_updates(report, package)
    for group in ("dependencies", "devDependencies", "optionalDependencies"):
        for name, spec in package.get(group, {}).items():
            m = SPEC_RE.match(spec)
            if m and name in updates:
                package[group][name] = (m["range"] or "") + updates[name][1]
    return package


if __name__ == "__main__":
    path = os.path.join(NPM_DIR, "package.json")
    if os.path.exists(path):
        with open(path) as fh:
            package = json.load(fh)
        with open(path, "w") as fh:
            json.dump(bump(package, load("npm-outdated.json", {})), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
