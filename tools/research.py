#!/usr/bin/env python3
"""Multi-source research from the shell.

One query, several independent indexes, results printed with URLs and a
snippet. Sources that refuse the request are reported by name instead of
silently returning nothing, because "no results" and "blocked" mean different
things when you are trying to establish whether a problem is known.

    tools/research.py "cloudflared quick tunnel sse"
    tools/research.py "cfargotunnel worker fetch" --sources hn,gh,so
    tools/research.py --extract https://developers.cloudflare.com/.../error-1016/

Sources: hn (Hacker News), gh (GitHub issues/PRs), so (Stack Overflow),
cf (Cloudflare community), reddit. Some reject non-browser clients; those are
listed under "blocked" and are better read with a real browser.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TOOL_UA = "fleet-research/1.0 (+https://github.com/Numeracy0659/ARtext)"
SOURCES = ("hn", "gh", "so", "cf", "reddit")


def fetch(url, accept="application/json", ua=TOOL_UA, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def clip(text, n=260):
    return " ".join((text or "").split())[:n]


def src_hn(q, limit):
    data = json.loads(fetch(
        "https://hn.algolia.com/api/v1/search?tags=comment&hitsPerPage=%d&query=%s"
        % (limit, urllib.parse.quote(q))))
    out = []
    for hit in data.get("hits", []):
        out.append({
            "source": "hn",
            "date": (hit.get("created_at") or "")[:10],
            "title": "HN comment",
            "snippet": clip(hit.get("comment_text")),
            "url": "https://news.ycombinator.com/item?id=" + str(hit.get("objectID")),
        })
    return out


def src_gh(q, limit):
    data = json.loads(fetch(
        "https://api.github.com/search/issues?per_page=%d&q=%s"
        % (limit, urllib.parse.quote(q))))
    out = []
    for it in data.get("items", []):
        out.append({
            "source": "gh",
            "date": (it.get("created_at") or "")[:10],
            "title": f"[{it.get('state')}] {it.get('title')}",
            "snippet": clip(it.get("body")),
            "url": it.get("html_url"),
        })
    return out


def src_so(q, limit):
    data = json.loads(fetch(
        "https://api.stackexchange.com/2.3/search/advanced?order=desc&sort=relevance"
        "&pagesize=%d&site=stackoverflow&q=%s" % (limit, urllib.parse.quote(q))))
    out = []
    for it in data.get("items", []):
        out.append({
            "source": "so",
            "date": (it.get("creation_date") and ""),
            "title": f"[score {it.get('score')}] {html.unescape(it.get('title', ''))}",
            "snippet": clip(html.unescape(it.get("body_markdown", ""))),
            "url": it.get("link"),
        })
    return out


def src_cf(q, limit):
    data = json.loads(fetch(
        "https://community.cloudflare.com/search.json?q=" + urllib.parse.quote(q),
        ua=BROWSER_UA))
    topics = {t["id"]: t for t in data.get("topics", [])}
    out = []
    for post in (data.get("posts") or [])[:limit]:
        t = topics.get(post.get("topic_id"), {})
        out.append({
            "source": "cf",
            "date": (t.get("created_at") or "")[:10],
            "title": t.get("title") or "Cloudflare community post",
            "snippet": clip(post.get("blurb")),
            "url": "https://community.cloudflare.com/t/%s/%s" % (t.get("slug", ""), post.get("topic_id")),
        })
    return out


def src_reddit(q, limit):
    data = json.loads(fetch(
        "https://www.reddit.com/search.json?limit=%d&q=%s"
        % (limit, urllib.parse.quote(q)), ua=BROWSER_UA))
    out = []
    for child in data.get("data", {}).get("children", []):
        d = child.get("data", {})
        out.append({
            "source": "reddit",
            "date": "",
            "title": f"r/{d.get('subreddit')}: {d.get('title')}",
            "snippet": clip(d.get("selftext")),
            "url": "https://reddit.com" + str(d.get("permalink", "")),
        })
    return out


ADAPTERS = {"hn": src_hn, "gh": src_gh, "so": src_so, "cf": src_cf, "reddit": src_reddit}


def extract(url):
    raw = fetch(url, accept="text/html", ua=BROWSER_UA, timeout=30)
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S)
    text = html.unescape(" ".join(re.sub(r"<[^>]+>", " ", text).split()))
    return text


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="?", default="")
    ap.add_argument("--sources", default=",".join(SOURCES))
    ap.add_argument("--limit", type=int, default=6)
    ap.add_argument("--extract", metavar="URL")
    ap.add_argument("--chars", type=int, default=3000)
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args()

    if args.extract:
        print(extract(args.extract)[: args.chars])
        return

    if not args.query:
        ap.error("a query is required unless --extract is used")

    wanted = [s.strip() for s in args.sources.split(",") if s.strip()]
    unknown = [s for s in wanted if s not in ADAPTERS]
    if unknown:
        ap.error(f"unknown source(s): {', '.join(unknown)}; pick from {', '.join(SOURCES)}")

    results, blocked = [], []
    for name in wanted:
        try:
            results.extend(ADAPTERS[name](args.query, args.limit))
        except urllib.error.HTTPError as e:
            blocked.append(f"{name} (HTTP {e.code})")
        except Exception as e:  # network, JSON shape, rate limit
            blocked.append(f"{name} ({type(e).__name__})")

    if args.as_json:
        print(json.dumps({"query": args.query, "results": results, "blocked": blocked}, indent=2))
    else:
        print(f'query: {args.query!r}   {len(results)} result(s)')
        for r in results:
            print(f"\n[{r['source']} {r['date']}] {r['title']}")
            if r["snippet"]:
                print(f"  {r['snippet']}")
            print(f"  {r['url']}")
        if blocked:
            print(f"\nblocked: {', '.join(blocked)} (read these in a browser)")

    sys.exit(1 if blocked and not results else 0)


if __name__ == "__main__":
    main()
