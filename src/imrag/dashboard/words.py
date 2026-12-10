"""Words and emoji: splitting message text into tokens, and finding the distinctive ones.

"Distinctive" uses the weighted log-odds ratio with an informative Dirichlet
prior (Monroe, Colaresi and Quinn, 2008, "Fightin' Words"). For a word w, a
target group (your messages in 2023) and the rest (your other years):

    delta = log-odds of w in the target  -  log-odds of w in the rest
    z     = delta / its standard deviation

Both counts get the word's overall count added as a prior, which shrinks rare
words towards zero, so a word said three times does not beat one said three
hundred times. Common words ("the", "lol") have about the same rate in both
groups, so their z is near 0. A large positive z means "much more typical of
the target than of the rest".
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

URL = re.compile(r"https?://\S+|www\.\S+")
# Letters only (any alphabet), allowing inner apostrophes: "don't" stays one word.
WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")
# One emoji: a flag (two regional letters), or a pictograph with optional variation
# selector and skin tone, joined to more pictographs by zero-width joiners (family, etc.).
_PICTO = r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B55\u231A\u231B\u23E9-\u23FA\u203C\u2049]"
_MODIFIERS = r"[\uFE0F\U0001F3FB-\U0001F3FF]*"
EMOJI = re.compile(rf"[\U0001F1E6-\U0001F1FF]{{2}}|{_PICTO}{_MODIFIERS}(?:\u200D{_PICTO}{_MODIFIERS})*")
_SKIN_TONES = re.compile(r"[\U0001F3FB-\U0001F3FF]")

MIN_WORD_LENGTH = 2
MAX_WORD_LENGTH = 30


def normalize_emoji(emoji: str) -> str:
    """Count every skin tone and presentation variant of an emoji as the same emoji."""
    emoji = _SKIN_TONES.sub("", emoji).replace("\uFE0F", "")
    if len(emoji) == 1 and emoji < "\U0001F000":
        emoji += "\uFE0F"  # older symbols (heart, star) need it to be drawn as emoji
    return emoji


def tokenize(text: str) -> tuple[list[str], list[str]]:
    """(words, emoji) in one message. Words are lowercased; links are skipped."""
    if "http" in text or "www." in text:
        text = URL.sub(" ", text)
    text = text.replace("\u2019", "'")  # curly apostrophe, as iPhones type it
    words = [w for w in WORD.findall(text.lower()) if MIN_WORD_LENGTH <= len(w) <= MAX_WORD_LENGTH]
    emoji = [] if text.isascii() else [normalize_emoji(e) for e in EMOJI.findall(text)]
    return words, emoji


@dataclass(frozen=True)
class Scored:
    token: str
    n: int  # times used in the target group
    z: float  # how distinctive (see the module docstring)


def distinctive(target: Counter[str], background: Counter[str], min_count: int = 3) -> list[Scored]:
    """Tokens of `target` ranked by log-odds z-score against the rest of `background`.

    `background` must include the target's own counts (it is the whole pool). Tokens
    used fewer than `min_count` times in the target are left out.
    """
    n_target = sum(target.values())
    n_all = sum(background.values())
    n_rest = n_all - n_target
    scored = []
    for token, y_target in target.items():
        if y_target < min_count:
            continue
        prior = background[token]  # the token's pooled count serves as its prior
        y_rest = prior - y_target
        delta = (math.log((y_target + prior) / (n_target + n_all - y_target - prior))
                 - math.log((y_rest + prior) / (n_rest + n_all - y_rest - prior)))
        variance = 1 / (y_target + prior) + 1 / (y_rest + prior)
        scored.append(Scored(token, y_target, delta / math.sqrt(variance)))
    scored.sort(key=lambda s: (-s.z, s.token))
    return scored
