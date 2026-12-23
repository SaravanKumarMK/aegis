"""One tiny real model call: ``python -m aegis.llm.smoke``.

Prints only the model name, latency and ok/fail. Never prints the key or a raw
provider error (which could echo request details). When the configured model is
refused, lists the available model names so a better one can be chosen.
"""

from __future__ import annotations

import asyncio
import sys
import time

from aegis.core.logging import configure_logging
from aegis.llm.base import ModelUnavailable
from aegis.llm.factory import build_llm
from aegis.llm.gemini import GeminiLLM

_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
}


async def _main() -> int:
    llm = build_llm()
    if llm is None:
        print("gemini key: not configured")  # noqa: T201
        return 1
    started = time.monotonic()
    try:
        out = await llm.generate_json(
            system="You are a health check. Reply with JSON only.",
            prompt='Return {"ok": true}.',
            schema=_SCHEMA,
            purpose="smoke",
        )
    except ModelUnavailable:
        ms = (time.monotonic() - started) * 1000
        print(f"model: {llm.model_name}  latency_ms: {ms:.0f}  result: fail")  # noqa: T201
        if isinstance(llm, GeminiLLM):
            for reason in llm.last_failures:
                print(f"  {reason}")  # noqa: T201 - key-free reasons (HTTP status only)
            try:
                names = await llm.list_models()
            except ModelUnavailable as exc:
                print(f"  could not list models: {exc.message}")  # noqa: T201
            else:
                print("available flash models:")  # noqa: T201
                for name in sorted(n for n in names if "flash" in n):
                    print(f"  {name}")  # noqa: T201
        return 1
    ms = (time.monotonic() - started) * 1000
    answered = getattr(llm, "last_model", None) or llm.model_name
    status = "ok" if out.get("ok") is True else "fail (unexpected reply)"
    print(f"model: {answered}  latency_ms: {ms:.0f}  result: {status}")  # noqa: T201
    for reason in getattr(llm, "last_failures", []):
        print(f"  fell back because {reason}")  # noqa: T201 - key-free (status only)
    return 0 if status == "ok" else 1


def main() -> None:
    configure_logging(level="ERROR")  # keep output to the lines printed here
    sys.exit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
