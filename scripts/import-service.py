#!/usr/bin/env python3
"""Copy the wakes a Vagus service (cloud/) still holds into Soma. Safe to repeat: it only adds missing ones.

    VAGUS_URL=... VAGUS_TOKEN_COMMAND='["cmd", ...]' VAGUS_SOMA_COMMAND='["soma"]' scripts/import-service.py

A wake another Mac hosts is copied too; that Mac checks it with its worker's own environment.
"""

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request

sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("vagus", str(Path(__file__).with_name("vagus")))
vagus = importlib.util.module_from_spec(importlib.util.spec_from_loader("vagus", loader))
loader.exec_module(vagus)

token = subprocess.run(json.loads(os.environ["VAGUS_TOKEN_COMMAND"]), capture_output=True, text=True,
                       check=True).stdout.strip()
request = urllib.request.Request(os.environ["VAGUS_URL"] + "/v1/wakes",
                                 headers={"authorization": f"Bearer {token}", "user-agent": "vagus"})
with urllib.request.urlopen(request, timeout=30) as reply:
    jobs = [entry["job"] for entry in json.load(reply)["wakes"]]
have = {row["id"] for row in vagus.soma_sql("SELECT id FROM wakes")}
describe = vagus.describe
vagus.describe = lambda job: (describe(job) if vagus.canonical_trigger(job["trigger"]) in vagus.TRIGGERS
                              else f"a {job['trigger']} page is finished")
rows = []
for job in jobs:
    if job["id"] in have:
        continue
    job["phase"] = {"closed": "cleared", "superseded": "cleared"}.get(job["phase"], job["phase"])
    if job["phase"] in ("waiting", "ready", "sending"):
        with vagus.store_lock():
            vagus.soma_write(job["id"], job)
        print("open", job["id"], job["host"], job["phase"])
    else:
        rows.append({"id": job["id"]} | vagus.to_row(job))
if rows:
    subprocess.run([*vagus.soma(), "insert", "wakes"], input=json.dumps(rows), text=True, check=True,
                   stdout=subprocess.DEVNULL)
print(f"{len(jobs)} in the service, {len(rows)} finished ones copied")
