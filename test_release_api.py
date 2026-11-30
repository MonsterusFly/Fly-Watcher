"""Disposable CI container only. No production data or credentials."""
import json, os, sys, urllib.request, time
BASE="http://127.0.0.1:18791"
PASSWORD="x"  # Disposable CI only: exercise shortest permitted password.
def call(path, body=None, token=None, raw=False):
    headers={"Content-Type":"application/json"}
    if token: headers["X-Admin"]=token
    req=urllib.request.Request(BASE+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
    with urllib.request.urlopen(req,timeout=120) as response:
        result=response.read()
    return result if raw else json.loads(result)
def login():
    return call("/administration/login",{"password":PASSWORD})["token"]
if sys.argv[1]=="create":
    assert call("/setup/status")["required"]
    call("/setup",{"code":os.environ["FW_TEST_CODE"],"password":PASSWORD,"network":{}})
    token=login()
    rid=call("/administration/create",{"name":"Recovery CI original","browser":"firefox","admin_password":"room-admin-ci","user_password":"room-user-ci","create_password":PASSWORD,"extensions":[]},token)["id"]
    key=call("/administration/recovery/create",{"scope":"server"},token)["id"]
    assert call("/administration/recovery/verify",{"id":key},token)["scope"]=="server"
    assert call("/administration/recovery/download/"+key,token=token,raw=True).startswith(b"PK")
    call("/administration/action",{"action":"edit","room":rid,"name":"Changed after backup"},token)
    result=call("/administration/recovery/restore",{"id":key,"confirm":"RESTORE"},token)
    assert result["restart_required"]
    assert result["auto_restart"]
    for _ in range(180):
        time.sleep(1)
        try:
            if call("/health")["boot_id"] != result["boot_id"]: break
        except OSError: pass
    else: raise AssertionError("Automatic restart not detected")
elif sys.argv[1]=="verify":
    assert not call("/setup/status")["required"]
    token=login()
    assert any(r["name"]=="Recovery CI original" for r in call("/rooms"))
    assert not any(r["name"]=="Changed after backup" for r in call("/rooms"))
    state=call("/administration/recovery",token=token)
    assert state["last_restore"]["status"]=="complete"
    assert any(r["recovery"] for r in state["backups"])
else:
    raise ValueError("Unknown test mode")
print("Release API test passed:",sys.argv[1])
