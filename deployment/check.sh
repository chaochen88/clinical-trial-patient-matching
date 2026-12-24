#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
python3 - <<'PY'
import base64,urllib.request as u,urllib.error
from pathlib import Path
config=dict(line.split("=",1) for line in Path(".env").read_text().splitlines() if "=" in line and not line.startswith("#"))
origin=config["SITE_ORIGIN"]
for role,path,expected in [(None,"/",401),("admin","/",200),("coordinator","/runs",403),("coordinator","/api/coordinator/jobs",200),("admin","/ready",200)]:
    req=u.Request(origin+path)
    if role:
        token=base64.b64encode((role+":"+config[role.upper()+"_PASSWORD"]).encode()).decode()
        req.add_header("Authorization","Basic "+token)
    try:
        status=u.urlopen(req,timeout=25).status
    except urllib.error.HTTPError as exc:
        status=exc.code
    print(role,path,status)
    if status!=expected: raise SystemExit(1)
PY
