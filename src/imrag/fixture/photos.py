"""Synthetic photos whose answer is only in the picture, plus eval questions about them.

Each picture is drawn with Pillow: a sign with a gate code, a receipt with a
total, a wifi screenshot, a flyer, and so on. The message it is attached to
says nothing useful ("look", or no text at all), so without a caption the
question cannot be answered from the window text.

For every picture the fixture also records what a perfect captioner would
say (`photo_truth.json`, keyed by the file's sha256), plus the values the
eval questions ask about. Tests use it to script the fake vision model;
`imrag --synthetic captions check` uses it to score real models.

Pillow is a dev-only dependency: it is imported only when the fixture is
built, never by the app itself. The photos use their own random generator,
so adding them leaves every other fixture row exactly as it was.
"""

from __future__ import annotations

import hashlib
import io
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

PHOTOS_PER_TEMPLATE = 6
CANVAS = (800, 600)


@dataclass(frozen=True)
class PhotoTemplate:
    key: str
    style: str  # sign | receipt | screenshot | flyer | ticket | board | shapes
    lines: tuple[str, ...]  # text drawn on the picture; {slot} placeholders
    description: str  # the perfect caption's description, with {slot} placeholders
    questions: tuple[tuple[str, str, tuple[str, ...]], ...]  # (question, answer, must-include slots)
    slots: dict[str, tuple[str, ...]] = field(default_factory=dict)


_COLOURS = {"red": (210, 40, 40), "blue": (40, 80, 210), "green": (30, 150, 60), "orange": (240, 140, 20),
            "purple": (130, 50, 170), "yellow": (235, 200, 20)}

TEMPLATES: tuple[PhotoTemplate, ...] = (
    PhotoTemplate(
        "gate_code", "sign", ("GATE CODE", "{code}"),
        "A metal sign on a fence showing a gate code",
        (("What was the gate code on the sign {name} sent a photo of?", "{code}", ("code",)),),
        {"code": ("4821", "7350", "1964", "5207", "8813", "3096", "6142")},
    ),
    PhotoTemplate(
        "receipt", "receipt", ("{shop}", "Coffee x2      8.50", "Pastry          4.25", "TOTAL  ${total}"),
        "A paper receipt from {shop}",
        (("What was the total on the receipt {name} sent a picture of?", "${total}", ("total",)),),
        {"shop": ("Blue Door Cafe", "Harbor Bakery", "Maple Street Deli", "Sunrise Diner", "Pine Cone Bistro",
                  "Copper Kettle"),
         "total": ("42.10", "17.85", "63.40", "28.95", "51.20", "36.75")},
    ),
    PhotoTemplate(
        "wifi", "screenshot", ("Wi-Fi", "Network: {network}", "Password: {password}"),
        "A phone screenshot of wifi network details",
        (("What was the wifi password in the screenshot {name} sent?", "{password}", ("password",)),),
        {"network": ("CabinGuest", "LakeHouse5G", "Studio-Net", "TreeTopWifi", "Loft_2G", "BeachRental"),
         "password": ("otter-maple-92", "sunflower77", "blueheron2024", "copper-fox-31", "violet8nine",
                      "pebble-tide-46")},
    ),
    PhotoTemplate(
        "flyer", "flyer", ("{event}", "{date}", "Doors at 7 PM"),
        "A printed flyer for the {event}",
        (("What date was on the {event} flyer {name} sent?", "{date}", ("date",)),),
        {"event": ("Spring Jazz Night", "Harvest Fair", "Robotics Expo", "Poetry Slam", "Lantern Walk",
                   "Vintage Market"),
         "date": ("Saturday April 12", "Friday May 23", "Sunday June 8", "Thursday March 6", "Saturday October 4",
                  "Friday November 14")},
    ),
    PhotoTemplate(
        "parking", "sign", ("LEVEL {level}", "SPOT {spot}"),
        "A sign on a concrete pillar in a parking garage",
        (("Which parking spot was in the photo {name} sent?", "{spot}", ("spot",)),),
        {"level": ("2", "3", "4", "P1", "P2", "5"),
         "spot": ("B14", "C27", "A09", "D33", "E18", "F41")},
    ),
    PhotoTemplate(
        "ticket", "ticket", ("ADMIT ONE", "SECTION {section}", "ROW {row}  SEAT {seat}"),
        "A paper event ticket",
        (("What section were the seats on the ticket {name} sent a photo of?", "Section {section}", ("section",)),),
        {"section": ("112", "204", "318", "127", "245", "409"),
         "row": ("F", "K", "B", "M", "D", "H"), "seat": ("9", "14", "3", "21", "7", "12")},
    ),
    PhotoTemplate(
        "special", "board", ("TODAY'S SPECIAL", "{dish}", "${price}"),
        "A chalkboard menu outside a restaurant",
        (("What was today's special on the board in the photo {name} sent?", "{dish}", ("dish",)),),
        {"dish": ("Mushroom Risotto", "Lamb Tagine", "Shrimp Tacos", "Pumpkin Ravioli", "Miso Ramen",
                  "Chicken Pot Pie"),
         "price": ("18", "22", "16", "19", "15", "17")},
    ),
    PhotoTemplate(
        "locker", "sign", ("LOCKER", "{locker}"),
        "A numbered locker door",
        (("What locker number was in the photo {name} sent?", "{locker}", ("locker",)),),
        {"locker": ("317", "842", "126", "559", "708", "463")},
    ),
    PhotoTemplate(
        "boarding", "screenshot", ("BOARDING PASS", "FLIGHT {flight}", "GATE {gate}"),
        "A phone screenshot of a boarding pass",
        (("What gate was on the boarding pass {name} sent a screenshot of?", "Gate {gate}", ("gate",)),),
        {"flight": ("UA 1482", "DL 207", "AS 655", "WN 3120", "AA 98", "B6 417"),
         "gate": ("C12", "A4", "B22", "D7", "E15", "A31")},
    ),
    PhotoTemplate(
        "shapes", "shapes", (),
        "{count} {colour} circles on a white background",
        (("How many circles were in the picture {name} sent?", "{count}", ("count",)),
         ("What colour were the circles in the picture {name} sent?", "{colour}", ("colour",))),
        {"count": ("3", "5", "7", "4", "6", "8"), "colour": tuple(_COLOURS)},
    ),
)

# File formats, by position: mostly JPEG and PNG like a phone, plus formats that must be converted.
_FORMATS = ("JPEG", "PNG", "JPEG", "GIF", "JPEG", "PNG", "JPEG", "BIG_PNG", "JPEG", "TIFF")
_MIME = {
    "JPEG": ("image/jpeg", "public.jpeg", "jpeg"),
    "PNG": ("image/png", "public.png", "png"),
    "BIG_PNG": ("image/png", "public.png", "png"),
    "GIF": ("image/gif", "com.compuserve.gif", "gif"),
    "TIFF": ("image/tiff", "public.tiff", "tiff"),
}
MESSAGE_TEXTS = (None, None, None, "look", "this one", "here", "📸", "see")
REPLIES = ("nice", "ok thanks!", "got it", "👍", "perfect", "haha ok")


@dataclass
class Photo:
    """One generated picture and what goes with it."""

    template: PhotoTemplate
    values: dict[str, str]
    fmt: str
    data: bytes
    mime: str
    uti: str
    name: str
    truth: dict[str, str]

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def _font(size: int) -> Any:
    from PIL import ImageFont

    return ImageFont.load_default(size=size)


def draw(template: PhotoTemplate, values: dict[str, str], fmt: str, rng: random.Random) -> bytes:
    """Render one picture. Deterministic for the same inputs and Pillow version."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:  # pragma: no cover - Pillow is a dev dependency
        raise RuntimeError("Building the synthetic photos needs Pillow: uv pip install -e '.[dev]'") from None

    backgrounds = {"sign": (70, 110, 90), "receipt": (230, 225, 210), "screenshot": (245, 245, 250),
                   "flyer": (250, 220, 120), "ticket": (180, 210, 240), "board": (35, 40, 38), "shapes": (255, 255, 255)}
    inks = {"sign": (255, 255, 255), "receipt": (30, 30, 30), "screenshot": (20, 20, 30), "flyer": (90, 20, 60),
            "ticket": (10, 30, 80), "board": (240, 240, 230), "shapes": (0, 0, 0)}
    image = Image.new("RGB", CANVAS, backgrounds[template.style])
    pen = ImageDraw.Draw(image)
    if template.style == "shapes":
        colour = _COLOURS[values["colour"]]
        for i in range(int(values["count"])):
            x, y = 90 + (i % 4) * 180, 150 + (i // 4) * 220
            pen.ellipse((x - 60, y - 60, x + 60, y + 60), fill=colour, outline=(0, 0, 0), width=3)
    else:
        lines = [line.format(**values) for line in template.lines]
        sizes = [64 if i == 0 or template.style in ("sign",) else 48 for i in range(len(lines))]
        if template.style == "receipt":
            sizes = [52] + [40] * (len(lines) - 1)
        top = (CANVAS[1] - sum(s + 30 for s in sizes)) // 2
        if template.style in ("sign", "ticket", "board"):
            pen.rectangle((40, 40, CANVAS[0] - 40, CANVAS[1] - 40), outline=inks[template.style], width=6)
        for line, size in zip(lines, sizes, strict=True):
            font = _font(size)
            width = pen.textlength(line, font=font)
            left = 60.0 if template.style in ("receipt", "screenshot") else (CANVAS[0] - width) / 2
            pen.text((left, top), line, fill=inks[template.style], font=font)
            top += size + 30
    # A little noise so no two pictures are byte-identical by accident.
    for _ in range(40):
        pen.point((rng.randrange(CANVAS[0]), rng.randrange(CANVAS[1])), fill=(rng.randrange(256), rng.randrange(256), rng.randrange(256)))

    if fmt == "BIG_PNG":  # a full-size picture that must be shrunk before sending
        image = image.resize((CANVAS[0] * 2, CANVAS[1] * 2))
    buffer = io.BytesIO()
    pil_format = {"BIG_PNG": "PNG"}.get(fmt, fmt)
    if pil_format == "JPEG":
        image.save(buffer, format="JPEG", quality=90)
    elif pil_format == "GIF":
        image.convert("P", palette=Image.Palette.ADAPTIVE).save(buffer, format="GIF")
    else:
        image.save(buffer, format=pil_format)
    return buffer.getvalue()


def make_photos(seed: int) -> list[Photo]:
    """Every synthetic photo, with its values and perfect caption. Deterministic for a seed."""
    rng = random.Random(seed * 7919 + 13)
    photos: list[Photo] = []
    for template in TEMPLATES:
        values_by_slot = {slot: rng.sample(options, len(options)) for slot, options in template.slots.items()}
        for index in range(PHOTOS_PER_TEMPLATE):
            values = {slot: options[index % len(options)] for slot, options in values_by_slot.items()}
            fmt = _FORMATS[len(photos) % len(_FORMATS)]
            mime, uti, extension = _MIME[fmt]
            data = draw(template, values, fmt, rng)
            text = " ".join(line.format(**values) for line in template.lines)
            truth = {"description": template.description.format(**values), "text": text,
                     "values": " | ".join(values[slot] for q in template.questions for slot in q[2])}
            name = f"IMG_{4000 + len(photos)}.{extension}" if template.style != "screenshot" else \
                f"Screenshot {len(photos)}.{extension}"
            photos.append(Photo(template, values, fmt, data, mime, uti, name, truth))
    return photos


def truth_captioner(truth: dict[str, dict[str, str]]) -> Callable[[str, list[bytes], dict[str, Any] | None], str]:
    """An image responder for the fake vision model that "sees" fixture photos perfectly.

    It recognizes a picture by its sha256; anything else (for example a
    picture converted by sips, whose bytes differ) gets a generic caption.
    """
    import json

    def respond(prompt: str, images: list[bytes], schema: dict[str, Any] | None) -> str:
        known = truth.get(hashlib.sha256(images[0]).hexdigest()) or {"description": "A picture", "text": ""}
        return json.dumps({"description": known["description"], "text": known["text"]})

    return respond
