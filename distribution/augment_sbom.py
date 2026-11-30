import hashlib,json,sys,uuid
from pathlib import Path
p=Path(sys.argv[1])
e=Path(sys.argv[2])
d=json.loads(p.read_text())
version=(e/'coturn-version.txt').read_text().strip()
commit=(e/'coturn-commit.txt').read_text().strip()
binary=e/'turnserver'
assert version=='4.19.2' and len(commit)==40 and commit.startswith('32d62f3')
ref='pkg:generic/coturn@'+version
components=d.setdefault('components',[])
assert not any(x.get('bom-ref')==ref for x in components)
components.append({'type':'application','name':'coturn','version':version,'bom-ref':ref,'purl':ref,'hashes':[{'alg':'SHA-256','content':hashlib.sha256(binary.read_bytes()).hexdigest()}],'externalReferences':[{'type':'vcs','url':'https://github.com/coturn/coturn/tree/'+commit},{'type':'advisories','url':'https://github.com/coturn/coturn/security/advisories'}],'properties':[{'name':'fly-watcher:scanner-coverage','value':'manual upstream review required'}]})
root=d.get('metadata',{}).get('component',{}).get('bom-ref')
if root:
    deps=d.setdefault('dependencies',[])
    r=next((x for x in deps if x.get('ref')==root),None)
    if r is None:
        r={'ref':root,'dependsOn':[]};deps.append(r)
    r.setdefault('dependsOn',[]).append(ref)
d['serialNumber']='urn:uuid:'+str(uuid.uuid4())
p.with_name('security-sbom-enriched.cdx.json').write_text(json.dumps(d,indent=2))
