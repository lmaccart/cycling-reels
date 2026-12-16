from __future__ import annotations

import random
import unittest

from reels.phrasing import Word, keep_together, paginate
from reels.render import Seg, caption_pages_for


def run(text: str, *, pace: float = 0.06, pauses: dict[int, float] | None = None, stretched: dict[int, float] | None = None) -> list[Word]:
    """Words spoken back to back; pauses/stretched add seconds before, or inside, word i."""
    out, t = [], 0.0
    for i, raw in enumerate(text.split()):
        t += (pauses or {}).get(i, 0.0)
        end = t + 0.12 + pace * len(raw) + (stretched or {}).get(i, 0.0)
        out.append(Word(raw.rstrip(",.;:"), raw, t, end))
        t = end
    return out


def captions(items: list[Word], max_words: int = 6, max_chars: int = 32) -> list[str]:
    return [" ".join(w.shown for w in items[i:j]) for i, j in paginate(items, max_words, max_chars)]


class BreakTests(unittest.TestCase):
    def test_small_words_go_with_what_follows(self):
        self.assertEqual(captions(run("getting out of the tri bars"), 4, 22), ["getting out", "of the tri bars"])
        self.assertEqual(captions(run("to have the numbers be almost the exact same as before the crash"), 7, 34),
                         ["to have the numbers be almost", "the exact same as before the crash"])
        self.assertEqual(captions(run("I lost my keys and my friend found them in the car"), 6, 24)[-1].split()[0], "in")

    def test_no_caption_ends_on_a_stranded_word_when_the_limits_leave_a_choice(self):
        text = "we went to the top of the hill and I saw a dog in the road because it was early so we took the long way to school"
        for cap in captions(run(text))[:-1]:
            self.assertNotIn(cap.split()[-1], "the of to a my and I in it was so we because".split(), cap)

    def test_names_numbers_and_set_phrases_stay_whole(self):
        caps = captions(run("up the road comes Owen Button holding 400 watts for twelve minutes in a sprint zone"), 4, 24)
        for kept in ("Owen Button", "400 watts", "twelve minutes", "sprint zone"):
            self.assertTrue(any(kept in c for c in caps), f"{kept}: {caps}")

    def test_the_series_name_stays_whole(self):
        for text in ("the goal is five episode 1 of Road to 5 watts per kilo is me failing a workout",
                     "this is episode two of road to five watts per kilo this is how we're doing this week"):
            caps = captions(run(text))
            self.assertTrue(any("road to 5" in c.lower() or "road to five" in c for c in caps), caps)

    def test_no_lone_leftover(self):
        self.assertGreater(len(captions(run("it's time to wake up my roommate"), 6, 32)[-1].split()), 1)

    def test_a_lone_word_stands_when_the_speaker_paused_around_it(self):
        self.assertEqual(captions(run("we rode so far. Anyway. it was a good day")), ["we rode so far", "Anyway", "it was a good day"])

    def test_sentences_commas_and_long_pauses_break(self):
        self.assertEqual(captions(run("that was hard. we did it")), ["that was hard", "we did it"])
        self.assertEqual(captions(run("to be honest, it hurt a lot")), ["to be honest", "it hurt a lot"])
        self.assertEqual(captions(run("three laps done two laps left", pauses={3: 0.9})), ["three laps done", "two laps left"])
        self.assertEqual(len(captions(run("the wind", pauses={1: 2.5}))), 2)

    def test_a_pause_hidden_in_a_stretched_word_counts_but_a_small_gap_does_not(self):
        text = "big crowd today bikes everywhere"
        self.assertEqual(captions(run(text)), [text])
        self.assertEqual(captions(run(text, stretched={3: 0.8})), ["big crowd today", "bikes everywhere"])
        # 0.12 s is inside Whisper's timing error: it can't split an article from its noun
        self.assertEqual(captions(run("we hit the bridge", pauses={3: 0.12})), ["we hit the bridge"])

    def test_tokens_whisper_split_stay_together(self):
        caps = captions(run("so I sold a $10 ,000 bike to y 'all"), 4, 20)
        self.assertTrue(any("$10 ,000" in c for c in caps) and any("y 'all" in c for c in caps), caps)


class LimitTests(unittest.TestCase):
    def test_limits_are_hard_and_every_word_is_kept_in_order(self):
        rng = random.Random(7)
        vocab = "the of to a my and I we it's Owen Button 12 miles watts sprint zone, hill. because really good unbelievably so up".split()
        for _ in range(200):
            items = run(" ".join(rng.choices(vocab, k=rng.randint(1, 40))), pauses={i: rng.choice((0, 0, 0.1, 0.4, 1.0, 3.0)) for i in range(40)})
            max_words, max_chars = rng.randint(1, 8), rng.randint(5, 36)
            got = paginate(items, max_words, max_chars)
            self.assertEqual([k for i, j in got for k in range(i, j)], list(range(len(items))))
            for i, j in got:
                self.assertLessEqual(j - i, max_words)
                if j - i > 1:
                    self.assertLessEqual(len(" ".join(w.shown for w in items[i:j])), max_chars)
            self.assertEqual(got, paginate(items, max_words, max_chars))

    def test_nothing_to_page(self):
        self.assertEqual(paginate([], 6, 32), [])


class LineTests(unittest.TestCase):
    def test_wrapped_captions_keep_small_words_with_the_next(self):
        items = run("the exact same as before the crash")
        kept = {items[i].shown + " " + items[i + 1].shown for i, k in enumerate(keep_together(items)) if k}
        self.assertIn("the crash", kept)
        self.assertNotIn("exact same", kept)

    def test_kept_runs_stay_short(self):
        items = run("of the of the of the of the of the bars")
        length = 0
        for w, keep in zip(items, keep_together(items)):
            length += len(w.shown) + 1
            self.assertLessEqual(length - 1, 14)
            length = length if keep else 0


class PageTests(unittest.TestCase):
    def pages(self, words: list[dict], out: float, **spec) -> list[dict]:
        sg = Seg(index=0, kind="video", asset={"id": "a"}, frames=round(out * 30), spec={"in": 0.0, "out": out, "speed": 1.0, **spec})
        return caption_pages_for(sg, words, 30, {"maxWordsPerPage": 4, "maxCharsPerPage": 22})

    def test_pages_stay_on_the_voice_and_point_at_the_transcript(self):
        words = [{"w": w.raw, "s": w.start, "e": w.end} for w in run("getting out of the tri bars and into the saddle")]
        pages = self.pages(words, words[-1]["e"] + 1)
        self.assertEqual([w["index"] for p in pages for w in p["words"]], list(range(len(words))))
        for p in pages:
            first = p["words"][0]
            self.assertEqual(p["startFrame"], round(words[first["index"]]["s"] * 30))
            self.assertEqual((first["w"], first["s"]), (words[first["index"]]["w"], words[first["index"]]["s"]))
        for p, q in zip(pages, pages[1:]):
            self.assertLessEqual(p["endFrame"], q["startFrame"])

    def test_a_quick_word_stays_up_long_enough_to_read(self):
        page, = self.pages([{"w": "sick", "s": 0.5, "e": 0.6}], 3.0)
        self.assertEqual(page["endFrame"] - page["startFrame"], 21)  # 0.7 s
        page, = self.pages([{"w": "sick", "s": 0.5, "e": 0.6}], 0.8)  # but never past the clip
        self.assertEqual(page["endFrame"], 24)


if __name__ == "__main__":
    unittest.main()
