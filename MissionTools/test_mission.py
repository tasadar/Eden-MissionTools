"""Read existing artifacts. Fake process, save and deployment operations in a private temporary directory."""
import tempfile,unittest,contextlib,io
from unittest.mock import patch
from types import SimpleNamespace
import mission as w
import brief

class Workflow(unittest.TestCase):
    def test_tracker_regression_in_archived_pilot(self):
        with patch.object(brief,'save'):
            b=w.build(w.BASE/'Samples/TQ-002',trx=brief.ARCHIVE/'installed.trx')
        self.assertEqual(b['counts']['gap'],1)
        self.assertEqual([x['action'] for x in b['trackerGaps'] if 'action' in x],['Activate Gate','Approach'])
        self.assertIn(22091,[x.get('room') for x in b['trackerGaps']])

    def test_evidence(self):
        for run in ['TQ-004','TQ-005']:
            folder=w.BASE/'Samples'/run
            with patch.object(brief,'save') as writer:
                b=w.build(folder,trx=brief.ARCHIVE/"installed.trx")
                detail=writer.call_args_list[0].args[1]
            self.assertTrue(b['usable'])
            self.assertFalse(b['error'])
            self.assertTrue(0<len(b['frames'])<=9)
            self.assertTrue(all((folder/f).is_file() for f in b['frames']))
            self.assertTrue({'credit','standing','peakGroup','effect','Complete Mission'}<=set(sum(b['frames'].values(),[])))
            self.assertIn('waves',b['unknown'])
            if run=='TQ-004':
                self.assertEqual(b['review']['netIsk'],[219820,150000])
                self.assertEqual(b['combat']['to']['zeroHits'],8)
                self.assertEqual(b['observed']['peakGroup']['Blood Raider Rookie'],2)
            else:
                self.assertEqual(b['repairHP'],[2,24,24])
                self.assertEqual(b['standingCandidates'],[['Navai Mosten','2026.12.26','+0.603']])
                self.assertEqual(b['credits'],[93450])
                self.assertEqual(detail['definition']['chain']['nextMissionId'],15119)
                self.assertIn('repairHp',b['unknown'])
        with patch.object(brief,'save'),patch.object(brief,'snapshot',return_value=False):
            self.assertTrue(w.build(folder)['error'])
            self.assertFalse(w.build(folder,15111)['usable'])
        with patch.object(brief,'save'),patch.object(brief,'load_runs',return_value=[]):
            other=w.build(folder)
            self.assertFalse(other['usable'])
            self.assertFalse(other['review'])

    def test_replay(self):
        for task in ('tq004-disrupt','tq005-repair'):
            base=w.SERVER/'artifacts'/task
            method=(base/'validation.txt').read_text(encoding='utf-8-sig').splitlines()[2].split('=')[1]
            for name,count in [('source-before',0),('source',1),('baseline',0),('after',1)]:
                r=w.result(base/'results'/(name+'.trx'),method)
                self.assertEqual((r['passed'],r['total']),(count,1))
            with self.assertRaises(ValueError): w.result(base/'results/after.trx','Other')
        self.assertEqual(w.result(base/'results/related.trx')['passed'],226)

    def test_copy_and_deploy(self):
        self.run_deploy(w.FULL_PHASES, snapshot=True)

    def test_fast_deploy(self):
        self.run_deploy(('fast',))

    def test_fast_related(self):
        self.run_deploy(('fast','related'))

    def run_deploy(self, phases, snapshot=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=w.Path(tmp)
            inst=root/'EpochServer'
            (inst/'content').mkdir(parents=True)
            tree=root/'Worktrees/Server/demo'
            path=tree/'artifacts/mission/task-state.json'
            path.parent.mkdir(parents=True)
            backup=root/'Backup-Start/test'
            backup.mkdir(parents=True)
            if snapshot:
                for db in ['world.sqlite','world.sqlite.mods.sqlite']: (backup/db).write_bytes(b'dummy')
            files=['Eden.World.dll','Eden.World.pdb']
            for f in files: (inst/f).write_bytes(b'old')
            history=w.SERVER/'artifacts/tq005-repair/results'
            method='FullyQualifiedName=Eden.Protocol.Tests.Agents.CareerMissionTests.NavaiRepairCompletesBeforeVesselWarpsAway'
            args=SimpleNamespace(task='demo',commit='a'*40,reset='unsafe-skipped',note='fixture',filter=method,file=files[:1])
            args.world_snapshot=snapshot
            s=dict(tests={})
            def fake_test(cmd,**kwargs):
                phase=args.phase or 'fast'
                temp=w.Path(kwargs['env']['EDEN_TEST_TEMP_DIRECTORY'])
                self.assertEqual(temp,path.parent/'tmp')
                self.assertTrue(temp.is_dir())
                if phase in ('fast','before','after'):
                    feature=tree/'artifacts/feature-tests'
                    results=feature/'results'/phase
                    results.mkdir(parents=True)
                    bin=feature/'bin/Eden.Protocol.Tests/debug'
                    bin.mkdir(parents=True,exist_ok=True)
                    for f in files+['Eden.Protocol.Tests.dll']: (bin/f).write_bytes(b'new')
                else:
                    results=cmd[-1]
                    self.assertEqual((cmd[2].parent/files[0]).read_bytes(),b'old' if phase=='baseline' else b'new')
                name={'before':'source-before','after':'source','baseline':'baseline'}.get(phase,'after')
                w.shutil.copy2(history/(name+'.trx'),results/'tests.trx')
                return int(phase in ('before','baseline'))
            def git(repo,*opts):
                if opts[0]=='branch': return w.DEVELOPMENT
                return '' if opts[0]=='status' else args.commit
            with patch.multiple(w,ROOT=root,INST=inst,git=git,source_digest=lambda tree:'checked'), \
                    patch.object(w.subprocess,'call',fake_test),patch.object(w.subprocess,'run'), \
                    patch.object(w.subprocess,'check_output',side_effect=[str(backup),'ready test']) as output, \
                    contextlib.redirect_stdout(io.StringIO()):
                for phase in phases:
                    args.phase=None if phase=='fast' else phase
                    w.test(args,path,s,tree)
                    s=w.load(path)
                if 'fast' in phases:
                    self.assertFalse(list(tree.rglob('isolated')))
                    self.assertEqual(list(s['tests']),list(phases))
                with self.assertRaises(ValueError): w.names(['../Eden.World.dll'])
                args.action='plan'
                w.deploy(args,path,s,tree)
                candidate=w.Path(s['candidate'])/files[0]
                candidate.write_bytes(b'changed')
                with self.assertRaises(ValueError): w.deploy(args,path,s,tree)
                candidate.write_bytes(b'new')
                args.action='backup'
                w.deploy(args,path,s,tree)
                self.assertEqual('-WorldSnapshot' in output.call_args.args[0],snapshot)
                self.assertEqual(bool(s['databases']),snapshot)
                self.assertEqual((backup/files[0]).read_bytes(),b'old')
                args.action='install'
                args.reset=None
                with self.assertRaises(ValueError): w.deploy(args,path,s,tree)
                args.reset='verified'
                args.note=None
                w.deploy(args,path,s,tree)
                self.assertEqual(w.load(path)['phase'],'ready')
                self.assertEqual((inst/files[0]).read_bytes(),b'new')

if __name__=='__main__': unittest.main()
