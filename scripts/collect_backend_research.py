"""Retain public documentation snapshots, without executing downloaded content.

Not run by CI. This opt-in collector writes only to a fresh external directory.
Failed retrievals remain failures, not evidence of platform compatibility.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 4 * 1024 * 1024


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def collect(identity, url, output):
    if not re.fullmatch(r"[a-z0-9-]+", identity) or urlsplit(url).scheme != "https":
        raise ValueError("Sources require a safe identifier and HTTPS")
    result = {"url": url, "retrieved_at": datetime.now(UTC).isoformat()}
    try:
        request = Request(url, headers={"User-Agent": "PiPhi-backend-documentation-review/1.0"})
        with urlopen(request, timeout=45) as response:
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Documentation snapshot exceeds size bound")
            result.update(status=response.status, final_url=response.url,
                          content_type=response.headers.get("Content-Type", ""))
        text = data.decode("utf-8", errors="replace")
        (output / f"{identity}.raw").write_bytes(data)
        if "html" in result["content_type"] or "<html" in text[:500].lower():
            parser = PlainText()
            parser.feed(text)
            text = "\n".join(parser.parts)
        (output / f"{identity}.txt").write_text(text, encoding="utf-8")
        result.update(retrieved=True, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    except Exception as error:
        result.update(retrieved=False, error=f"{type(error).__name__}: {error}")
    return identity, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=ROOT / "docs/backend-research-urls.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() or output.is_relative_to(ROOT):
        raise ValueError("Use a fresh directory outside the repository")
    output.mkdir(parents=True)
    sources = json.loads(args.sources.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(collect, identity, url, output) for identity, url in sources.items()]
        results = dict(future.result() for future in futures)
    (output / "receipts.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "sources": len(results), "retrieved": sum(item["retrieved"] for item in results.values()),
        "failures": {key: item["error"] for key, item in results.items() if not item["retrieved"]},
    }, indent=2))


if __name__ == "__main__":
    main()
