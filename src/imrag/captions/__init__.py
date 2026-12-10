"""Photo captions: a local vision model describes each picture once, so search can find it.

Choices and measurements: DECISIONS.md. The queue is in `queue.py`, image preparation in `images.py`.
"""

from imrag.captions.queue import CaptionQueue, CaptionSettings, clean_caption

__all__ = ["CaptionQueue", "CaptionSettings", "clean_caption"]
