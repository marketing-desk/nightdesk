"""Joins a post's talking clips and lays the hook and captions over them. Runs on the media machine, in the tools venv.
Usage: edit.py <folder>             reads <folder>/clips/c1.mp4… and <folder>/edit.json {hook, hook_seconds, clips: [name…], say: [script…], cutaways: [name or null…], width}
       edit.py <folder> cover <k> [low|high]   makes final/cover.jpg from candidate frame k (1…) with the hook below her face (low) or above it (high)
Words and their timings come from listening to each clip, so captions match what is really said.
A cutaway is a still (raw/<name>.png) shown across the join between two clips while the voice carries on, so the cut itself is never seen.
Writes final/reel.mp4, final/cover.jpg, words.json, sound.json (each clip's voice pitch, loudness and pace), frames/<clip>.jpg (three frames
side by side, for the checker) and frames/covers.jpg (numbered candidate frames for the cover)."""
import difflib, json, re, subprocess, sys, wave
from pathlib import Path
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont
W = Path(sys.argv[1]).resolve()
FF = imageio_ffmpeg.get_ffmpeg_exe()
BOLD = '/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf'
E = json.load(open(W / 'edit.json'))
TAIL = 0.3          # seconds kept after the last word of a clip
LEAD = 0.25         # seconds kept before the first word when a clip opens on dead air
CUT = (0.7, 0.9)    # a cutaway covers this long before and after the join
COVERS = 6
SIZE = (0, 0)


def run(*a):
    subprocess.run([FF, '-v', 'error', '-y', *a], check=True)


def probe(path):
    """(seconds, width, height) of a clip."""
    err = subprocess.run([FF, '-i', str(path)], capture_output=True, text=True).stderr
    h, m, s = err.split('Duration: ')[1].split(',')[0].split(':')
    w, hh = map(int, re.search(r'Video:.*?(\d{3,4})x(\d{3,4})', err).groups())
    return int(h) * 3600 + int(m) * 60 + float(s), w, hh


def listen(names):
    """Each clip is heard once; a fresh download deletes its saved words."""
    out, model = {}, None
    for n in names:
        saved, wav = W / 'clips' / f'{n}.words.json', W / 'clips' / f'{n}.wav'
        if not wav.exists() or not saved.exists():
            run('-i', str(W / 'clips' / f'{n}.mp4'), '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(wav))
        if not saved.exists():
            if model is None:
                from faster_whisper import WhisperModel
                model = WhisperModel('small.en', device='cpu', compute_type='int8')
            segs, _ = model.transcribe(str(wav), word_timestamps=True)
            saved.write_text(json.dumps([[round(w.start, 2), round(w.end, 2), w.word.strip()] for s in segs for w in s.words]))
        out[n] = json.loads(saved.read_text())
    return out


def voice(path, a, b):
    """(median pitch in Hz, loudness in dB) of the speech between a and b seconds. Pitch 0 means none could be measured."""
    with wave.open(str(path)) as f:
        sr = f.getframerate()
        x = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    x = x[int(a * sr):int(b * sr)]
    n, hop, lo, hi = int(sr * 0.04), int(sr * 0.02), sr // 350, sr // 70
    frames = [x[i:i + n] for i in range(0, len(x) - n, hop)]
    rms = np.array([float(np.sqrt((f * f).mean())) for f in frames])
    if not len(rms) or rms.max() == 0:
        return 0, -99
    f0 = []
    for f, r in zip(frames, rms):
        if r < 0.25 * rms.max():
            continue
        f = f - f.mean()
        c = np.correlate(f, f, 'full')[n - 1:]
        if c[0] <= 0:
            continue
        k = lo + int(np.argmax(c[lo:hi]))
        if c[k] / c[0] > 0.45:
            f0.append(sr / k)
    return (round(float(np.median(f0)), 1) if f0 else 0), round(float(20 * np.log10(np.sqrt((x * x).mean()) + 1e-9)), 1)


def spelled(words, say):
    """The heard words with the script's own spelling and punctuation, so a caption ends where a sentence does. Words that differ stay as heard."""
    bare = lambda w: re.sub(r"[^a-z0-9']", '', w.lower().replace('’', "'"))
    script = say.split()
    out = [list(w) for w in words]
    for a, b, n in difflib.SequenceMatcher(None, [bare(w[2]) for w in words], [bare(w) for w in script], autojunk=False).get_matching_blocks():
        for k in range(n):
            out[a + k][2] = script[b + k]
    return out


def groups(words, most=5, chars=30):
    """Short caption lines that break at punctuation and at pauses."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        text = ' '.join(x[2] for x in cur)
        gap = words[i + 1][0] - w[1] if i + 1 < len(words) else 9
        nxt = len(words[i + 1][2]) if i + 1 < len(words) else 0
        if w[2][-1] in '.?!,' or gap > 0.35 or len(cur) >= most or len(text) + 1 + nxt > chars:
            out.append([cur[0][0], cur[-1][1], text.rstrip(',')])
            cur = []
    for a, b in zip(out, out[1:]):          # a line stays up until the next one, across short gaps
        if b[0] - a[1] < 0.6:
            a[1] = b[0]
    return out


def card(text, path, y, size, width=0.82, under=None):
    """The words on white rounded strips, on a clear layer or over the picture `under`."""
    im = Image.open(under).convert('RGBA') if under else Image.new('RGBA', SIZE, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(BOLD, size)
    lines, line = [], ''
    for word in text.split():
        t = f'{line} {word}'.strip()
        if d.textlength(t, font=f) <= SIZE[0] * width or not line:
            line = t
        else:
            lines.append(line)
            line = word
    lines.append(line)
    asc, desc = f.getmetrics()
    px, py = round(size * 0.34), round(size * 0.16)
    lh = asc + desc + 2 * py
    top = round(SIZE[1] * y)
    for ln in lines:
        tl = d.textlength(ln, font=f)
        x = (SIZE[0] - tl) / 2
        d.rounded_rectangle((round(x - px), top, round(x + tl + px), top + lh), radius=round(size * 0.18), fill='white')
        d.text((x, top + py), ln, font=f, fill='black')
        top += lh
    if under:
        im.convert('RGB').save(path, quality=92)
    else:
        im.save(path)


def cover(k, words='low'):
    """The cover is a chosen frame with the hook on it, clear of her face and inside the part a profile grid keeps (the middle three quarters).
    In a selfie her face fills the upper middle, so the words go across her chest unless told she is low in the frame."""
    global SIZE
    src = W / 'frames' / f'cover.{k}.png'
    SIZE = Image.open(src).size
    card(E['hook'], W / 'final' / 'cover.jpg', 0.135 if words == 'high' else 0.60, round(SIZE[0] * 0.07), width=0.74, under=src)


def main():
    global SIZE
    for d in ('caps', 'final', 'frames'):
        (W / d).mkdir(exist_ok=True)
    names = E['clips']
    words = listen(names)
    json.dump(words, open(W / 'words.json', 'w'))
    if any(not words[n] for n in names):
        sys.exit('nothing was said in: ' + ', '.join(n for n in names if not words[n]))
    _, w0, h0 = probe(W / 'clips' / f'{names[0]}.mp4')
    width = int(E.get('width') or w0)
    SIZE = (width, round(width * h0 / w0 / 2) * 2)
    look = f'scale={SIZE[0]}:{SIZE[1]}:flags=lanczos' + (',unsharp=5:5:0.35' if width > w0 else '')
    overlays, cuts, sound, t0 = [], [], {}, 0.0
    for n in names:
        clip = W / 'clips' / f'{n}.mp4'
        first = words[n][0][0]
        start = round(max(0.0, first - LEAD), 2) if first > 0.6 else 0.0
        end = round(min(words[n][-1][1] + TAIL, probe(clip)[0]), 2)
        cuts.append((n, start, end))
        pitch, loud = voice(W / 'clips' / f'{n}.wav', first, words[n][-1][1])
        sound[n] = dict(pitch=pitch, loud=loud, starts_at=first, pace=round(len(words[n]) / max(0.5, words[n][-1][1] - first), 2))
        for k, at in enumerate((0.25, 0.5, 0.85)):
            run('-ss', f'{start + (end - start) * at:.2f}', '-i', str(clip), '-frames:v', '1', '-vf', 'scale=432:-2', str(W / 'frames' / f'{n}.{k}.png'))
        parts = [Image.open(W / 'frames' / f'{n}.{k}.png') for k in range(3)]
        strip = Image.new('RGB', (sum(p.width for p in parts) + 16, parts[0].height), 'white')
        x = 0
        for p in parts:
            strip.paste(p, (x, 0))
            x += p.width + 8
        strip.save(W / 'frames' / f'{n}.jpg', quality=85)
        for a, b, text in groups(spelled(words[n], dict(zip(names, E.get('say') or [])).get(n, ''))):
            p = W / 'caps' / f'{len(overlays):02d}.png'
            card(text, p, 0.66, round(SIZE[0] * 0.0556))
            overlays.append((p, round(t0 + a - start, 2), round(t0 + min(b, end) - start, 2)))
        t0 += end - start
    json.dump(sound, open(W / 'sound.json', 'w'))
    hook = W / 'caps' / 'hook.png'
    card(E['hook'], hook, 0.10, round(SIZE[0] * 0.064))
    overlays.append((hook, 0, E.get('hook_seconds', 3.0)))

    # candidate cover frames, from the first clip, before any words are laid on
    n, start, end = cuts[0]
    small = []
    for k in range(COVERS):
        at = start + min(end - start - 0.1, 0.5 + k * 0.4)
        run('-ss', f'{at:.2f}', '-i', str(W / 'clips' / f'{n}.mp4'), '-frames:v', '1', '-vf', look, str(W / 'frames' / f'cover.{k + 1}.png'))
        im = Image.open(W / 'frames' / f'cover.{k + 1}.png')
        im.thumbnail((300, 540))
        small.append(im)
    sheet = Image.new('RGB', (sum(p.width for p in small) + 8 * (COVERS - 1), small[0].height + 44), 'white')
    d, f, x = ImageDraw.Draw(sheet), ImageFont.truetype(BOLD, 30), 0
    for k, p in enumerate(small):
        sheet.paste(p, (x, 0))
        d.text((x + p.width / 2 - 8, p.height + 5), str(k + 1), font=f, fill='black')
        x += p.width + 8
    sheet.save(W / 'frames' / 'covers.jpg', quality=85)

    args, parts = [], []
    for i, (n, start, end) in enumerate(cuts):
        args += ['-ss', str(start), '-t', f'{end - start:.2f}', '-i', str(W / 'clips' / f'{n}.mp4')]
        parts.append(f'[{i}:v]{look},setsar=1,fps=30[v{i}];[{i}:a]aresample=48000,afade=t=in:d=0.03,afade=t=out:st={end - start - 0.08:.2f}:d=0.08[a{i}]')
    k = len(cuts)
    parts.append(''.join(f'[v{i}][a{i}]' for i in range(k)) + f'concat=n={k}:v=1:a=1[v][a0]')
    parts.append('[a0]loudnorm=I=-16:TP=-1.5[a]')
    last, idx, at, shown = 'v', k, 0.0, []
    for j, name in enumerate((E.get('cutaways') or [])[:k - 1]):       # one per join, laid under the captions
        at += cuts[j][2] - cuts[j][1]
        if not name or not (W / 'raw' / f'{name}.png').exists():
            continue
        a, b = round(at - CUT[0], 2), round(at + CUT[1], 2)
        big = (round(SIZE[0] * 1.1 / 2) * 2, round(SIZE[1] * 1.1 / 2) * 2)
        args += ['-loop', '1', '-framerate', '30', '-t', f'{b - a:.2f}', '-i', str(W / 'raw' / f'{name}.png')]
        parts.append(f"[{idx}:v]scale={big[0]}:{big[1]}:force_original_aspect_ratio=increase,crop={SIZE[0]}:{SIZE[1]}:x='(iw-ow)/2+{SIZE[0] * 0.012:.0f}*t':y='(ih-oh)/2-{SIZE[1] * 0.006:.0f}*t',"
                     f"setsar=1,fps=30,setpts=PTS+{a}/TB[k{j}];[{last}][k{j}]overlay=enable='between(t,{a},{b})':eof_action=pass[x{j}]")
        last, idx = f'x{j}', idx + 1
        shown.append((name, a, b))
    for j, (p, a, b) in enumerate(overlays):
        args += ['-i', str(p)]
        parts.append(f"[{last}][{idx + j}:v]overlay=enable='between(t,{a},{b})'[o{j}]")
        last = f'o{j}'
    run(*args, '-filter_complex', ';'.join(parts), '-map', f'[{last}]', '-map', '[a]', '-c:v', 'libx264', '-crf', '18', '-preset', 'medium', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', str(W / 'final' / 'reel.mp4'))
    cover(min(3, COVERS))
    print(json.dumps(dict(seconds=round(t0, 2), size=SIZE, captions=len(overlays) - 1, cuts=cuts, cutaways=shown)))


if __name__ == '__main__':
    if sys.argv[2:3] == ['cover']:
        cover(int(sys.argv[3]), sys.argv[4] if sys.argv[4:] else 'low')
    else:
        main()
