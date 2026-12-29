"""Affinity 3 line reader: does a heard line ask the listener to remember something?

A small AI call reads each spoken line (and each GM narration line) once, right
when it's heard, in the background. It answers with just a tag and a position:

    table 1      (the first table)     room -1   (the last room)     no

- The tag is picked from the tags in the area where the line was said, so a
  question in any language maps onto the GM's tag ids ("テーブル" -> "table").
- Kept tiny on purpose (Affinity 3's "tiny cartridge" rule): memory search
  already covers what a line is about; the reader only adds what search can't,
  which kind of place and which visit.

One read per line is shared by everyone who heard it (same text, same tags),
and each listener saves the label with its notebook entry, so a line is never
read twice. A failed or odd reply just means no label: the desk works as before.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

LineReaderFn = Callable[..., str]
"""``reader(prompt, *, turn_number) -> reply text``."""

MAX_TAGS = 20
"""Most tags offered to the reader."""
CACHE_SIZE = 500
"""Recent lines whose reading is kept for other listeners."""
READ_WAIT_SECONDS = 30.0
READER_MAX_TOKENS = 4000
"""Reply cap for the reader: its real reply is 2-4 tokens; the rest is room for a
model that thinks before answering. Only a runaway reaches it."""
"""How long a character's turn waits for readings still running."""

READER_INSTRUCTIONS = """Does this line from a role-playing game ask someone to recall or tell about the past? It can be a question or a request ("tell me about...") in any language. Plans, greetings, orders for now and statements don't count.
Reply with one short line only:
no (if it doesn't ask that)
or a tag and a number, for example: table 1
The tag is the one from TAGS the line is about, matched by meaning in any language ("mesa" = table), or - if none fits. The number is the position in time the line asks about, as written: 1 for "first", 2 for "second"..., -1 for "last", 0 if none. Names like "table four" are not positions."""


@dataclass(frozen=True)
class LineReading:
    """What the reader found in a line that asks to remember something."""

    order: int = 0
    """1 first, 2 second, ..., -1 last, 0 none."""
    tag: str = ""
    """One of the tags offered, or empty."""

    def export_state(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.order:
            data["order"] = self.order
        if self.tag:
            data["tag"] = self.tag
        return data

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> LineReading:
        return cls(
            order=int(data.get("order") or 0),
            tag=str(data.get("tag") or ""),
        )


def offered_tags(tags: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Tags to show the reader: no repeats, capped."""
    return tuple(dict.fromkeys(str(t).strip().lower() for t in tags if str(t).strip()))[:MAX_TAGS]


def build_reader_prompt(line: str, tags: tuple[str, ...]) -> str:
    """Instructions first (the same every call, so they can be cached), then tags and line."""
    shown = ", ".join(tags) if tags else "(none)"
    return f"{READER_INSTRUCTIONS}\n\nTAGS: {shown}\nLINE: {line.strip()}"


_ORDER_WORDS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}


def _order(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        n = int(value)
        return n if n == -1 or 0 <= n <= 20 else 0
    text = str(value or "").strip().lower()
    if text in _ORDER_WORDS:
        return _ORDER_WORDS[text]
    try:
        return _order(int(text))
    except ValueError:
        return 0


_REPLY = re.compile(r"^(.*?)\s+(-?\d+)$")


def parse_reader_reply(raw: str, tags: tuple[str, ...]) -> LineReading | None:
    """The reading, or None when the line doesn't ask to recall, names no tag
    or position (nothing memory search doesn't already cover), or is unusable."""
    lines = [ln.strip() for ln in (raw or "").strip().splitlines() if ln.strip()]
    if not lines:
        return None
    text = lines[-1].strip("`*. ").lower()
    if text in ("no", "none", "-"):
        return None
    match = _REPLY.match(text)
    tag_text, order = (match.group(1), _order(match.group(2))) if match else (text, 0)
    tag = tag_text.strip("\"'` ")
    tag = tag if tag in tags else ""
    if not tag and not order:
        return None
    return LineReading(order=order, tag=tag)


def call_line_reader(prompt: str, *, turn_number: int = 0) -> str:
    """One small completion with the app's model. Logs the call."""
    from campaign_rpg_engine.llm.client import get_text_completion
    from campaign_rpg_engine.log_utils import log_turn

    response = get_text_completion(prompt, temperature=0.0, max_tokens=READER_MAX_TOKENS)
    tokens = None
    if response.total_tokens is not None:
        tokens = {
            "prompt": response.prompt_tokens,
            "completion": response.completion_tokens,
            "total": response.total_tokens,
        }
    log_turn(
        turn_number,
        phase="line_reader",
        prompt=prompt,
        raw_output=response.raw_response,
        result=str(response.parsed),
        tokens=tokens,
    )
    return str(response.parsed)


def _read(line: str, tags: tuple[str, ...], reader: LineReaderFn, turn: int) -> LineReading | None:
    prompt = build_reader_prompt(line, tags)
    try:
        return parse_reader_reply(reader(prompt, turn_number=turn), tags)
    except Exception as exc:  # noqa: BLE001 - a failed read just means no label
        try:
            from campaign_rpg_engine.llm.memory_summary import log_consolidation_error

            log_consolidation_error(
                "Affinity 3 line reader failed; the line gets no label",
                exc,
                turn_number=turn,
                phase="line_reader",
                prompt=prompt,
            )
        except Exception:  # noqa: BLE001 - logging must never break the game
            pass
        return None


class SharedLineReader:
    """One read per (line, tags, reader), shared by every listener."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._futures: OrderedDict[tuple[Any, ...], Future[LineReading | None]] = OrderedDict()
        self._pool: ThreadPoolExecutor | None = None
        self.calls = 0

    def read(
        self,
        line: str,
        tags: tuple[str, ...],
        *,
        reader: LineReaderFn | None = None,
        turn: int = 0,
        background: bool = True,
    ) -> Future[LineReading | None]:
        fn = reader or call_line_reader
        key = (id(fn), line.strip(), tags)
        with self._lock:
            future = self._futures.get(key)
            if future is not None:
                self._futures.move_to_end(key)
                return future
            self.calls += 1
            if background:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="line-reader")
                future = self._pool.submit(_read, line, tags, fn, turn)
            else:
                future = Future()
            self._futures[key] = future
            while len(self._futures) > CACHE_SIZE:
                self._futures.popitem(last=False)
        if not background:
            future.set_result(_read(line, tags, fn, turn))
        return future

    def clear(self) -> None:
        with self._lock:
            self._futures.clear()
            self.calls = 0


SHARED_READER = SharedLineReader()
