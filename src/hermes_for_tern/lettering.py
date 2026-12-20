"""The start screen's lettering, drawn as outlines because Tern loads no fonts for a program.

`design/lettering.json` holds Space Grotesk's letters (SIL Open Font License, see
`design/lettering-OFL.txt`) as SVG paths on a 1000-unit em, with their widths and kerning."""

from __future__ import annotations

import json
from functools import cache

from .design import ASSETS

# The start screen's fixed words: text, size in pixels, weight, and the ink the stylesheet gives them.
WORDS = {
    "heading": ("What would you like to work on?", 27, 600, "ink"),
    "explore": ("Explore this project", 15, 600, "ink"),
    "explore-sub": ("See how it fits together", 13.5, 400, "muted"),
    "plan": ("Help me plan", 15, 600, "ink"),
    "plan-sub": ("Think a change through first", 13.5, 400, "muted"),
    "review": ("Review my code", 15, 600, "ink"),
    "review-sub": ("Look for bugs, change nothing", 13.5, 400, "muted"),
}
CONTINUE = (14.5, 600, "gold")  # the Continue button: its words name a session
ASCENT, LINE = 0.95, 1.3  # of the em: where the baseline sits, and the height of one line


@cache
def faces() -> dict:
    return json.loads(ASSETS.joinpath("lettering.json").read_text(encoding="utf-8"))


def letter(text: str, size: float, weight: int, ink: str) -> tuple[bytes, int, int] | None:
    """One line of lettering as (svg, width, height), or None when a letter is not in the face:
    half-drawn words are worse than plain ones."""
    face = faces()[str(weight)]
    glyphs, kern = face["glyphs"], face["kern"]
    if not text or any(char not in glyphs for char in text):
        return None
    at, paths = 0, []
    for index, char in enumerate(text):
        at += kern.get(text[index - 1] + char, 0) if index else 0
        advance, path = glyphs[char]
        if path:
            paths.append(f'<path transform="translate({at} 0)" d="{path}"/>')
        at += advance
    width, height = round(at * size / 1000 + 0.5), round(size * LINE)
    em = 1000 / size
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 {-round(ASCENT * 1000)} {round(width * em)} {round(height * em)}">'
        f'<g class="hft-letter-{ink}" fill="#d5b475">{"".join(paths)}</g></svg>'
    )
    return svg.encode(), width, height
