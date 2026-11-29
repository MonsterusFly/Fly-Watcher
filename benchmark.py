#!/usr/bin/env python3
"""Same workload sampler on dev.5.8 and dev.5.9, using existing admin API."""
import argparse, getpass, json, time, urllib.request, statistics
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8790")
    p.add_argument("--seconds",type=int,default=60)
    p.add_argument("--output",required=True)
    args=p.parse_args()
    if not 10<=args.seconds<=600: p.error("Duration must be 10-600 seconds")
    base=args.url.rstrip("/")+"/administration/"
    def request(path,body=None,token=""):
        headers={"X-Admin":token,"Content-Type":"application/json"}
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
        with urllib.request.urlopen(req,timeout=30) as r: return json.load(r)
    token=request("login",{"password":getpass.getpass("Super administrator password: ")})["token"]
    samples=[]
    try:
        start=time.monotonic()
        while True:
            d=request("state",token=token)
            samples.append({"elapsed_seconds":round(time.monotonic()-start,2),"system":d["system"],"rooms":[{"browser":r["browser"],"quality":r["quality"],"peers":r["peers"],"performance":r.get("performance")} for r in d["rooms"] if r["running"]]})
            print("Samples:",len(samples),"Running rooms:",len(samples[-1]["rooms"]),flush=True)
            if time.monotonic()-start>=args.seconds: break
            time.sleep(5)
        def median(values):
            v=[x for x in values if isinstance(x,(int,float))]
            return statistics.median(v) if v else None
        peers=[p for s in samples for r in s["rooms"] for p in r["peers"]]
        report={"version":d["version"],"samples":samples,"summary":{"cpu_one_core_percent":median([s["system"].get("cpu_percent_one_core") for s in samples]),"memory_bytes":median([s["system"].get("memory_bytes") for s in samples]),"fps":median([p["received"].get("fps") for p in peers]),"bitrate_mbps":median([p["received"].get("bitrate_mbps") for p in peers]),"rtt_ms":median([p["received"].get("rtt_ms") for p in peers]),"loss_percent":median([p["received"].get("loss_percent") for p in peers])}}
        with open(args.output,"x") as f: json.dump(report,f,indent=2)
        print(json.dumps(report["summary"],indent=2))
    finally:
        try: request("logout",{},token)
        except Exception: pass
if __name__=="__main__": main()
