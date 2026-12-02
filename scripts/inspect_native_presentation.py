#!/usr/bin/env python3
"""One whole-deck raster inspection using bundled LibreOffice; source stays unchanged."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pptx', required=True, type=Path)
    p.add_argument('--output-root', required=True, type=Path)
    p.add_argument('--soffice', required=True, type=Path, help='Bundled runtime executable only')
    p.add_argument('--pdftoppm', required=True, type=Path)
    a = p.parse_args()
    source = a.pptx.resolve(strict=True); out = a.output_root.resolve(); out.mkdir(mode=0o700)
    for name in ('home','tmp'): (out/name).mkdir()
    sha = lambda f:hashlib.sha256(f.read_bytes()).hexdigest()
    before = sha(source)
    env = {'PATH':'/usr/bin:/bin','HOME':str(out/'home'),'TMPDIR':str(out/'tmp')}
    calls = []
    def run(label, command):
        started = datetime.now(timezone.utc).isoformat()
        with (out/(label+'.stdout')).open('xb') as stdout, (out/(label+'.stderr')).open('xb') as stderr:
            proc = subprocess.Popen(command, cwd=out, env=env, stdin=subprocess.DEVNULL,
                                    stdout=stdout, stderr=stderr, start_new_session=True)
            try: code = proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                if proc.poll() is None: os.killpg(proc.pid, signal.SIGKILL)
                code = proc.wait(timeout=5)
                raise RuntimeError(label+' timed out')
        calls.append({'stage':label,'argv':command,'started':started,'exit':code})
        if code: raise RuntimeError(label+' failed')
    report = {'scope':'one whole-deck raster inspection of existing native PPTX',
              'pptx':str(source),'pptx_sha256':before,'raster_attempts':1,'model_calls':0,'cost':0}
    try:
        run('convert', [str(a.soffice.resolve(strict=True)), '-env:UserInstallation='+(out/'profile').as_uri(),
                        '--headless','--convert-to','pdf','--outdir',str(out),str(source)])
        pdf = out/(source.stem+'.pdf')
        assert pdf.is_file()
        run('raster', [str(a.pdftoppm.resolve(strict=True)), '-png','-scale-to','1200',str(pdf),str(out/'slide')])
        images = sorted(out.glob('slide-*.png'))
        assert len(images) == 3 and sha(source) == before
        report.update(status='RASTERIZED_FOR_REVIEW', pdf_sha256=sha(pdf),
                      images=[{'path':str(f),'sha256':sha(f)} for f in images], source_unchanged=True)
    except Exception as exc:
        report.update(status='FAILED',error=str(exc)); raise
    finally:
        report['calls'] = calls
        (out/'report.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report))


if __name__ == '__main__': main()
