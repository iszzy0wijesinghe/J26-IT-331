"""Read-only pinned cross-branch fixture exporter for C1.7.8."""
from xml.etree import ElementTree
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

PINS = {
    "C1_V2": ("a30b89d56240a5e6cdfd96bf06431334b1eafabe", "c1_credibility"),
    "C2_V2": ("c55aafd10da56c8bf0a84af6fd6710765d9e8980", "c2_diagnostics"),
    "C3_V2": ("00283d4741704b3e9f5ca2754a65961a15507df6", "c3_forecasting"),
    "C4_V2": ("b6647394ec83161203fe289ee710c5b89a2122a6", "c4_trust"),
}

REQUIRED = ("components/c3_forecasting/golden_reader.py",
            "components/c4_trust/c1_handoff.py", "components/c4_trust/postgres_accepted.py",
            "components/c2_diagnostics/recovery_policy.py", "components/c2_diagnostics/diagnosis.py",
            "tests/integration/test_c1_runtime_composition_db.py",
            "tests/integration/test_c1_core_handover_native.py",
            "tests/integration/test_c1_handoff_postgres.py",
            "tests/integration/test_c1_assessment_persistence_db.py")

def require(ok, why):
    if not ok:
        raise SystemExit(why)

def digest(b):
    return hashlib.sha256(b).hexdigest()

def git(repo, *args):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", str(repo), *args],
                                   env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"))

def files(repo, rev):
    result = {}
    for line in git(repo, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not line:
            continue
        info, raw = line.split(b"\t",1)
        mode, kind, oid = info.decode().split()
        name = raw.decode("utf8")
        if kind=="blob" and mode in ("100644","100755"):
            result[name] = oid
    return result

def wanted(name, component, base):
    p = PurePosixPath(name)
    if not p.parts or p.is_absolute() or ".." in p.parts or ":" in name or "\\" in name:
        return False
    if name in {"pyproject.toml","pytest.ini","setup.cfg","conftest.py","components/__init__.py"}:
        return base
    if p.suffix not in (".py",".json",".toml",".yaml",".yml",".ini",".sql"):
        return False
    return name.startswith("components/"+component+"/") or (base and p.parts[0] in {"apps","database","shared","tests"})

def stage(repo, out):
    trees = {}
    for key,(rev,_) in PINS.items():
        try:
            trees[key]=files(repo,rev)
        except subprocess.CalledProcessError:
            raise SystemExit(f"Missing pinned object for {key}: {rev}. Fetch this revision only, then retry.")
    base=trees["C1_V2"]
    selected={}
    diffs={}
    for key,(_,component) in PINS.items():
        tree=trees[key]
        diffs[key]=sorted(n for n in set(base)|set(tree)
                          if n.startswith(("shared/contracts/","shared/enums","apps/observability/","database/models"))
                          and n.endswith(".py") and base.get(n)!=tree.get(n))
        for n,oid in tree.items():
            if wanted(n,component,key=="C1_V2"):
                require(n.casefold() not in selected,"Path collision: "+n)
                selected[n.casefold()]=(n,oid)
    require(all(n.casefold() in selected for n in REQUIRED),"Required source missing in pinned revisions")
    dest=out/"combined"
    dest.mkdir()
    # Binary batch reads preserve Git bytes and never apply checkout filters.
    pairs=sorted(selected.values())
    with tempfile.TemporaryFile(dir=out) as request:
        for _,oid in pairs:
            request.write((oid+"\n").encode())
        request.seek(0)
        with subprocess.Popen(["git","--no-optional-locks","-C",str(repo),"cat-file","--batch"],
                              stdin=request,stdout=subprocess.PIPE,
                              env=dict(os.environ,GIT_NO_LAZY_FETCH="1",GIT_TERMINAL_PROMPT="0")) as proc:
            try:
                for n,oid in pairs:
                    header=proc.stdout.readline().split()
                    require(header[:2]==[oid.encode(),b"blob"],"Missing blob: "+n)
                    size=int(header[2])
                    b=proc.stdout.read(size)
                    require(len(b)==size and proc.stdout.read(1)==b"\n","Short read: "+n)
                    path=dest/n
                    path.parent.mkdir(parents=True,exist_ok=True)
                    with path.open("xb") as f:
                        f.write(b)
            except BaseException:
                proc.kill()
                raise
        require(proc.returncode==0,"Git export failed")
    (out/"sources.json").write_text(json.dumps(dict(pins=PINS,shared_differences=diffs,blobs=dict(pairs)),indent=2))
    print("Shared paths differing from C1 (C1 versions retained):",json.dumps(diffs),flush=True)
    return dest

OLD="2a2699f49141903cec0f1ad75c2e8aaeb2b2b48f"
V="c1_xgboost_v2_realistic"
HASH={V+".json":"4e14f3a30e85534477d64a996d397eb0043e835ec35efa85831644a108a24508",
      V+"_manifest.json":"b2300975e3c7ec3079207e01a7b8390cc24ee79a82f62701dba746d6e12ea322"}
def artifacts(old,out):
    for name,digest in HASH.items():
        raw=subprocess.check_output(["git","--no-optional-locks","-C",str(old),"cat-file","blob",OLD+":models/c1/"+name])
        require(hashlib.sha256(raw).hexdigest()==digest,"Unexpected Git blob: "+name)
        with (out/name).open("xb") as f: f.write(raw)
        print(name,len(raw),digest,flush=True)


EXPECTED="ff3e8ad3712102677badc904d522dc49d391c3367c3596ae734b734aae19be47"
HERE=Path(__file__).resolve().parent

def approved(blobs):
    return digest(json.dumps(blobs,sort_keys=True).encode())==EXPECTED

def check_xml(path):
    tests=ElementTree.parse(path).findall('.//testcase')
    require(len(tests)==1 and tests[0].get('name')=='test_native_cutoff_and_scope'
            and not any(c.tag in ('failure','error','skipped') for c in tests[0]),
            'Expected one executed native bridge pass')

def main():
    if len(sys.argv)!=2: raise SystemExit('Usage: python -B handover.py REPOSITORY')
    repo=Path(sys.argv[1]).resolve(strict=True)
    base=Path(tempfile.gettempdir()).resolve()
    require(not base.is_relative_to(repo) and sys.flags.optimize==0,'Use external TEMP and normal Python')
    out=Path(tempfile.mkdtemp(prefix='C178_',dir=base))
    print('Evidence:',out,flush=True)
    env=dict(os.environ,GIT_NO_LAZY_FETCH='1',GIT_TERMINAL_PROMPT='0')
    refs=subprocess.check_output(['git','--no-optional-locks','-C',str(repo),'for-each-ref',
        '--format=%(refname) %(objectname)','refs/remotes/origin','refs/heads'],env=env,text=True)
    (out/'refs.txt').write_text(refs,encoding='utf8')
    for branch,rev in [(k,v[0]) for k,v in PINS.items()]+[('feature/c1',OLD)]:
        require(subprocess.run(['git','-C',str(repo),'cat-file','-e',rev+'^{commit}'],env=env).returncode==0,
                'Missing '+branch+' revision '+rev+'. Obtain approved full history.')
    tree=files(repo,PINS['C1_V2'][0])
    audit=dict(model_paths=[k for k in tree if Path(k).name in HASH],
               dependency_files=[k for k in tree if 'requirements' in k.lower() or Path(k).name in ('pyproject.toml','uv.lock','poetry.lock')],
               c4_worker_tracked='components/c4_trust/c1_handoff.py' in tree,
               c3_reader_tracked='components/c3_forecasting/golden_reader.py' in tree)
    print('C1 base inventory',audit)
    (out/'inventory.json').write_text(json.dumps(audit,indent=2))
    dest=stage(repo,out)
    report=json.loads((out/'sources.json').read_bytes())
    require(approved(report['blobs']),'Source export differs from reviewed C1.7.7')
    model=out/'model'
    model.mkdir()
    artifacts(repo,model)
    with (dest/'test_c178_bridge.py').open('xb') as f:
        f.write((HERE/'bridge_case.py').read_bytes())
    child={k:v for k,v in env.items() if not k.upper().startswith(('PYTHON','PYTEST','PG','DATABASE_','C1_'))}
    child.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1',
                 C1_RUN_COMPOSITION_SQLITE='1',C1_XGB_ARTIFACT_DIR=str(model))
    for args,name in [(['pip','check'],'pip-check'),(['pip','freeze'],'freeze'),
                      (['pytest','-o','addopts=','-p','no:cacheprovider','-s','-q','--tb=short',
                        '--junitxml='+str(out/'bridge.xml'),'test_c178_bridge.py'],'bridge')]:
        p=subprocess.run([sys.executable,'-B','-m',*args],cwd=dest,env=child,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        (out/(name+'.log')).write_bytes(p.stdout)
        if name!='freeze': print(p.stdout.decode('utf8','replace'))
        require(p.returncode==0,name+' failed')
    check_xml(out/'bridge.xml')
    print('PASS pinned source and native SQLite handover only. No PostgreSQL or Golden write.')

if __name__=='__main__':
    main()
