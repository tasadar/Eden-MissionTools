"""Local mission workflow. Invoke via Mission.ps1 in PowerShell 7."""
import argparse, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from worktree_pool import BASE as DEVELOPMENT, Pool, ROOT as EDEN_ROOT
import xml.etree.ElementTree as ET
sys.path.insert(0,str(EDEN_ROOT/'TestViewer'))
from brief import BASE, TOOLS, ROOT, SERVER, INST, build, load, save, sha, stale

def check(ok,msg):
    if not ok: raise ValueError(msg)

def git(repo,*args):
    return subprocess.check_output(['git','-c','safe.directory='+repo.as_posix(),'-c','core.quotePath=false','-C',repo,*args],text=True,encoding='utf8').strip()

def ps(name,*args):
    return ['pwsh','-NoProfile','-NonInteractive','-File',TOOLS/name,*args]

def result(trx,exact=None):
    doc=ET.parse(trx)
    cases=doc.findall('.//{*}UnitTestResult')
    check(cases,'Empty TRX')
    if exact:
        check(all(c.get('testName','').split('(')[0]==exact for c in cases),'Wrong exact test')
    failed=[c.get('testName') for c in cases if c.get('outcome')!='Passed']
    return dict(total=len(cases),passed=len(cases)-len(failed),failures=failed,trx=str(trx.resolve()))

def names(files):
    out=[]
    for f in files:
        f=f.replace('\\','/')
        check(re.fullmatch(r'Eden\.[A-Za-z]+\.dll|content/Agents/[a-z0-9-]+3662168\.json',f)
              and (INST/f).is_file(),'Specify existing Eden DLLs or mission JSON only')
        out.append(f)
        if f.endswith('.dll'): out.append(f[:-3]+'pdb')
    check(out,'Use -Files (PDBs are selected automatically)')
    return sorted(set(out))

def hashes(root,files):
    return {f:sha(root/f) for f in files}

def inventory():
    return sorted(p.relative_to(INST).as_posix() for pattern in ('Eden.*.dll','content/Agents/*.json') for p in INST.glob(pattern))

def copy_checked(source,dest,expected):
    check(hashes(source,expected)==expected,'Source files changed')
    for f in expected:
        (dest/f).parent.mkdir(exist_ok=True,parents=True)
        shutil.copy2(source/f,dest/f)
        check(sha(dest/f)==expected[f],'Copy failed '+f)

def statefile(task):
    check(task and re.fullmatch('[a-zA-Z0-9_-]+',task),'Provide -Task')
    return Pool(ROOT).path(task)/'artifacts/mission/task-state.json'

def checkpoint(path,s,step,note=None):
    s['phase']=step
    s['updated']=time.strftime('%Y-%m-%dT%H:%M:%S%z')
    if note: s['note']=note
    save(path,s)

FULL_PHASES=('before','after','baseline','patched','related')

def test(a,path,s,tree):
    phase=a.phase or 'fast'
    check(a.filter and a.filter.startswith(('FullyQualifiedName=','FullyQualifiedName~')),'Use -Filter')
    if phase=='fast':
        files=names(a.file)
    exact=None
    if phase!='related':
        check(re.fullmatch(r'FullyQualifiedName=Eden\.Protocol\.Tests\.[\w.]+',a.filter),'One exact method required')
        exact=a.filter.split('=')[1]
        if phase in ('before','fast'):
            s['filter']=a.filter
            s['tests']={}
        check(s.get('filter')==a.filter,'Use same exact method from before')
    tests=s['tests']
    fast='fast' in tests or phase=='fast'
    order=('fast','related') if fast else FULL_PHASES
    check(phase in order,'Restart extended checks with before')
    for p in order[:order.index(phase)]:
        check(tests.get(p,{}).get('accepted'),'Missing validated phase '+p)
    for p in order[order.index(phase):]: tests.pop(p,None)
    out=path.parent/(phase+'-'+str(time.time_ns()))
    out.mkdir()
    log=out/'test.log'
    checkpoint(path,s,phase+' running',str(log))
    # Share fingerprinted seeds across phases of this task. Each fixture owns its writable files.
    temp=path.parent/'tmp'
    temp.mkdir(exist_ok=True)
    env=dict(os.environ,DOTNET_ROOT=str(ROOT/'dotnet'),EDEN_TEST_TEMP_DIRECTORY=str(temp))
    env['PATH']=env['DOTNET_ROOT']+os.pathsep+env['PATH']
    feature=tree/'artifacts/feature-tests'
    source_test=phase in ('fast','before','after')
    if source_test:
        existing=set(feature.glob('results/*/tests.trx'))
        cmd=['pwsh','-NoProfile','-File',tree/'tools/Test-Feature.ps1','-Filter',a.filter]
    elif fast:
        dest=Path(s['candidate'])
        check(sha(dest/'Eden.Protocol.Tests.dll')==tests['fast']['testHash'] and
              hashes(dest,s['files'])==s['files'],'Rebuilt candidate')
    else:
        testbin=Path(tests['after']['bin'])
        check(sha(testbin/'Eden.Protocol.Tests.dll')==tests['after']['testHash'],'Rebuilt tests')
        if phase=='baseline':
            s['original']=hashes(INST,inventory())
        check(hashes(INST,inventory())==s['original'],'Installation changed')
        dest=out/'isolated'
        shutil.copytree(testbin,dest)
        shutil.copytree(INST/'content',dest/'content',dirs_exist_ok=True)
        copy_checked(INST,dest,s['original'])
        if phase=='patched':
            files=names(a.file)
            check(all(tests['after']['buildFiles'].get(f)==sha(testbin/f) for f in files if not f.endswith('.pdb')),'Rebuilt candidate')
            s['files']=hashes(testbin,files)
            s['old']=hashes(INST,files)
            copy_checked(testbin,dest,s['files'])
            s['candidate']=str(dest)
        if phase=='related':
            copy_checked(Path(s['candidate']),dest,s['files'])
    if not source_test:
        trx=out/'tests.trx'
        cmd=[ROOT/'dotnet/dotnet.exe','test',dest/'Eden.Protocol.Tests.dll','--filter',a.filter,
             '--logger','trx;LogFileName=tests.trx','--results-directory',out]
    with log.open('wb') as stream:
        code=subprocess.call(cmd,cwd=tree,env=env,stdout=stream,stderr=subprocess.STDOUT)
    if source_test:
        created=set(feature.glob('results/*/tests.trx'))-existing
        check(len(created)==1,'Check build log '+str(log))
        trx=created.pop()
    r=result(trx,exact)
    expected=phase in ('before','baseline')
    r.update(trxHash=sha(trx),filter=a.filter,log=str(log),exit=code,accepted=(code==0 and not r['failures']) if not expected else
             (code!=0 and any(c.get('outcome')=='Failed' for c in ET.parse(trx).findall('.//{*}UnitTestResult'))))
    if phase in ('fast','after') and r['accepted']:
        dll,=feature.glob('bin/Eden.Protocol.Tests/*/Eden.Protocol.Tests.dll')
        r.update(bin=str(dll.parent),testHash=sha(dll))
        s['testedTree']=source_digest(tree)
        if fast:
            s['candidate']=str(dll.parent)
            s['files']=hashes(dll.parent,files)
            s['old']=hashes(INST,files)
        else:
            r['buildFiles']=hashes(dll.parent,[f for f in inventory() if (dll.parent/f).is_file()])
    tests[phase]=r
    checkpoint(path,s,phase+(' checked' if r['accepted'] else ' review'),str(log))
    print(phase,a.filter,r['passed'],'/',r['total'],trx,r['failures'][:3])
    check(r['accepted'],'Unexpected result. Inspect '+str(log))

def source_digest(tree):
    import hashlib
    paths=git(tree,'ls-files','--cached','--others','--exclude-standard','--','src','tests','tools','*.props','*.targets','global.json').splitlines()
    h=hashlib.sha256()
    for f in sorted(set(paths)):
        if (tree/f).is_file():
            h.update((f+'\0'+sha(tree/f)).encode())
    return h.hexdigest()

def validate(s,tree,commit):
    check(commit and re.fullmatch('[0-9a-f]{40}',commit),'Supply full merged -Commit')
    check(git(SERVER,'branch','--show-current')==DEVELOPMENT,'Wrong Server branch')
    check(git(tree,'rev-parse','HEAD')==commit==git(SERVER,'rev-parse','refs/heads/'+DEVELOPMENT)==git(SERVER,'rev-parse','HEAD'),'Not merged HEAD')
    check(not git(tree,'status','--porcelain') and not git(SERVER,'status','--porcelain'),'Dirty repository')
    tests=s['tests']
    fast='fast' in tests
    required=('fast',) if fast else FULL_PHASES
    check(all(tests.get(p,{}).get('accepted') for p in required) and
          all(r.get('accepted') for r in tests.values()),'Incomplete tests')
    check(all(sha(Path(r['trx']))==r['trxHash'] for r in s['tests'].values()),'Test evidence changed')
    check(source_digest(tree)==s['testedTree'],'Source changed since tests')
    check(names([f for f in s['files'] if not f.endswith('.pdb')])==sorted(s['files']),'File list changed')
    if not fast:
        check(hashes(INST,inventory())==s['original'],'Installation changed')
    check(hashes(INST,s['files'])==s['old'],'Installed files changed')
    check(hashes(Path(s['candidate']),s['files'])==s['files'],'Candidate changed')

def deploy(a,path,s,tree):
    validate(s,tree,a.commit)
    if a.action=='plan':
        print('Validated',a.commit,*s['files'])
        return
    if a.action=='backup':
        check(s['phase'] in ('fast checked','related checked'),'Check current phase')
        check(not s.get('backup'),'Already backed up')
        snapshot=['-WorldSnapshot'] if a.world_snapshot else []
        output=subprocess.check_output(ps('Stop-MissionServer.ps1','-Task',a.task,*snapshot),text=True)
        backup=Path(output.strip().splitlines()[-1]).resolve(strict=True)
        check(backup.parent==ROOT/'Backup-Start','Unexpected backup path')
        s.update(backup=str(backup),commit=a.commit)
        checkpoint(path,s,'stopped','Check backup')
        copy_checked(INST,backup,s['old'])
        s['databases']=hashes(backup,['world.sqlite','world.sqlite.mods.sqlite']) if snapshot else {}
        checkpoint(path,s,'backup','Reset target mission if applicable, then Install')
        print(backup)
        return
    check(a.reset in ('verified','not-applicable','unsafe-skipped'),'Invalid reset status')
    check(a.reset!='not-applicable' or not s.get('mission'),'Mission requires reset outcome')
    check(s.get('commit')==a.commit and s['phase']=='backup','Require Backup for this commit')
    check(a.reset!='unsafe-skipped' or a.note,'Explain skipped reset with -Note')
    backup=Path(s['backup'])
    check(hashes(backup,s['old'])==s['old'] and hashes(backup,s['databases'])==s['databases'],'Backup changed')
    subprocess.run(['pwsh','-NoProfile','-Command','if(Get-Process Eden.Server -ErrorAction SilentlyContinue){exit 1}'],check=True)
    s['reset']=a.reset
    checkpoint(path,s,'installing',a.note or a.reset)
    try:
        copy_checked(Path(s['candidate']),INST,s['files'])
    except Exception:
        copy_checked(backup,INST,s['old'])
        checkpoint(path,s,'files restored, check server')
        raise
    checkpoint(path,s,'installed, verify startup')
    s['ready']=subprocess.check_output(ps('Start-VerifiedEden.ps1'),text=True).strip()
    checkpoint(path,s,'ready')
    print(s['ready'])

def main(a):
    if a.action=='report':
        r=result(a.trx,a.filter.removeprefix('FullyQualifiedName=') if a.filter else None)
        print(r['passed'],'/',r['total'],r['failures'][:3],r['trx'])
        return
    if a.action=='knowledge':
        data=load(TOOLS/'Knowledge/map.json')
        print(data['commit'],'stale',stale())
        print(data['routes'][a.topic] if a.topic else list(data['routes']))
        return
    if a.action in ('context','compare','new'):
        check(a.run and re.fullmatch('[a-zA-Z0-9_-]+',a.run),'Use -Run')
        d=BASE/'Samples'/a.run
        check((d/'capture.json').exists(),'No finished capture')
        b=build(d,trx=a.trx)
        if a.action=='context':
            print(json.dumps(b,ensure_ascii=False,separators=(',',':')))
            return
        if a.action=='compare':
            print(a.run,b['origin'],b['error'] or '',b['counts'],'trackerGaps',b['trackerGaps'],
                  'review [TQ,Eden]',b['review'],'unknown',b['unknown'],d/'agent-detail.json')
            return
    path=statefile(a.task)
    tree=path.parents[2]
    if a.action=='new':
        check(b['usable'],'Check identity before creating Server task')
        check(not tree.exists(),'Task exists')
        print(git(SERVER,'status','-sb'),git(SERVER,'worktree','list'),flush=True)
        tree,base=Pool(ROOT).acquire(a.task)
        path=tree/'artifacts/mission/task-state.json'
        path.parent.mkdir(parents=True)
        checkpoint(path,dict(task=a.task,run=a.run,mission=b['missionId'],agent=b.get('agentId'),branch='task/'+a.task,
                    baseline=base,tree=str(tree),tests={}), 'created','attach_worktree before edits')
        print(git(tree,'status','-sb'),'attach_worktree',tree)
        return
    if a.action=='status' and not path.exists():
        saved=SERVER/'artifacts'/a.task/'mission/task-state.json'
        data=load(saved)
        print('archived',data['run'],data['phase'],data.get('note'),saved)
        return
    s=load(path)
    check(s['task']==a.task and tree==Path(s['tree']) and git(tree,'branch','--show-current')=='task/'+a.task,'Wrong tree')
    if a.action in ('test','replay'): check(not s.get('backup'),'Finish deployment before further tests')
    if a.action=='replay':
        check(s['mission'] and s['agent'],'Require verified identity')
        out=path.parent/('pilot-'+str(time.time_ns()))
        out.mkdir()
        log=out/'pilot.log'
        env=dict(os.environ,DOTNET_ROOT=str(ROOT/'dotnet'))
        env['PATH']=env['DOTNET_ROOT']+os.pathsep+env['PATH']
        with log.open('wb') as stream:
            code=subprocess.call(['pwsh','-NoProfile','-File',TOOLS/'Audit/Audit-Recorder.ps1','-Tree',tree,
                '-Recorder',BASE,'-Catalog',ROOT/'Data/catalog.sqlite','-Python',sys.executable,'-Output',out,'-ReportOnly'],
                cwd=tree,env=env,stdout=stream,stderr=subprocess.STDOUT)
        check((out/'pilots.trx').is_file(),str(log))
        b=build(BASE/'Samples'/s['run'],trx=out/'pilots.trx')
        s['pilot']=dict(trx=str(out/'pilots.trx'),source=source_digest(tree),exit=code)
        checkpoint(path,s,s['phase'],str(log))
        print(b['counts'],'trackerGaps',b['trackerGaps'],b['review'],b['error'],log)
        check(code==0 and not b['error'],'Inspect pilot log')
    elif a.action=='archive':
        head=git(tree,'rev-parse','HEAD')
        git(SERVER,'merge-base','--is-ancestor',head,'refs/heads/'+DEVELOPMENT)
        dest=SERVER/'artifacts'/a.task
        dest.mkdir(parents=True,exist_ok=True)
        s['head']=head
        checkpoint(path,s,s['phase'])
        archive=dest/'mission'
        shutil.copytree(path.parent,archive,ignore=shutil.ignore_patterns('isolated','tmp'))
        for phase,r in s['tests'].items():
            shutil.copy2(r['trx'],archive/(phase+'.trx'))
        print(archive)
    elif a.action=='status':
        print(s['run'],s['mission'],s['phase'],s['note'],{k:(v['passed'],v['total']) for k,v in s['tests'].items()},path)
    elif a.action=='checkpoint':
        check(a.note,'Use -Note')
        checkpoint(path,s,s['phase'],a.note)
    elif a.action=='test': test(a,path,s,tree)
    elif a.action in ('plan','backup','install'): deploy(a,path,s,tree)
    else: raise ValueError('Unknown action')

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('action')
    for arg in ('task','run','topic','filter','note','phase','commit','reset'): p.add_argument('--'+arg)
    p.add_argument('--file',action='append',default=[])
    p.add_argument('--world-snapshot',action='store_true')
    p.add_argument('--trx',type=Path)
    try: main(p.parse_args())
    except Exception as e:
        print(type(e).__name__,e,file=sys.stderr)
        sys.exit(1)
