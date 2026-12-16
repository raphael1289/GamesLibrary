import hashlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path

PT_BR_URL = "https://raw.githubusercontent.com/Langegen/switch-game-collection/main/PT_BR_catalog.json"
TORBOX_API = "https://api.torbox.app/v1/api/torrents/mylist?bypass_cache=true"
FALLBACK_COVER = "https://raw.githubusercontent.com/i3sey/pipensx/main/resources/screen_catalog.jpg"

SWITCH_EXTS = (".nsp", ".xci", ".nsz", ".nro")
TITLE_ID_RE = re.compile(r"(0100[0-9a-fA-F]{12})")
BTIH_RE = re.compile(r"urn:btih:([a-fA-F0-9]{40}|[a-zA-Z2-7]{32})", re.I)


def fetch_json(url: str, headers: dict | None = None):
    req_headers = {"User-Agent": "pipensx-torbox-sync/1"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def extract_infohash(magnet: str) -> str:
    m = BTIH_RE.search(magnet or "")
    return m.group(1).lower() if m else ""


def extract_title_id(text: str) -> str:
    m = TITLE_ID_RE.search(text or "")
    return m.group(1).upper() if m else ""


def normalize_name(name: str) -> str:
    s = re.sub(r"\.(nsp|xci|nsz|nro)$", "", name, flags=re.I)
    s = re.sub(r"\[[^\]]*\]|\([^\)]*\)", " ", s)
    s = re.sub(r"\bv?\d+(\.\d+)+\b", " ", s, flags=re.I)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return " ".join(s.split())


def has_switch_file(torrent: dict) -> bool:
    files = torrent.get("files") or []
    if files:
        return any((f.get("name") or "").lower().endswith(SWITCH_EXTS) for f in files)
    return (torrent.get("name") or "").lower().endswith(SWITCH_EXTS)


def detect_torrent_title_id(torrent: dict) -> str:
    tid = extract_title_id(torrent.get("name") or "")
    if tid:
        return tid
    for f in torrent.get("files") or []:
        tid = extract_title_id(f.get("name") or "")
        if tid:
            return tid
    return ""


def main():
    api_key = os.environ["TORBOX_API_KEY"].strip()
    repo_slug = os.environ.get("GITHUB_REPOSITORY", "raphael1289/GamesLibrary")
    now_ts = int(time.time())

    base_catalog = fetch_json(PT_BR_URL)
    by_hash: dict[str, int] = {}
    by_tid: dict[str, int] = {}
    by_name: dict[str, int] = {}

    for idx, item in enumerate(base_catalog):
        ih = extract_infohash(item.get("magnet") or item.get("magnetURI") or "")
        if ih and ih not in by_hash:
            by_hash[ih] = idx
        tid = (item.get("title_id") or extract_title_id(item.get("title") or "")).upper()
        if tid and tid not in by_tid:
            by_tid[tid] = idx
        norm = normalize_name(item.get("title") or "")
        if norm and norm not in by_name:
            by_name[norm] = idx

    tb_resp = fetch_json(TORBOX_API, headers={"Authorization": f"Bearer {api_key}"})
    torrents = tb_resp.get("data") or []

    consumed_base_indices: set[int] = set()
    torbox_entries: list[dict] = []

    for t in torrents:
        if not has_switch_file(t):
            continue
        infohash = (t.get("hash") or "").lower()
        raw_name = (t.get("name") or "").strip()
        size = int(t.get("size") or 0)
        if not infohash or not raw_name or size <= 0:
            continue

        tid = detect_torrent_title_id(t)
        norm = normalize_name(raw_name)
        torbox_magnet = f"magnet:?xt=urn:btih:{infohash}&tr=http%3A%2F%2Fbt4.t-ru.org%2Fann%3Fmagnet"

        match_idx = by_hash.get(infohash)
        if match_idx is None and tid:
            match_idx = by_tid.get(tid)
        if match_idx is None and norm:
            match_idx = by_name.get(norm)

        if match_idx is not None and match_idx not in consumed_base_indices:
            consumed_base_indices.add(match_idx)
            entry = dict(base_catalog[match_idx])
            entry["magnet"] = torbox_magnet
            entry["size"] = size
            entry["size_bytes"] = size
            entry["published_date"] = now_ts
            entry["catalog_generated_at"] = now_ts
            entry.pop("magnetURI", None)
            if tid and not entry.get("title_id"):
                entry["title_id"] = tid
        else:
            entry = {
                "title": raw_name,
                "magnet": torbox_magnet,
                "cover": FALLBACK_COVER,
                "size": size,
                "size_bytes": size,
                "catalog_generated_at": now_ts,
                "published_date": now_ts,
            }
            if tid:
                entry["title_id"] = tid

        if not entry["title"].startswith("[TB]"):
            entry["title"] = f"[TB] {entry['title']}"
        desc = entry.get("description") or ""
        if not desc.startswith("[TB] Fonte: TorBox"):
            entry["description"] = f"[TB] Fonte: TorBox ({raw_name})\n\n{desc}".strip()

        torbox_entries.append(entry)

    fallback_entries = [
        item for idx, item in enumerate(base_catalog) if idx not in consumed_base_indices
    ]
    merged = torbox_entries + fallback_entries

    out_dir = Path("out")
    out_dir.mkdir(exist_ok=True)
    catalog_bytes = json.dumps(merged, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (out_dir / "catalog.json").write_bytes(catalog_bytes)

    sha256 = hashlib.sha256(catalog_bytes).hexdigest()
    manifest = {
        "schemaVersion": 2,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
        "catalog": {
            "url": f"https://raw.githubusercontent.com/{repo_slug}/main/catalog.json",
            "sha256": sha256,
            "bytes": len(catalog_bytes),
            "entries": len(merged),
        },
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(
        f"Concluído: {len(torbox_entries)} priorizados do TorBox + "
        f"{len(fallback_entries)} fallback PT_BR = {len(merged)} total"
    )


if __name__ == "__main__":
    main()
