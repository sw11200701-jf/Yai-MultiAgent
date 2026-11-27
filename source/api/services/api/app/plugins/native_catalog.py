"""Display metadata from a fixed public DSH format-1 index."""
import asyncio
import gzip
import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import httpx

INDEX = "https://dpharness.com/market/index.json"
SAMPLE = "yai-dsh-sample-count"
BUNDLED = {"name": SAMPLE, "title": "样本编号统计 · 本地示例", "author": "Yai", "category": "本地示例",
           "description": "统计样本编号总数、唯一编号数并列出重复项，可离线安装。",
           "versions": ["1.0.0"], "installable_versions": ["1.0.0"], "url": ""}
_refresh_lock = asyncio.Lock()
_updated = None
_last_attempt = None
_last_failed = False


def label(value):
    if isinstance(value, dict):
        value = value.get("zh") or value.get("en")
    return value if isinstance(value, str) else ""


def website(value):
    if not isinstance(value, str):
        return ""
    url = urlsplit(value)
    return value if url.scheme == "https" and url.hostname and not url.username and not url.password else ""


def summarize(doc):
    if doc.get("format") != 1 or not isinstance(doc.get("plugins"), list):
        raise ValueError("Unknown market index format")
    categories = doc.get("metadata", {}).get("categories", {})
    result = []
    for plugin in doc["plugins"]:
        key = plugin["name"]
        meta = plugin.get("metadata", {})
        category = meta.get("category", "")
        versions = [v["version"] for v in plugin["versions"] if isinstance(v.get("version"), str)]
        installable = [v["version"] for v in plugin["versions"] if isinstance(v.get("version"), str)
                       and v.get("source") in ({"type": "npm"}, {"type": "npm", "registry": "https://registry.npmjs.org"})]
        if not isinstance(key, str) or not versions:
            continue
        result.append({"name": key, "title": label(plugin.get("title")) or key,
                       "author": label(plugin.get("author")), "description": label(plugin.get("description")),
                       "category": label(categories.get(category, {}).get("title")) or category,
                       "versions": versions, "installable_versions": installable,
                       "engines": {v["version"]: v["engines"]["dsh"] for v in plugin["versions"]
                                   if v.get("version") in installable and isinstance((v.get("engines") or {}).get("dsh"), str)},
                       "url": website(plugin.get("homepage")) or website((plugin.get("repository") or {}).get("url"))})
    if not result:
        raise ValueError("Empty index")
    return result


@lru_cache(maxsize=1)
def snapshot():
    with gzip.open(Path(__file__).with_name("native_catalog.json.gz"), "rt", encoding="utf8") as src:
        return json.load(src)


async def catalog_page(query, page, refresh):
    global _updated, _last_attempt, _last_failed
    if refresh:
        async with _refresh_lock:
            if _last_attempt is None or monotonic() - _last_attempt > 60:
                _last_attempt = monotonic()
                try:
                    async with asyncio.timeout(18), httpx.AsyncClient(timeout=12, trust_env=False) as client:
                        async with client.stream("GET", INDEX) as response:
                            response.raise_for_status()
                            body = bytearray()
                            async for part in response.aiter_bytes():
                                if len(body) + len(part) > 8 * 1024 * 1024:
                                    raise ValueError("Index size limit exceeded")
                                body.extend(part)
                    items = await asyncio.to_thread(lambda: summarize(json.loads(body)))
                    _updated = {"items": items, "date": datetime.now(timezone.utc).isoformat()}
                    _last_failed = False
                except (TimeoutError, httpx.HTTPError, KeyError, AttributeError, TypeError, ValueError):
                    _last_failed = True
    catalog = _updated or snapshot()
    needle = query.strip().casefold()
    matches = [x for x in market_items() if not needle or any(needle in x[k].casefold() for k in ("title","name","author","category","description"))]
    page = min(page, max(1, (len(matches)+19)//20))
    return {"items": matches[(page-1)*20:page*20], "total": len(matches), "page": page,
            "date": catalog["date"], "refresh_failed": _last_failed}


def market_items():
    yield BUNDLED
    yield from (row for row in (_updated or snapshot())["items"] if row["name"] != SAMPLE)
