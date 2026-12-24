"""Stills with ChatGPT image generation through the Codex sign-in. Runs on the media machine.
Usage: gen.py <folder> [name ...]   reads <folder>/jobs.json {name: {prompt, shape[, ref, who]}}, writes <folder>/raw/<name>.png
A job with `ref` attaches <folder>/ref/<ref> as a reference picture; `who` says what to take from it."""
import json, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from PIL import Image
W = Path(sys.argv[1]).resolve()
CH = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
SESSION = re.compile(r'session id:\s*([0-9a-f-]{20,})')
J = json.load(open(W / 'jobs.json'))
for d in ('raw', 'logs', '.codex-runs'):
    (W / d).mkdir(exist_ok=True)


def full(j):
    return ('Call your built-in image generation tool right now, exactly once, with the image described below. ' + (j.get('who', '') + ' ' if j.get('ref') else '') +
            'Pass the description on in full, without adding style words of your own. Do not read any skill or documentation first. '
            'Do not copy, move, view, crop or edit the result and do not run any other command. After the tool returns, reply with the single word done.\n\n'
            f"Image ({j['shape']}): {j['prompt']}")


def once(name, n):
    j = J[name]
    sub = W / '.codex-runs' / name
    sub.mkdir(parents=True, exist_ok=True)
    cmd = ['nice', 'codex', 'exec', '--skip-git-repo-check', '-s', 'workspace-write', '-c', 'notify=[]', '-c', 'model_reasoning_effort="low"',
           '-C', str(sub), '--disable', 'hooks', '--disable', 'plugins']
    cmd += (['-i', str(W / 'ref' / j['ref'])] if j.get('ref') else []) + ['-']
    t = time.time()
    try:
        p = subprocess.run(cmd, input=full(j), capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return 'FAILED timeout'
    log = p.stdout + '\n' + p.stderr
    (W / 'logs' / f'{name}.try{n}.log').write_text(log)
    m = SESSION.search(log)
    if m and (CH / 'generated_images' / m.group(1)).is_dir():
        d = CH / 'generated_images' / m.group(1)
        made = sorted((f for f in d.iterdir() if f.suffix.lower() in ('.png', '.webp', '.jpg', '.jpeg')), key=lambda f: f.stat().st_mtime)
        if made:
            shutil.copy(made[-1], W / 'raw' / f'{name}.orig{made[-1].suffix}')        # untouched, with its origin data
            Image.open(made[-1]).convert('RGB').save(W / 'raw' / f'{name}.png')
            shutil.rmtree(d, ignore_errors=True)
            return f'ok {time.time() - t:.0f}s'
    return 'FAILED ' + log.strip()[-250:].replace('\n', ' / ')


def run(name):
    if (W / 'raw' / f'{name}.png').exists():
        return name, 'exists'
    for n in range(1, 4):
        r = once(name, n)
        if r.startswith('ok'):
            return name, f'{r} on try {n}'
        time.sleep(15)
    return name, 'GAVE UP ' + r


if __name__ == '__main__':
    with ThreadPoolExecutor(int(os.environ.get('N', '2'))) as ex:
        for n, s in ex.map(run, sys.argv[2:] or list(J)):
            print(json.dumps(dict(name=n, result=s)), flush=True)
