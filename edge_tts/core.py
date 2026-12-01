"""Long narration splitting, adapted from Rajudesktop edge_voice_studio/core.py."""
from __future__ import annotations

import re

MAX_CHUNK = 2600
PRODUCTION_CHUNK = 1500
PRODUCTION_STREAMS = 15
SENTENCE_END = re.compile(r"(?<=[.!?。！？।؟])\s+|(?<=[。！？])")


def split_script(text: str, limit: int = MAX_CHUNK) -> list[str]:
    if limit < 40:
        raise ValueError("Chunk limit must be at least 40")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("Enter narration text first")
    chunks: list[str] = []
    buf = ""

    def push(segment: str) -> None:
        nonlocal buf
        segment = segment.strip()
        if not segment:
            return
        if buf and len(buf) + 1 + len(segment) > limit:
            chunks.append(buf)
            buf = ""
        if len(segment) <= limit:
            buf = (buf + " " + segment).strip()
            return
        words = re.findall(r"\S+", segment)
        for word in words:
            if len(word) > limit:
                if buf:
                    chunks.append(buf)
                    buf = ""
                for start in range(0, len(word), limit):
                    part = word[start:start + limit]
                    if len(part) == limit:
                        chunks.append(part)
                    else:
                        buf = part
            else:
                if buf and len(buf) + 1 + len(word) > limit:
                    chunks.append(buf)
                    buf = ""
                buf = (buf + " " + word).strip()

    for paragraph in re.split(r"\n\s*\n|\n", text):
        for sentence in SENTENCE_END.split(paragraph.strip()):
            push(sentence)
    if buf:
        chunks.append(buf)
    return chunks



MAX_SCRIPT = 60_000

def validate_script(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Enter narration text first")
    if len(text) > MAX_SCRIPT:
        raise ValueError(f"Script exceeds {MAX_SCRIPT:,} characters")
    return text.strip()
