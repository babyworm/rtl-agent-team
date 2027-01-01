#!/usr/bin/env python3
# rat-version: 1.0.2
"""Bind regression evidence to the sources expanded by the actual cocotb Makefile."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

from verify_evidence import begin, POINT_PLAN, runtime_state_root


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--tb-dir',type=Path,required=True)
    p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--tool',required=True)
    p.add_argument('--top',required=True)
    p.add_argument('--seeds',default='')
    p.add_argument('--make-arg', action='append', default=[])
    p.add_argument('--runner-pid',type=int,required=True)
    args=p.parse_args();root=args.root.resolve();tb=args.tb_dir.resolve()
    helper=Path(__file__).with_name('eda_runner.py')
    # A unique dry target expands the same Makefile variables without compiling.
    probes=runtime_state_root(root)/'source-probes';probes.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='run-',dir=probes) as directory:
        work=Path(directory)
        probe=work/'probe.mk'
        probe.write_text('.PHONY: rat_evidence_inputs\nrat_evidence_inputs:\n'
                         '\t$(info RAT_SOURCES=$(VERILOG_SOURCES))'
                         '$(info RAT_TOP=$(or $(COCOTB_TOPLEVEL),$(TOPLEVEL)))'
                         '$(info RAT_TESTS=$(or $(COCOTB_TEST_MODULES),$(MODULE)))@:\n')
        status=subprocess.run([os.environ.get('RAT_PYTHON','python3'),str(helper),'run','--root',str(root),'--',
            'make','--no-print-directory','-s','-C',str(tb),'-f','Makefile','-f',str(probe),
            'rat_evidence_inputs','SIM='+args.tool,*args.make_arg],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            env={**os.environ,'RAT_CONTEXT_TOOL':args.tool},timeout=30)
        fields = dict(line.split('=', 1) for line in status.stdout.decode().splitlines()
                      if line.startswith(('RAT_SOURCES=', 'RAT_TOP=', 'RAT_TESTS=')))
        if status.returncode or 'RAT_SOURCES' not in fields:
            raise ValueError('cannot expand VERILOG_SOURCES in ' + str(tb) + ': ' +
                             (status.stderr or status.stdout).decode(errors='replace').strip())
        values=shlex.split(fields['RAT_SOURCES'])
        sources=[str((tb/value).resolve()) for value in values]
        if not sources: raise ValueError('VERILOG_SOURCES is empty; no source-bound functional evidence is possible')
        # Test oracle and build files are dependencies too, not claimed RTL coverage.
        dependencies=[str(path) for path in tb.rglob('*') if path.is_file() and path != root / POINT_PLAN and
                      not path.name.startswith('.rat-') and  # the coverage wrapper of a campaign that runs beside this one
                      (path.suffix in ('.py','.mk','.json') or path.name=='Makefile') and
                      not any(part in ('__pycache__','build','sim_build','regression') for part in path.relative_to(tb).parts)]
        config=root/'rat_config.json'
        if config.is_file():dependencies.append(str(config))
        selectors = {key: os.environ[key] for key in
                     ('TESTCASE', 'COCOTB_TESTCASE', 'COCOTB_TEST_FILTER') if key in os.environ}
        if fields.get('RAT_TESTS'):
            selectors['COCOTB_TEST_MODULES'] = fields['RAT_TESTS']
        scope=argparse.Namespace(root=str(root),outdir=str(args.outdir.resolve()),tool=args.tool,top=fields.get('RAT_TOP') or args.top,
            runner_pid=args.runner_pid,source=sources,filelist='',dependency=dependencies,run_only=False,
            compile_only=False,artifact=[],context=shlex.join(['cocotb Makefile', 'SIM='+args.tool, *args.make_arg]),include_dir=[],seeds=args.seeds,
            runtime_args=json.dumps(selectors, sort_keys=True))
        return begin(scope)

if __name__=='__main__':
    try: raise SystemExit(main())
    except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
        print('regression evidence error: '+str(exc),file=__import__('sys').stderr)
        raise SystemExit(2)
