"""Lays the real words over finished stills. Runs on the media machine. No model draws any letter.
Usage: render.py <folder>   reads <folder>/render.json, a list of
  {src, out, size: [w, h], text, place: top|bottom, swatches: [{name, hex}], footer}
PNG output keeps the generator's origin data block; JPEG output cannot carry it."""
import json, struct, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
W = Path(sys.argv[1]).resolve()
FONTS = '/usr/share/fonts/truetype/liberation2/LiberationSans-%s.ttf'
BOLD, REGULAR = FONTS % 'Bold', FONTS % 'Regular'
if not Path(BOLD).exists():         # a Mac: Arial has the same letter widths
    BOLD, REGULAR = ('/System/Library/Fonts/Supplemental/Arial%s.ttf' % s for s in (' Bold', ''))


def origin(path, kind=b'caBX'):
    d = open(path, 'rb').read()
    i = 8
    while i < len(d):
        n, t = struct.unpack('>I4s', d[i:i + 8])
        if t == kind:
            return d[i:i + 12 + n]
        i += 12 + n


def cover(im, w, h):
    """Fills w x h from the middle of the picture, without stretching it."""
    r = max(w / im.width, h / im.height)
    im = im.resize((round(im.width * r), round(im.height * r)), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def wrap(d, text, font, width):
    lines, line = [], ''
    for word in text.split():
        t = f'{line} {word}'.strip()
        if d.textlength(t, font=font) <= width or not line:
            line = t
        else:
            lines.append(line)
            line = word
    return lines + [line] if line else lines


def boxed(im, text, place, top=0.085, bottom=0.80):
    """Black words on white boxes, one per line, centred: the plain caption look of a phone video app."""
    d = ImageDraw.Draw(im)
    w, h = im.size
    size = round(w * (0.062 if len(text) <= 46 else 0.054 if len(text) <= 80 else 0.047))
    f = ImageFont.truetype(BOLD, size)
    lines = wrap(d, text, f, w * 0.80)
    asc, desc = f.getmetrics()
    px, py = round(size * 0.34), round(size * 0.16)
    lh = asc + desc + 2 * py
    y = round(h * top) if place == 'top' else round(h * bottom) - lh * len(lines)
    for line in lines:
        tl = d.textlength(line, font=f)
        x = (w - tl) / 2
        d.rounded_rectangle((round(x - px), y, round(x + tl + px), y + lh), radius=round(size * 0.18), fill='white')
        d.text((x, y + py), line, font=f, fill='black')
        y += lh
    return im


def strip(w, swatches, footer):
    """A band of real colour swatches with their names, placed under the photo."""
    h = round(w * 0.27)
    band = Image.new('RGB', (w, h), 'white')
    d = ImageDraw.Draw(band)
    n = len(swatches)
    gap, side = round(w * 0.018), round(w * 0.05)
    sw = (w - 2 * side - gap * (n - 1)) / n
    f = ImageFont.truetype(REGULAR, round(w * 0.0225))
    top, sh = round(h * 0.14), round(h * 0.50)
    for i, s in enumerate(swatches):
        x = side + i * (sw + gap)
        d.rectangle((round(x), top, round(x + sw), top + sh), fill=s['hex'], outline='#d9d9d9')
        lines = wrap(d, s['name'], f, sw)
        for k, line in enumerate(lines[:2]):
            d.text((round(x + (sw - d.textlength(line, font=f)) / 2), top + sh + round(h * 0.05) + k * round(w * 0.028)), line, font=f, fill='#222222')
    if footer:
        ff = ImageFont.truetype(REGULAR, round(w * 0.02))
        d.text((w - side - d.textlength(footer, font=ff), h - round(h * 0.13)), footer, font=ff, fill='#6b6b6b')
    return band


for job in json.load(open(W / 'render.json')):
    src = W / job['src']
    w, h = job['size']
    if job.get('swatches'):
        band = strip(w, job['swatches'], job.get('footer', ''))
        im = Image.new('RGB', (w, h), 'white')
        im.paste(cover(Image.open(src).convert('RGB'), w, h - band.height), (0, 0))
        im.paste(band, (0, h - band.height))
    else:
        im = cover(Image.open(src).convert('RGB'), w, h)
    if job.get('text'):
        im = boxed(im, job['text'], job.get('place', 'top'))
    out = W / job['out']
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix == '.png':
        im.save(out)
        orig = next(iter(sorted(src.parent.glob(src.stem + '.orig.png'))), None)
        block = origin(orig) if orig else None
        if block:
            d = open(out, 'rb').read()
            open(out, 'wb').write(d[:33] + block + d[33:])
    else:
        im.save(out, quality=90)
    print(json.dumps(dict(out=job['out'], size=im.size)), flush=True)
