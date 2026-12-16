"""Where speech captions break: caption pages that end where a person would pause.

`paginate` looks at a whole run of words at once and picks the set of breaks with the lowest total cost,
instead of filling each caption until it hits the limit. What it weighs:

- grammar: a caption shouldn't end on "the", "of", "to", "my", "and", "I"…, or split a name, a number from
  its unit, or a set phrase ("kind of", "sprint zone"); it likes to start on "and", "because", "we", "with"…
- the speaker: sentence ends, commas and pauses. Whisper's word times are off by up to 0.3–0.6 s and it
  usually hides a pause inside a stretched word rather than leaving a gap, so pauses are evidence that
  grows with their length, never a rule on their own until they're long;
- the viewer: no lone leftover words and no captions that flash past.

The word and character limits are hard. No model and no network: word lists and arithmetic, so the same
words always page the same way."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Word:
    """One caption word. `shown` is what's on screen, `raw` still has its punctuation; seconds are source time."""

    shown: str
    raw: str
    start: float
    end: float


def _set(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Words that need the next one, so a caption shouldn't end on them.
DETERMINERS = _set("the a an my your our his their its every another")
POINTERS = _set("this that these those")  # "this week", but also "look at this"
PREPOSITIONS = _set("of to for with from at into onto by as than between during without behind under against toward towards until via per")
LOOSE_PREPOSITIONS = _set("in on about through over around like after before past near since")  # can also end a phrase: "roll in", "think about"
PARTICLES = _set("up down out off away back")
CONJUNCTIONS = _set("and but or so because cause 'cause if when while where although unless whether once")
CONTRACTED = r"(i|we|he|she|they|you|it|that|there|who|what|here)'(m|re|s|ve|ll|d)"
SUBJECTS = _set("i we he she they")
OBJECTS = _set("me him them us myself yourself himself herself ourselves themselves it")
QUESTION = _set("what who which why how")
AUXILIARIES = _set("am is are was were be been have has had do does did will would can could should might must gonna wanna gotta ")  # fmt: skip
NEGATIONS = _set("not don't didn't doesn't can't cannot won't wouldn't isn't wasn't aren't weren't couldn't shouldn't haven't hasn't ain't")
AUXILIARIES |= NEGATIONS
DEGREE = _set("very really pretty just too super almost kinda quite even only barely still always never more most less")
ADJECTIVES = _set("good great bad big little small long short same next last first second other new old easy hard whole full proper real "
                  "nice cool beautiful sunny early late exact entire few many single different best better worst slowest fastest")  # fmt: skip
TRAILERS = _set("again too though tho either ago yet")  # belong to what came before
NUMBERS = _set("one two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty sixty seventy eighty ninety "
               "hundred thousand half")  # fmt: skip
UNITS = _set("second seconds minute minutes hour hours day days week weeks month months year years am pm mile miles mph km k kilometers "
             "kph meters feet foot percent watt watts w w/kg bpm degrees grams pounds kilos kg times reps sets laps bucks dollars")  # fmt: skip
COUNTED = _set("rep ep episode zone lap number week day set interval round part mile stage cat route")  # "rep one", "zone 2"
OF_HEADS = _set("out all one some most front top end couple bunch lot middle rest bit because")
PHRASES = frozenset(tuple(p.split()) for p in (
    "kind of", "sort of", "little bit", "oh my", "my gosh", "my god", "right here", "right now", "right there", "each other", "at least", "at all",
    "of course", "you know", "i mean", "i think", "i guess", "as well", "way too", "no one", "thank you", "going to", "want to", "have to",
    "got to", "need to", "trying to", "used to", "able to", "come on", "let's go", "no way", "last night", "this morning",
    "right as", "right before", "right after", "one more", "yet another", "everyone else", "someone else", "nobody else", "something else",
    "anything else", "put on",
    "sprint zone", "group ride", "tri bars", "ftp test", "road bike", "power meter", "heart rate", "urgent care", "stop sign", "red light",
))  # fmt: skip

TITLES = (("road", "to", "5"), ("road", "to", "five"))  # the user's series names: never split

# Costs, in the same made-up unit throughout. A caption costs PAGE, so a break has to earn its place.
PAGE = 3.0
NEVER = 12.0  # breaking here reads as a mistake
TITLE = 20.0  # worse still: the middle of a series name
LONE_WORD = 7.0
SENTENCE = 16.0  # running past a full stop
COMMA = 6.0
FRESH = 10.0  # running into a word Whisper capitalised mid-run ("...anywhere And he's like")
PAUSE_FLOOR = 0.15  # s: less than this is inside Whisper's timing error
PAUSE_SURE = 0.6  # s: this much is a pause
LONG_PAUSE = 2.0  # s: never hold one caption across this
READABLE = 0.9  # s: captions up for less than this start to feel rushed
FLASH = 0.5  # s: and less than this, like a flash
BLINK = 0.25  # s: nobody reads this
KEEP_CHARS = 14  # longest run of words kept on one line of a wrapped caption


def _norm(raw: str) -> str:
    return re.sub(r"^[^\w']+|[^\w'*]+$", "", raw.lower().replace("’", "'"))


def _number(w: str) -> bool:
    return w in NUMBERS or bool(re.match(r"[$#]?\d", w))


def _name(word: Word) -> bool:
    w = word.shown
    return w[:1].isupper() and w[1:2].islower() and not _function(_norm(w))


def _function(w: str) -> bool:
    return (w in DETERMINERS or w in POINTERS or w in PREPOSITIONS or w in LOOSE_PREPOSITIONS or w in PARTICLES or w in CONJUNCTIONS
            or w in SUBJECTS or w in OBJECTS or w in QUESTION or w in AUXILIARIES or w in DEGREE or w in ("you", "let's")
            or bool(re.fullmatch(CONTRACTED, w)))  # fmt: skip


def _clause_start(words: list[str], i: int) -> bool:
    """Does a new clause start at words[i]: "we started", "it does", "this guy can", "let's go"?"""
    w = words[i]
    after = words[i + 1 : i + 3] + ["", ""]
    if w in SUBJECTS or w == "let's" or re.fullmatch(CONTRACTED, w):
        return True
    if w in ("it", "you", "this", "that", "there"):
        return after[0] in AUXILIARIES or w in POINTERS and not _function(after[0]) and after[1] in AUXILIARIES
    if w in DETERMINERS:
        return after[1] in AUXILIARIES
    if w == "no" and after[0] == "one":
        return True
    return w in AUXILIARIES and (after[0] in SUBJECTS or after[0] in ("you", "it"))  # "do I attack?"


def _ends_badly(words: list[str], i: int) -> float:
    """How much words[i] is left hanging as the last word of a caption (0 = fine)."""
    w, prev, after = words[i], words[i - 1] if i else "", words[i + 1]
    if w == "of" and prev in ("kind", "sort"):
        return 5.0
    if w in DETERMINERS or w in ("to", "of", "and", "per"):
        return NEVER
    if w in SUBJECTS or w == "let's" or re.fullmatch(CONTRACTED, w):
        return 9.0
    if w in PREPOSITIONS or w in LOOSE_PREPOSITIONS and (after in DETERMINERS or after in POINTERS and not _clause_start(words, i + 1)):
        return 9.0
    if w in CONJUNCTIONS or w in NEGATIONS:
        return 9.0
    if w in QUESTION:
        return 7.0
    if w in AUXILIARIES:
        return 6.5
    if w in ("you", "it"):  # "if you / get dropped" hangs, "let it / rip" doesn't as much
        if _clause_start(words, i + 1):  # "I gotta tell you / it was"
            return 0.0
        return 9.0 if not prev or prev in CONJUNCTIONS or prev in QUESTION or after in AUXILIARIES else 2.0
    if w in POINTERS:
        if after in AUXILIARIES or not _function(after):  # "this / is our zone", "this / guy"
            return 8.0
        return 1.0  # "did this / to my power"
    if w in LOOSE_PREPOSITIONS:  # "trying to catch on / this guy can"
        return 2.0 if after in CONJUNCTIONS or after in AUXILIARIES or _clause_start(words, i + 1) else 6.0
    if w in DEGREE or w in ADJECTIVES:
        return 7.0 if w in ("too", "very", "super") else 6.0
    return 4.0 if w == "then" else 0.0


def _split_cost(items: list[Word], words: list[str], i: int) -> float:
    """Grammar cost of a break between word i and word i + 1; negative = a natural place to breathe."""
    a, b = words[i], words[i + 1]
    after = words[i + 2] if i + 2 < len(words) else ""
    if any(tuple(words[k : k + len(t)]) == t for t in TITLES for k in range(max(0, i + 2 - len(t)), i + 1)):
        return TITLE
    if (a, b) in PHRASES or items[i + 1].raw[:1] in ("'", "’", ",", ".", "-"):  # Whisper splits "y 'all" and "10 ,000"
        return NEVER
    if _number(a):
        if b in UNITS or b in ("by", "x", "and") and _number(after):
            return NEVER
        if _number(b):  # "twenty five", "3 12", but "rep one / 324"
            return 8.0 if (a in NUMBERS) == (b in NUMBERS) else 0.0
        if b in COUNTED and _number(after):  # "the goal is five / episode 1 of…"
            return -2.0
        if b == "and" and after == "a":  # "three and a half"
            return 8.0
        if b == "of":  # "the four of us"
            return 8.0
        if not _function(b):
            return 5.0
    if (a in COUNTED or a in ("by", "x")) and _number(b):  # "zone 2"
        return NEVER
    if a in UNITS and b in ("a", "an", "per"):  # "12 miles an hour"
        return 8.0
    if a in ADJECTIVES and b in UNITS:  # "first week"
        return 9.0
    if _name(items[i]) and _name(items[i + 1]):
        return 8.0
    if b in TRAILERS and (not after or _function(after)):
        return 8.0
    if b in PARTICLES and a in OBJECTS:  # "keep it up"
        return 7.0
    if b == "you" and i + 2 < len(words) and _clause_start(words, i + 2):
        return 6.0
    hang = _ends_badly(words, i)
    if hang:
        return hang
    if b == "of":
        return 5.0 if a in OF_HEADS else 3.0
    if _clause_start(words, i + 1):
        return 2.0 if a in ("no", "yeah", "oh") else -3.0
    if b in OBJECTS:
        return 7.0
    if b in PARTICLES:
        return 5.0
    if b in NEGATIONS:
        return 5.0
    if b in CONJUNCTIONS:  # "hot or cold" is one thought, "…and we managed" is the next one
        return -3.0 if b not in ("and", "or") or _function(after) else 0.5
    if b in QUESTION:
        return -1.0
    if b == "then":
        return -2.0
    if b in LOOSE_PREPOSITIONS and (after in AUXILIARIES or after in CONJUNCTIONS):  # "what we're talking about / is"
        return 6.0
    if b in PREPOSITIONS or b in LOOSE_PREPOSITIONS or b in POINTERS:
        return 0.0
    if b in AUXILIARIES:  # a subject from its verb
        return 4.5
    if b in DETERMINERS:
        return 3.0
    if _number(b):
        return 1.0
    if after in AUXILIARIES and _function(a):  # "…of us / diego is out of frame"
        return -2.0
    return 3.0 if i and words[i - 1] in DETERMINERS else 2.5  # "the absolute / power difference"


def _stretch(w: Word) -> float:
    """Seconds a word lasts beyond what saying it takes: usually a pause Whisper folded into it."""
    return min(0.8, max(0.0, w.end - w.start - (0.16 + 0.06 * len(w.shown))))


def _pause(a: Word, b: Word) -> float:
    """Likely seconds of quiet between two words. A pause lands in the word after it more often than before."""
    return max(0.0, b.start - a.end) + max(0.7 * _stretch(b), 0.5 * _stretch(a))


def keep_together(items: list[Word]) -> list[bool]:
    """For one caption: should each word stay on the same line as the next, if the caption wraps in two?
    The worst splits are kept first, in runs of at most KEEP_CHARS, so they never push a caption of normal length onto a third line."""
    words = [_norm(w.raw) for w in items]
    costs = [_split_cost(items, words, i) for i in range(len(items) - 1)]
    out = [False] * len(items)
    for i in sorted((i for i, c in enumerate(costs) if c >= 8.0), key=lambda i: (-costs[i], i)):
        first, last = i, i + 1
        while first and out[first - 1]:
            first -= 1
        while out[last]:
            last += 1
        out[i] = len(" ".join(w.shown for w in items[first : last + 1])) <= KEEP_CHARS
    return out


def paginate(items: list[Word], max_words: int, max_chars: int, *, speed: float = 1.0) -> list[tuple[int, int]]:
    """Splits the words into captions: [(first, past-the-last)], covering every word in order.
    Every caption keeps to both limits (a single word longer than max_chars gets its own)."""
    n = len(items)
    words = [_norm(w.raw) for w in items]
    cut, join = [0.0] * n, [0.0] * n  # cost of breaking / not breaking after word i
    sure, must = [True] * n, [False] * n
    for i in range(n - 1):
        a, b = items[i], items[i + 1]
        gap = b.start - a.end
        heard = min(1.0, max(0.0, (_pause(a, b) - PAUSE_FLOOR) / (PAUSE_SURE - PAUSE_FLOOR)))
        stop = a.raw.rstrip("\"'”’)").endswith((".", "?", "!", "…"))
        comma = a.raw.endswith((",", ";", ":"))
        grammar = 0.0 if stop else _split_cost(items, words, i)
        # a pause makes a fair break better; only an unmistakable one half-excuses a bad break
        cut[i] = grammar - (4.0 * heard if grammar < 5.0 or gap > PAUSE_SURE else 1.0 * heard)
        fresh = b.shown[:1].isupper() and _function(words[i + 1]) and not re.match(r"i\b", words[i + 1])
        join[i] = (SENTENCE if stop else COMMA if comma else FRESH if fresh else 0.0) + 3.0 * heard
        if comma or fresh:
            cut[i] = min(cut[i], 0.0)
        if gap > PAUSE_SURE:
            join[i] += 4.0 + 4.0 * gap
        sure[i] = stop or comma or gap > PAUSE_SURE
        must[i] = gap > LONG_PAUSE

    best = [0.0] + [float("inf")] * n
    back = [0] * (n + 1)
    for end in range(1, n + 1):
        chars, inside = -1, 0.0
        for first in range(end - 1, -1, -1):
            chars += len(items[first].shown) + 1
            count = end - first
            if count > 1:
                if count > max_words or chars > max_chars or must[first]:
                    break
                inside += join[first]
            until = items[end].start if end < n else items[end - 1].end + 0.25
            up = (until - items[first].start) / speed
            cost = PAGE + inside + (cut[end - 1] if end < n else 0.0)
            cost += 10.0 * max(0.0, READABLE - up) + 25.0 * max(0.0, FLASH - up) + 100.0 * max(0.0, BLINK - up)
            if count == 1:
                alone = (first == 0 or sure[first - 1]) and sure[end - 1]
                cost += 1.0 if alone else LONE_WORD
            elif count == 2 and chars < 9:
                cost += 1.0
            if best[first] + cost < best[end] - 1e-9:
                best[end], back[end] = best[first] + cost, first
    out, end = [], n
    while end:
        out.append((back[end], end))
        end = back[end]
    return out[::-1]
