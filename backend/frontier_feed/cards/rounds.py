"""Model calls for the card stage, answered by Message Batches across runs (#57).

The V7 card code (`checks`, `context`) makes its model calls through `ask(system, body, schema)`
and was run synchronously in the eval. The nightly job may only use the Batch API (#55), and a
batch answers in minutes to hours, so the same code runs here by **replay**:

- Each paper keeps a cache: request (hashed) -> the batch's answer.
- A pass runs the V7 functions from the start of a phase. A call already answered returns the
  cached answer. A call not yet answered is recorded, and a placeholder of the right shape is
  returned so the code runs on and records the other calls it can already make.
- A phase whose pass recorded a call is not finished: its result is thrown away, the recorded calls
  go into the night's next batch, and the next pass (after the batch ends) replays it from the
  cache. Only a pass with no new call produces a result.

So the code that runs is V7's, unchanged; only the transport differs. Calls whose inputs don't
depend on each other are asked in the same batch (the span check and the uncited-sentence rule; the
gate's two checks; every concept's background match). A placeholder can make a pass record a call
it wouldn't otherwise make (a concept's broader parent article is matched in the same round as the
concept's own article, when the placeholder said "no match"): a Haiku call of ~500 tokens, about
$0.00003, in exchange for one round less.

The pipeline (`pipeline.py`) puts barriers between phases whose inputs do depend on each other, so
a placeholder never reaches a later phase's request.
"""

from __future__ import annotations

import hashlib
import json
from typing import Callable

Ask = Callable[[str, str, dict], dict]


class RequestFailed(Exception):
    """A call's answer can't be used (an errored or expired request after its retries, a
    truncated or unparsable answer). The paper is dropped; its class name is counted."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def request_key(params: dict) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def stub(schema: dict):
    """The smallest value of a JSON schema's shape: the placeholder while a call is unanswered."""
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: stub(v) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        return []
    if t == "string":
        return ""
    if t == "integer":
        return 0
    if t == "boolean":
        return False
    return None


def text_of(message: dict) -> str:
    return "".join(b.get("text", "") for b in message.get("content") or [] if b.get("type") == "text")


class Calls:
    """One paper's calls. `state` is the paper's stored `calls` dict:
    {"results": {key: message dict | {"error": kind}}}."""

    def __init__(self, state: dict, max_tokens: dict):
        self.results: dict = state.setdefault("results", {})
        self.max_tokens = max_tokens
        self.new: dict[str, dict] = {}            # requests recorded in this pass: key -> params

    @property
    def pending(self) -> bool:
        return bool(self.new)

    def call(self, params: dict) -> dict | None:
        """The answer (a message dict, or {"error": kind}), or None after recording the request."""
        k = request_key(params)
        got = self.results.get(k)
        if got is None:
            self.new.setdefault(k, params)
        return got

    def forget(self, params: dict) -> None:
        """Drop a stored answer, so the next pass asks again (a check that decided `retry`)."""
        self.results.pop(request_key(params), None)

    def ask(self, model: str, effort: str) -> Ask:
        """The V7 `ask`: structured output at `effort`, the same request the eval made
        (eval/v7_eval.py `make_ask`), sent through the Batch API."""
        max_tokens = int(self.max_tokens.get(model, self.max_tokens["default"]))

        def ask(system: str, body: str, schema: dict) -> dict:
            params = {"model": model, "max_tokens": max_tokens, "system": system,
                      "messages": [{"role": "user", "content": body}],
                      "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}}}
            msg = self.call(params)
            if msg is None:
                return stub(schema)
            if "error" in msg:
                raise RequestFailed(f"request_{msg['error']}")
            if msg.get("stop_reason") != "end_turn":
                raise RequestFailed(f"stop_{msg.get('stop_reason')}")
            try:
                return json.loads(text_of(msg))
            except ValueError:
                raise RequestFailed("unparsable") from None
        return ask
