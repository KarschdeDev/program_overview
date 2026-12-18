#!/usr/bin/env python3
"""
EPG Generator
Downloads XMLTV EPG from configured sources, remaps channel IDs
to match the M3U tvg-ids, and outputs a compressed epg.xml.gz.
"""
import gzip
import json
import os
import re
import sys
import io
import time
from datetime import datetime, timedelta, timezone

try:
    import requests
except ImportError:
    print("ERROR: requests not installed. Run: pip install requests")
    sys.exit(1)

try:
    import xml.etree.ElementTree as ET
except ImportError:
    print("ERROR: xml.etree.ElementTree not available")
    sys.exit(1)

CONFIG_FILE = "config.json"
MAPPING_FILE = "channel_mapping.json"


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def download_epg(url: str, retries: int = 3, retry_delay: int = 30) -> bytes:
    print(f"  Downloading: {url}")
    for attempt in range(1, retries + 1):
        r = requests.get(url, timeout=180, headers={"User-Agent": "EPGGenerator/1.0"})
        if r.status_code == 503:
            msg = r.content.decode("utf-8", errors="replace")[:120].strip()
            if attempt < retries:
                print(f"  503 ({msg}) — retrying in {retry_delay}s (attempt {attempt}/{retries})")
                time.sleep(retry_delay)
                continue
            raise RuntimeError(f"503 after {retries} attempts: {msg}")
        r.raise_for_status()
        content = r.content
        # Auto-decompress only if actually gzipped (server may return plain XML despite .gz extension)
        if content[:2] == b"\x1f\x8b":
            content = gzip.decompress(content)
        return content
    raise RuntimeError("download_epg: exhausted retries")


def parse_epg(data: bytes):
    text = data.decode("utf-8", errors="replace")
    # Strip BOM if present
    text = text.lstrip("﻿")
    root = ET.fromstring(text)
    channels = {ch.get("id"): ch for ch in root.findall("channel")}
    programmes = root.findall("programme")
    return channels, programmes


def parse_start(start_str: str):
    try:
        return datetime.strptime(start_str[:14], "%Y%m%d%H%M%S")
    except Exception:
        return None


def in_window(start_str: str, days_back: int, days_ahead: int) -> bool:
    dt = parse_start(start_str)
    if dt is None:
        return True
    now = datetime.utcnow()
    return (now - timedelta(days=days_back)) <= dt <= (now + timedelta(days=days_ahead))


def build_output(source_channels, source_programmes, mapping, days_back, days_ahead):
    # Skip null entries (low-confidence matches deliberately excluded)
    active = {k: v for k, v in mapping.items() if v is not None}
    # reverse: source_id -> m3u_tvg_id
    reverse = {v: k for k, v in active.items()}
    included_source_ids = set(active.values())

    root = ET.Element("tv", {
        "source-info-name": "EPG Generator",
        "generator-info-name": "generate_epg.py",
        "generator-info-url": "",
    })

    channels_written = set()
    for source_id, ch_elem in source_channels.items():
        if source_id in included_source_ids:
            m3u_id = reverse[source_id]
            new_ch = ET.SubElement(root, "channel", {"id": m3u_id})
            for child in ch_elem:
                new_ch.append(child)
            channels_written.add(source_id)

    prog_count = 0
    for prog in source_programmes:
        channel_id = prog.get("channel", "")
        start = prog.get("start", "")
        if channel_id not in included_source_ids:
            continue
        if not in_window(start, days_back, days_ahead):
            continue
        m3u_id = reverse[channel_id]
        new_prog = ET.Element("programme", {
            "start": prog.get("start", ""),
            "stop": prog.get("stop", ""),
            "channel": m3u_id,
        })
        for child in prog:
            new_prog.append(child)
        root.append(new_prog)
        prog_count += 1

    print(f"  Output: {len(channels_written)} channels, {prog_count} programmes")
    return root


def _parse_xmltv_dt(s: str):
    """Parse XMLTV time string '20261218140000 +0100' to UTC datetime, or None on error."""
    if not s or len(s) < 14:
        return None
    try:
        dt = datetime.strptime(s[:14], "%Y%m%d%H%M%S")
        tz_part = s[14:].strip()
        if len(tz_part) >= 5:
            sign = 1 if tz_part[0] == '+' else -1
            tz_h = int(tz_part[1:3])
            tz_m = int(tz_part[3:5])
            dt -= timedelta(hours=tz_h * sign, minutes=tz_m * sign)
        return dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def write_json(root, output_dir: str):
    """Write output/epg.json (today + 2 days) for the web TV guide."""
    channel_meta = {}
    if os.path.exists("channels.json"):
        try:
            for entry in load_json("channels.json"):
                channel_meta[entry["tvg_id"]] = {
                    "g": entry.get("group", ""),
                    "l": entry.get("logo", "")
                }
        except Exception as e:
            print(f"  Warning: could not load channels.json: {e}", file=sys.stderr)

    now_utc = datetime.now(timezone.utc)
    day_start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = day_start + timedelta(days=2)

    channels_dict = {}
    for ch in root.findall("channel"):
        ch_id = ch.get("id", "")
        name_elem = ch.find("display-name")
        name = name_elem.text if name_elem is not None else ch_id
        meta = channel_meta.get(ch_id, {})
        channels_dict[ch_id] = {
            "id": ch_id,
            "n": name,
            "g": meta.get("g", ""),
            "l": meta.get("l", ""),
            "p": []
        }

    for prog in root.findall("programme"):
        ch_id = prog.get("channel", "")
        start_str = prog.get("start", "")
        stop_str = prog.get("stop", "")

        start_dt = _parse_xmltv_dt(start_str)
        if start_dt is None or start_dt < day_start or start_dt > window_end:
            continue

        title_elem = prog.find("title")
        title = title_elem.text if title_elem is not None else ""

        desc_elem = prog.find("desc")
        desc = ""
        if desc_elem is not None and desc_elem.text:
            desc = desc_elem.text[:300]

        cat_elem = prog.find("category")
        cat = cat_elem.text if cat_elem is not None else ""

        if ch_id in channels_dict:
            channels_dict[ch_id]["p"].append({
                "s": start_str,
                "e": stop_str,
                "t": title,
                "d": desc,
                "c": cat
            })

    result = [ch for ch in channels_dict.values() if ch["p"]]

    output_path = os.path.join(output_dir, "epg.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(',', ':'))

    size_kb = os.path.getsize(output_path) // 1024
    print(f"JSON: {output_path} ({len(result)} channels, {size_kb} KB)")


def main():
    config = load_json(CONFIG_FILE)
    mapping = load_json(MAPPING_FILE)

    output_file = config.get("output_file", "output/epg.xml.gz")
    days_back = config.get("days_back", 1)
    days_ahead = config.get("days_ahead", 7)

    all_channels = {}
    all_programmes = []

    for source in config["epg_sources"]:
        name = source.get("name", source["url"])
        url = source["url"]

        if url == "REPLACE_WITH_YOUR_EPG_SOURCE_URL":
            print(f"SKIP: {name} — URL not configured in config.json")
            continue

        print(f"Source: {name}")
        try:
            data = download_epg(url)
            channels, programmes = parse_epg(data)
            all_channels.update(channels)
            all_programmes.extend(programmes)
            print(f"  Parsed: {len(channels)} channels, {len(programmes)} programmes")
        except Exception as e:
            print(f"  ERROR: {e}", file=sys.stderr)

    if not all_channels and not all_programmes:
        print("\nERROR: No EPG data fetched. Check config.json sources.", file=sys.stderr)
        sys.exit(1)

    print(f"\nBuilding output (window: -{days_back}d / +{days_ahead}d from now)...")
    root = build_output(all_channels, all_programmes, mapping, days_back, days_ahead)

    output_dir = os.path.dirname(output_file) or "."
    os.makedirs(output_dir, exist_ok=True)
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    with gzip.open(output_file, "wb") as f:
        f.write(xml_bytes)

    size_kb = os.path.getsize(output_file) // 1024
    print(f"\nDone: {output_file} ({size_kb} KB)")
    write_json(root, output_dir)


if __name__ == "__main__":
    main()
