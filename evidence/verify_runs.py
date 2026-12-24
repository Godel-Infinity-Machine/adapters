import json,sys
from pathlib import Path
root=Path(sys.argv[1])
print('CME-SpectrumBench  |  190 questions  |  agent / verifier checks')
for agent,expected in [('oracle',1.),('nop',0.)]:
    folder=root/agent
    summary=json.loads((folder/'result.json').read_text())
    results=list(folder.glob('*/result.json'))
    stats=summary['stats']
    assert len(results)==stats['n_completed_trials']==summary['n_total_trials']==190
    assert stats['n_errored_trials']==0
    observed={}
    for result in results:
        trial=json.loads(result.read_text())
        assert trial['config']['agent']['name']==agent and trial.get('exception_info') is None
        reward=float((result.parent/'verifier/reward.txt').read_text())
        assert reward==trial['verifier_result']['rewards']['reward']==expected
        observed[trial['task_name']]=reward
    assert set(observed)=={f'cme-spectrumbench/q{i:03d}' for i in range(1,191)}
    print(f'{agent:8} {len(observed)}/190 at reward {expected:.1f}     mean {sum(observed.values())/190:.3f}    errors {stats["n_errored_trials"]}')
