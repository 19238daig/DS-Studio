"""Run all configured backend test modules in bounded, fresh pytest processes."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def private_clusters():
    base = (ROOT/'.runtime').resolve()
    return {p.resolve() for pattern,leaf in [('database_test_*','data'),('lease-tests-*','pgdata')]
            for directory in base.glob(pattern) if (p:=directory/leaf).is_dir()}


def stop_orphaned_clusters(paths):
    """Only new, exact test-cluster paths; never the user's running database."""
    import os
    import psutil
    stopped = 0
    for data in sorted(paths):
        if not data.is_relative_to((ROOT/'.runtime').resolve()):
            raise RuntimeError('Test cluster escaped the private runtime directory')
        pid_file = data/'postmaster.pid'
        if not pid_file.is_file():
            continue
        try:
            lines = pid_file.read_text().splitlines()
            process = psutil.Process(int(lines[0]))
            command = process.cmdline()
            if (process.name().lower() not in {'postgres','postgres.exe'} or '-D' not in command or
                    Path(command[command.index('-D')+1]).resolve()!=data or
                    abs(process.create_time()-float(lines[2]))>5):
                continue
            executable = Path(process.exe()).with_name('pg_ctl.exe' if os.name=='nt' else 'pg_ctl')
        except (psutil.Error, ValueError, IndexError):
            continue
        result = subprocess.run([str(executable),'-D',str(data),'-m','fast','-w','stop'],
                                capture_output=True,timeout=45,
                                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:
            raise RuntimeError('A private test database did not stop cleanly')
        stopped += 1
    return stopped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--batch-size', type=int, default=12)
    args = parser.parse_args()
    if not 1<=args.batch_size<=40:
        parser.error('Batch size must be between 1 and 40 modules')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    from src.build_info import source_fingerprint
    initial = source_fingerprint(ROOT)
    settings = tomllib.loads((ROOT/'pyproject.toml').read_text(encoding='utf-8'))['tool']['pytest']['ini_options']
    files = sorted({p.relative_to(ROOT).as_posix() for folder in settings['testpaths']
                    for pattern in settings['python_files'] for p in (ROOT/folder).rglob(pattern) if p.is_file()})
    if not files:
        raise SystemExit('No configured test modules found')
    combined = ET.Element('testsuites', name='isolated_backend_batches')
    results = []
    failed = False
    for start in range(0,len(files),args.batch_size):
        number = start//args.batch_size+1
        subset = files[start:start+args.batch_size]
        junit = output/f'batch-{number:02}.xml'
        log = output/f'batch-{number:02}.log'
        previous_clusters = private_clusters()
        with log.open('wb') as stream:
            result = subprocess.run([sys.executable,'-m','pytest','-q',*subset,'--junitxml='+str(junit)],
                                    cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT,
                                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        row = dict(batch=number, files=subset, exit_code=result.returncode)
        row['orphaned_test_clusters_stopped'] = stop_orphaned_clusters(private_clusters()-previous_clusters)
        if junit.exists():
            document = ET.parse(junit).getroot()
            suites = [document] if document.tag=='testsuite' else list(document)
            for suite in suites:
                combined.append(suite)
            for key in ['tests','failures','errors','skipped']:
                row[key] = sum(int(s.get(key,0)) for s in suites)
        else:
            row['missing_junit'] = True
        failed |= result.returncode!=0 or row.get('missing_junit',False) or bool(row.get('errors',0) or row.get('failures',0))
        results.append(row)
        print(json.dumps({key:value for key,value in row.items() if key!='files'}),flush=True)
        (output/'batches.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
        ET.ElementTree(combined).write(output/'complete.xml',encoding='utf-8',xml_declaration=True)
    final = source_fingerprint(ROOT)
    tests = sum(int(s.get('tests',0)) for s in combined)
    skipped = sum(int(s.get('skipped',0)) for s in combined)
    failures = sum(int(s.get('failures',0)) for s in combined)
    errors = sum(int(s.get('errors',0)) for s in combined)
    report = dict(ok=not failed and initial==final, module_count=len(files), batches=len(results),
                  tests=tests, passed=tests-skipped-failures-errors, skipped=skipped, failures=failures, errors=errors,
                  initial_implementation_fingerprint=initial,final_implementation_fingerprint=final,
                  implementation_unchanged=initial==final)
    (output/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))
    return 0 if report['ok'] else 1


if __name__=='__main__':
    raise SystemExit(main())
