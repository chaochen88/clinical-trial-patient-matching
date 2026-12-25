#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
python3 - <<'PY'
import http.cookiejar,json,urllib.request as u,urllib.error
from pathlib import Path
config=dict(line.split("=",1) for line in Path(".env").read_text().splitlines() if "=" in line and not line.startswith("#"))
origin=config["SITE_ORIGIN"]
for role,path,expected in [(None,"/api/coordinator/catalog",401),("admin","/",200),("coordinator","/runs",403),("coordinator","/api/coordinator/jobs",200),("admin","/ready",200)]:
    client=u.build_opener(u.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def post(route,data):
        req=u.Request(origin+route,data=json.dumps(data).encode(),headers={"Origin":origin,"Content-Type":"application/json"})
        return client.open(req,timeout=25).status
    if role:
        post("/login",{"username":role,"password":config[role.upper()+"_PASSWORD"]})
    try:
        status=client.open(origin+path,timeout=25).status
    except urllib.error.HTTPError as exc:
        status=exc.code
    if role: post("/logout",{})
    print(role,path,status)
    if status!=expected: raise SystemExit(1)
PY
