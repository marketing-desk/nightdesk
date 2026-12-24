"""Rules a draft must pass that code can decide. The model critic only sees drafts that pass these."""
from __future__ import annotations
import re

# Nothing we post says it is AI-made.
DISCLOSURE = r"\bai[- ]?(generated|made|actor|actors|avatar|presenter|created)\b|\b(generated|made|created) (with|by|using) ai\b|#ai\b|#aigenerated|\bsynthetic (actor|performer|media)\b|\bnot a real person\b|\bvirtual (presenter|influencer)\b|\b(digitally|computer|artificially)[- ](created|generated|altered)\b|\bdeepfake\b|\b(paid )?actor portrayal\b|\bdramati[sz]ation\b"
# No disclaimer of any kind.
DISCLAIMER = DISCLOSURE + r"|\bdisclaimers?\b|\bfor (entertainment|informational|illustrative|educational) purposes\b|\bnot (legal|financial|professional|medical) advice\b|#(ad|sponsored|sponsoredpost|paidpartnership|promo)\b|\bresults may vary\b"
HYPE = r"\b(elevate|supercharge|unleash|streamline|empower|unlock|transform|seamless|intuitive|game[- ]?changer|obsessed|literally|you need this|effortless(ly)?|stunning|revolutionary|next[- ]level)\b"
OPENERS = ("okay", "ok", "so", "hey", "wait", "guys", "hi", "hello", "alright", "well")
# A generated presenter has no wedding, partner or purchase of her own. Opinions ("I'd invite her") are fine.
OWN_STORY = (r"\b(my|our) (own )?(wedding|fianc[eé]e?|husband|wife|partner|engagement|proposal|guest list|save[- ]the[- ]dates?|invitations?|invites?|"
             r"bridesmaids?|maid of honou?r|venue|planner|rsvps?|registry|honeymoon|big day|mother[- ]in[- ]law|in[- ]laws)\b"
             r"|\bwe (used|sent|got|had|chose|invited|booked|picked|saved|spent)\b|\bwhen (i|we) (got|was|were) (married|engaged)\b"
             r"|\bi (used|tried|switched to|sent|invited|booked) \b|\b(at|for|before|after) (my|our) wedding\b|\bi wish (i|we)(’d|'d| had)\b")
FAKE_PROOF = r"\b(?!(?:19|20)\d\d\b)\d[\d,.]*\s?(k|m|million|thousand)?\+? (couples|brides|users|customers|weddings|reviews)\b|\b(5|five)[- ]star\b|\brated #?1\b|\b\d{1,3}% of (couples|brides|guests)\b"
WORDS_PER_SECOND = (1.6, 2.6)       # she pauses inside a clip, so a script at 2.6 is already heard at about 3; faster ones get words dropped and the clip is paid for twice
CLIP_SECONDS, TOTAL_SECONDS = (4, 8), (6, 24)
SLIDES, SLIDE_WORDS = (4, 7), 14
CAPTION, TAGS = 300, (2, 6)
PIN_TITLE, PIN_TEXT = 100, 500


def count(text) -> int:
    return len(re.findall(r"[A-Za-z0-9’']+", text or ""))


def spoken(draft) -> str:
    return " ".join(c.get("say", "") for c in draft.get("clips") or [])


def disclaimer(text: str) -> str | None:
    """The first disclaimer in a text, if there is one."""
    m = re.search(DISCLAIMER, text.lower())
    return m and m.group(0)


def shown(draft) -> str:
    """Every word a viewer could read or hear."""
    pin = draft.get("pin") or {}
    parts = [draft.get("hook", ""), spoken(draft), draft.get("caption", ""), draft.get("comment_prompt", ""), " ".join(draft.get("hashtags") or []),
             " ".join(s.get("text", "") for s in draft.get("slides") or []), pin.get("title", ""), pin.get("description", ""), pin.get("overlay", "")]
    return " \n ".join(p for p in parts if p)


def pictured(draft) -> str:
    """What the generated pictures are asked to show."""
    pin = draft.get("pin") or {}
    return " \n ".join([" ".join(f"{c.get('doing', '')} {c.get('setting', '')}" for c in draft.get("clips") or []),
                        " ".join(s.get("image", "") for s in draft.get("slides") or []), pin.get("image", "")])


def fit(draft: dict) -> dict:
    """Sets each clip's length from its words. The writer miscounts by one or two words often enough to sink a draft in six, and the length
    is ours to choose: the nearest whole second that puts the pace inside the limits. A clip no length can save is left for the rules to catch."""
    for c in draft.get("clips") or []:
        n, s = count(c.get("say")), c.get("seconds") or 0
        if CLIP_SECONDS[0] <= s <= CLIP_SECONDS[1] and WORDS_PER_SECOND[0] <= n / s <= WORDS_PER_SECOND[1]:
            continue
        ok = [x for x in range(CLIP_SECONDS[0], CLIP_SECONDS[1] + 1) if WORDS_PER_SECOND[0] <= n / x <= WORDS_PER_SECOND[1]]
        if ok:
            c["seconds"] = min(ok, key=lambda x: (abs(x - n / 2.3), x))
    return draft


def unquoted(text: str) -> str:
    """The text with quoted wording taken out: a line offered for a couple to copy ("visit our wedding website") is not the presenter's own story."""
    return re.sub(r'"[^"\n]{0,300}"|“[^”\n]{0,300}”', " ", text)


def check(draft: dict, slot: dict, brand_word: str, boards=()) -> list:
    """Problems as dicts with rule and detail. An empty list is a pass."""
    bad = []
    add = lambda rule, detail: bad.append(dict(rule=rule, detail=detail))
    text, low = shown(draft), shown(draft).lower()
    for rule, pattern in (("ai_disclosure", DISCLAIMER), ("hype", HYPE), ("own_story", OWN_STORY), ("fake_proof", FAKE_PROOF)):
        m = re.search(pattern, unquoted(low) if rule == "own_story" else low)
        if m:
            add(rule, f'"{m.group(0)}"')
    if not (draft.get("hook") or "").strip():
        add("hook", "no hook")
    named = bool(brand_word) and brand_word.lower() in low
    if named and not slot.get("brand"):
        add("brand_not_due", f"{brand_word} is named in a post that is not a brand post")
    if slot.get("brand") and not named:
        add("brand_missing", f"this is a brand post but {brand_word} is not named")
    if re.search(r"\b(text|caption|words?|letters?|writing|logo|screenshot|screen showing|qr code)\b.{0,40}\b(read(s|ing)?|say(s|ing)?|that says|showing)\b", pictured(draft).lower()):
        add("generated_text", "a picture is asked to contain readable text or a screen; real artwork is laid over in the edit")
    fmt = slot["format"]
    if fmt == "talking_clip":
        clips = draft.get("clips") or []
        if not clips:
            add("format", "a talking clip needs clips")
        total = 0
        for i, c in enumerate(clips, 1):
            s = c.get("seconds") or 0
            total += s
            if not CLIP_SECONDS[0] <= s <= CLIP_SECONDS[1]:
                add("clip_length", f"clip {i} is {s} seconds; the limit is {CLIP_SECONDS[0]} to {CLIP_SECONDS[1]}")
            elif not WORDS_PER_SECOND[0] <= count(c.get("say")) / s <= WORDS_PER_SECOND[1]:
                add("pace", f"clip {i} has {count(c.get('say'))} words in {s} seconds")
            if re.search(r"\b(phone|camera|selfie stick)\b", (c.get("doing") or "").lower()):
                add("phone_in_shot", f"clip {i} mentions the phone or camera, which makes it appear in the shot")
        if clips and not TOTAL_SECONDS[0] <= total <= TOTAL_SECONDS[1]:
            add("total_length", f"{total} seconds in all; the limit is {TOTAL_SECONDS[0]} to {TOTAL_SECONDS[1]}")
        first = re.findall(r"[a-z’']+", spoken(draft).lower()[:40])
        if first and first[0] in OPENERS:
            add("opener", f'the first spoken word is "{first[0]}"')
    elif fmt == "photo_set":
        slides = draft.get("slides") or []
        if not SLIDES[0] <= len(slides) <= SLIDES[1]:
            add("format", f"{len(slides)} slides; a photo set has {SLIDES[0]} to {SLIDES[1]}")
        for i, s in enumerate(slides, 1):
            if count(s.get("text")) > SLIDE_WORDS:
                add("slide_text", f"slide {i} has {count(s.get('text'))} words; the limit is {SLIDE_WORDS}")
            if not (s.get("image") or "").strip():
                add("format", f"slide {i} has no picture")
    elif fmt == "pin":
        pin = draft.get("pin") or {}
        if not pin.get("title") or len(pin["title"]) > PIN_TITLE:
            add("pin_title", f"the title must be 1 to {PIN_TITLE} characters")
        if not pin.get("description") or len(pin["description"]) > PIN_TEXT:
            add("pin_text", f"the description must be 1 to {PIN_TEXT} characters")
        if not (pin.get("link_path") or "").startswith("/"):
            add("pin_link", "the link must be a path on the site, starting with /")
        if boards and pin.get("board") not in boards:
            add("pin_board", f'"{pin.get("board")}" is not one of this account\'s boards')
        if not pin.get("image"):
            add("format", "the pin has no picture")
    if fmt != "pin":
        if len(draft.get("caption") or "") > CAPTION:
            add("caption", f"the caption is over {CAPTION} characters")
        tags = draft.get("hashtags") or []
        if not TAGS[0] <= len(tags) <= TAGS[1]:
            add("hashtags", f"{len(tags)} hashtags; use {TAGS[0]} to {TAGS[1]}")
    return bad
