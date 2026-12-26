#!/usr/bin/env python3
import json
import os
import sys

endpoint = next(a for a in sys.argv[1:] if a.startswith("repos/"))
parts = endpoint.split("?")[0].split("/")
owner, name, kind = parts[1], parts[2], parts[3]

repos = json.load(open(os.environ["REPOS"]))
entry = next(r for r in repos if r["owner"] == owner and r["repo"] == name)
version = entry["version"]
if os.environ.get("UPDATE_REPO") == f"{owner}/{name}":
    version = os.environ["UPDATE_VALUE"]

if os.environ.get("FAIL_REPO") == f"{owner}/{name}":
    sys.exit(1)

if kind == "commits":
    value = version + "0" * (40 - len(version))
elif kind == "tags" and name == "smartdns":
    value = "Release" + version.lstrip("v")
elif kind == "releases" and name == "hysteria":
    value = "app/" + version
else:
    value = version

print(value)
