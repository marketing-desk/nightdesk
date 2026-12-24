"""Draws docs/agents-light.svg and docs/agents-dark.svg, the diagram in the README. Run: python3 docs/agents.py"""
from pathlib import Path
B, H, P, Y0 = 190, 56, 84, 250
cols = [12, 330, 648]; o = []
def box(x, y, t, s, kind="code", w=B, h=H):
    st = dict(agent='fill="var(--agent)"', you='fill="var(--ink)"', code='fill="var(--bg)" stroke="var(--ink)" stroke-width="1.25"',
              off='fill="none" stroke="var(--soft)" stroke-width="1.25" stroke-dasharray="5 4"')[kind]
    c = dict(agent="var(--on)", you="var(--bg)", code="var(--ink)", off="var(--soft)")[kind]
    m = x + w / 2
    o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" {st}/><text x="{m}" y="{y+h/2-3}" text-anchor="middle" font-size="15" font-weight="600" fill="{c}">{t}</text>'
             f'<text x="{m}" y="{y+h/2+15}" text-anchor="middle" font-size="12.5" fill="{c}">{s}</text>')
def line(pts, dash=False):
    d = ' stroke-dasharray="5 4"' if dash else ''
    k = "soft" if dash else "ink"
    o.append(f'<polyline points="{" ".join(f"{a},{b}" for a, b in pts)}" fill="none" stroke="var(--{k})" stroke-width="1.5"{d} marker-end="url(#{k})"/>')
def text(x, y, t, size=12.5, anchor="start", weight=400, fill="ink"):
    o.append(f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}" fill="var(--{fill})">{t}</text>')
row = lambda n: Y0 + P * n
bx = [c + 30 for c in cols]
for c in cols: o.append(f'<rect x="{c}" y="206" width="300" height="454" fill="var(--zone)"/>')
# top
box(330, 10, "You", "set the rules and approve posts", "you", 300)
line([(480, 66), (480, 104)])
o.append('<rect x="12" y="108" width="936" height="60" rx="4" fill="var(--bg)" stroke="var(--ink)" stroke-width="2.5"/>')
text(480, 134, "The desk: plain code, in charge of every agent", 16, "middle", 600)
text(480, 154, "Started every day by a timer. Runs the steps in order, holds the only memory, enforces the rules and the spending cap", 13, "middle")
for c, t in zip(cols, ("Plan, once a week", "Make, post by post", "Post and learn")):
    line([(c + 125, 168), (c + 125, 202)]); text(c + 30, 233, t, 15, weight=600)
# plan
x = bx[0]
box(x, row(0), "Trend engine", "what is working right now"); box(x, row(1), "Writer", "drafts the week's posts", "agent"); box(x, row(2), "Critic", "refuses weak drafts", "agent")
box(x, row(3), "Fact checker", "looks up every claim", "agent"); box(x, row(4), "Kept drafts", "ready to be made")
def down(x, a): line([(x + 95, row(a) + H), (x + 95, row(a + 1) - 4)])
for i in range(4): down(x, i)
def back(x, a, b, words):
    r = x + B
    line([(r, row(a) + 28), (r + 14, row(a) + 28), (r + 14, row(b) + 28), (r + 4, row(b) + 28)])
    for i, w in enumerate(words): text(r + 20, row(b) + 58 + 16 * i, w)
back(x, 3, 1, ("sent back,", "twice at", "most"))
o.append(f'<path d="M{x + B} {row(2) + 28}h14" stroke="var(--ink)" stroke-width="1.5"/>')
line([(x + B, row(4) + 28), (321, row(4) + 28), (321, row(0) + 28), (bx[1] - 4, row(0) + 28)])
# make
x = bx[1]
box(x, row(0), "Director", "plans each shot and clip", "agent"); box(x, row(1), "Image and video tools", "ChatGPT images, Seedance")
box(x, row(2), "Checker", "refuses what looks fake", "agent"); box(x, row(3), "Cover picker", "chooses a video's cover", "agent"); box(x, row(4), "Finished post", "words and captions added")
for i in range(4): down(x, i)
back(x, 2, 1, ("made", "again with", "the fix"))
line([(x + B, row(4) + 28), (639, row(4) + 28), (639, row(0) + 28), (bx[2] - 4, row(0) + 28)])
# post
x = bx[2]
box(x, row(0), "Publisher", "on hold, if nothing is paused"); box(x, row(1), "You approve", "in Zernio, once finished", "you"); box(x, row(2), "Zernio posts it", "at the time you set")
box(x, row(3), "Results", "views, likes, saves, shares"); box(x, row(4), "Topic review", "more of what works")
for i in range(4): down(x, i)
line([(x + 95, row(4) + H), (x + 95, 684), (26, 684), (26, row(1) + 28), (bx[0] - 4, row(1) + 28)])
text(480, 703, "topics that did well get more of the next week's posts", 12.5, "middle")
# training
o.append('<rect x="12" y="724" width="936" height="112" fill="var(--zone)"/>')
text(30, 751, "Training, run by hand: improves the instructions the agents above work from", 15, weight=600)
tx = [30, 262, 494, 726]
box(tx[0], 766, "Test cases", "plus 127 real video pairs", w=204); box(tx[1], 766, "Grader and Picker", "mark the work", "agent", 204)
box(tx[2], 766, "Rewriter", "suggests new instructions", "agent", 204); box(tx[3], 766, "Keep or drop", "kept only if it scores higher", w=204)
for a in range(3): line([(tx[a] + 204, 794), (tx[a + 1] - 4, 794)])
claim = "You sit at the top, plain code runs every step, and six agents do the weekly work in two groups: Writer, Critic and Fact checker plan, then Director, Checker and Cover picker make. Results feed back to the Writer."
svg = (f'<svg viewBox="0 0 960 846" role="img" aria-label="{claim}"><defs>' + "".join(
    f'<marker id="{k}" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L8 4L0 8z" fill="var(--{k})"/></marker>' for k in ("ink", "soft")) + "</defs>" + "".join(o) + "</svg>")
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
COLOURS = dict(light=dict(bg="#ffffff", ink="#14161a", soft="#5d636d", zone="#eff1f4", agent="#24428f", on="#ffffff"),
               dark=dict(bg="#0d1117", ink="#eceef1", soft="#a3a9b3", zone="#1b2028", agent="#9db4f5", on="#0b1533"))
for theme, colours in COLOURS.items():
    out = svg.replace("<svg ", f'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="846" font-family="{FONT}" ', 1)
    for name, value in colours.items():
        out = out.replace(f"var(--{name})", value)
    out = out.replace("</defs>", f'</defs><rect width="960" height="846" fill="{colours["bg"]}"/>', 1)
    (Path(__file__).parent / f"agents-{theme}.svg").write_text(out)
