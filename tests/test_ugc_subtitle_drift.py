"""Regression tests for UGC English caption word-boundary wrap and speech-island alignment."""
from __future__ import annotations

import re
import unittest

from backend.domains.packages.episode_compose import (
    _balanced_two_line_split,
    _wrap_overlay_text,
    build_drawtext_filter,
    EpisodeOverlaySpec,
)
from backend.domains.packages.segment_audio import (
    _subtitle_char_weight,
    align_subtitle_slots,
)


LESION_SCRIPT = (
    "Cat hair all over your sofa? Watch this. "
    "I just roll it back and forth, no sticky refills needed. "
    "The hair collects inside — tap the link to try it!"
)

# Real speech islands detected on the drifting v03 c01 15s H3 native take.
REAL_ISLANDS = [
    (0.0, 1.955),
    (2.346, 2.869),
    (3.366, 4.842),
    (5.156, 6.768),
    (7.155, 8.486),
    (9.017, 9.834),
    (10.758, 13.436),
    (13.827, 15.08),
]


def split_caption_like_js(text: str, max_words: int = 7) -> list[str]:
    """Mirror of ugc_commerce splitSubtitleSegments English budget for cross-layer alignment checks."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;，,])|(?<=\.)(?=\s|$)", cleaned) if p.strip()]
    chunks: list[str] = []
    for part in parts:
        words = part.split()
        if len(words) <= max_words:
            chunks.append(part)
            continue
        cur = ""
        cur_n = 0
        for w in words:
            if cur and cur_n + 1 > max_words:
                chunks.append(cur)
                cur = w
                cur_n = 1
            else:
                cur = f"{cur} {w}" if cur else w
                cur_n += 1
        if cur:
            chunks.append(cur)
    # Merge adjacent short cues within word budget (same idea as JS merge pass)
    merged: list[str] = []
    for part in chunks:
        if merged and len(merged[-1].split()) + len(part.split()) <= max_words and len(part.split()) <= 4:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


class UgSubtitleWrapTests(unittest.TestCase):
    def assert_words_preserved(self, text: str, wrapped: str) -> None:
        self.assertEqual(wrapped.split(), text.split())
        self.assertEqual(" ".join(line.strip() for line in wrapped.splitlines()).split(), text.split())

    def test_ugc_caption_two_line_never_splits_english_words(self) -> None:
        samples = [
            "Watch this. I just roll it back and forth,",
            "no sticky refills needed. The hair collects inside — tap the link to try it!",
            LESION_SCRIPT,
            "Collects hair and rolls cleanly without ro ll splitting words in half here today",
        ]
        for text in samples:
            for width, size in ((720, 54), (720, 64), (1080, 64), (480, 48)):
                with self.subTest(text=text[:30], width=width, size=size):
                    wrapped, out_size = _wrap_overlay_text(text, size, width, "ugc_caption", 2)
                    self.assertLessEqual(len(wrapped.splitlines()), 2)
                    self.assert_words_preserved(text, wrapped)
                    self.assertGreaterEqual(out_size, 16)

    def test_regression_specific_ro_ll_and_coll_ects_breaks_are_gone(self) -> None:
        w1, _ = _wrap_overlay_text("Watch this. I just roll it back and forth,", 54, 720, "ugc_caption", 2)
        self.assertNotIn("ro\nll", w1)
        self.assert_words_preserved("Watch this. I just roll it back and forth,", w1)

        text = "no sticky refills needed. The hair collects inside — tap the link to try it!"
        w2, _ = _wrap_overlay_text(text, 54, 720, "ugc_caption", 2)
        self.assertNotIn("coll\nects", w2)
        self.assert_words_preserved(text, w2)

    def test_balanced_split_only_cuts_at_spaces_for_english(self) -> None:
        para = "Watch this. I just roll it back and forth"
        pair = _balanced_two_line_split(para, 20.0)
        self.assertIsNotNone(pair)
        assert pair is not None
        self.assertEqual(f"{pair[0]} {pair[1]}", para)

        # When two words cannot fit the budget, general wrap may use more lines but still never splits words.
        long_para = " ".join(["supercalifragilisticword"] * 6)
        wrapped, _ = _wrap_overlay_text(long_para, 40, 720, "ugc_caption", 3)
        self.assert_words_preserved(long_para, wrapped)

    def test_drawtext_filter_preserves_english_words(self) -> None:
        text = "Watch this. I just roll it back and forth,"
        filt = build_drawtext_filter(
            EpisodeOverlaySpec(kind="ugc_caption", text=text, start_sec=0.0, end_sec=3.0, font_size=54),
            font_path=None,
            video_height=1280,
            video_width=720,
        )
        import re as _re
        parts = _re.findall(r"text='([^']*)'", filt)
        # Each rendered line is a separate drawtext segment; unescape drawtext-escaped commas.
        rendered = "\n".join(p.replace("\\,", ",").replace("\\'", "'") for p in parts)
        self.assert_words_preserved(text, rendered)

    def test_chinese_wrap_unchanged(self) -> None:
        zh = "从你把杯子转了半圈开始，我就已经换掉了桌上那枚U盘，"
        pair = _balanced_two_line_split(zh, 16.0)
        self.assertIsNotNone(pair)
        assert pair is not None
        self.assertEqual(f"{pair[0]}{pair[1]}".replace(" ", ""), zh)


class UgSubtitleWeightAndAlignTests(unittest.TestCase):
    def test_english_word_aware_weight_and_cjk_compatibility(self) -> None:
        # Two 4-letter words vs two 10-letter words with equal letter-free counts differ by length correction;
        # more importantly, letter count alone no longer dominates multi-word rhythm.
        short_words = _subtitle_char_weight({"text": "cat dog"})
        long_words = _subtitle_char_weight({"text": "cat dog bird fish"})
        self.assertLess(short_words, long_words)
        self.assertGreater(_subtitle_char_weight({"text": "a a"}), _subtitle_char_weight({"text": "a"}))

        # Pure CJK weight stays legacy character count (punctuation stripped)
        self.assertEqual(_subtitle_char_weight({"text": "你早就知道母印失窃了？"}), 10)
        self.assertEqual(_subtitle_char_weight({"text": "对。"}), 1)

    def test_align_subtitle_slots_on_real_8_islands(self) -> None:
        cues = [
            "Cat hair all over your sofa?",
            "Watch this.",
            "I just roll it back and forth,",
            "no sticky refills needed.",
            "The hair collects inside —",
            "tap the link to try it!",
        ]
        items = [{"text": c} for c in cues]
        slots = align_subtitle_slots(0.0, 15.08, items, REAL_ISLANDS)
        self.assertEqual(len(slots), len(cues))
        for i, (s, e) in enumerate(slots):
            self.assertGreater(e, s)
            if i > 0:
                prev_s, prev_e = slots[i - 1]
                self.assertGreaterEqual(s, prev_s)
                self.assertGreaterEqual(s, prev_e, f"cue {i} overlaps cue {i-1}: {slots}")
        # Cue 1 ('Cat hair all over your sofa?') must not swallow 'Watch this' island (2.346–2.869).
        self.assertLess(slots[0][1], 2.346)
        self.assertGreaterEqual(slots[0][0], 0.0)
        self.assertLessEqual(slots[0][1], 2.3)
        # Cue 2 ('Watch this.') should start on its own island (2.346).
        self.assertLess(slots[1][0], 3.0)


if __name__ == "__main__":
    unittest.main()
