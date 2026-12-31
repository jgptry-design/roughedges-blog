#!/usr/bin/env python3
"""Pre-build step for Cloudflare Pages (and local test builds).

Posts are stored Obsidian-friendly: nested tags in frontmatter
(e.g. '#where/Scotland', '#topic/cycling/mtb') and [[wikilinks]].
Hugo needs flat tags and plain text, so this script rewrites them in-place
just before `hugo` runs. The build environment is disposable, so the git
repo always keeps the Obsidian-friendly originals.

Tolerates already-flat tags (older posts), so both formats work during the
transition.

Usage: python tools/obsidian_to_hugo.py [content_dir]
"""

import re
import sys
from pathlib import Path
from urllib.parse import unquote

WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")


def flatten_tag(tag):
    """'#where/Wales/North_Wales' -> ['Wales', 'North-Wales']; '#what/blog' -> [];
    '#when/late-writeup' -> ['late-writeup']; plain 'caving' -> ['caving']."""
    tag = tag.strip().strip("'\"").lstrip("#")
    if not tag:
        return []
    if tag.startswith(("what/", "status/")):
        return []
    if tag.startswith("when/"):
        tag = tag[len("when/"):]
        return [tag.replace("_", "-")] if tag else []
    if tag.startswith("who/"):
        tag = tag[len("who/"):]
        return [tag.replace("_", "-")] if tag else []
    for prefix in ("topic/", "where/"):
        if tag.startswith(prefix):
            tag = tag[len(prefix):]
            return [p.replace("_", "-") for p in tag.split("/") if p]
    return [tag.replace("_", "-")]


def convert_wikilinks(text):
    """[[John Martin|John]] -> John; [[../path/Note.md]] -> Note."""
    def sub(m):
        inner = m.group(1)
        if "|" in inner:
            return inner.split("|", 1)[1].strip()
        return inner.split("/")[-1].split("#")[0].removesuffix(".md")
    return WIKILINK_RE.sub(sub, text)


TAG_ITEM_RE = re.compile(r"^\s*-\s+\S.*$")


def process_file(path, changed):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    if len(lines) < 2 or lines[0].strip() != "---":
        # no frontmatter; still strip wikilinks in the body if any
        new = convert_wikilinks(text)
        if new != text:
            path.write_text(new, encoding="utf-8")
            changed.append((path, "wikilinks (no frontmatter)"))
        return

    # find end of frontmatter
    end = next((i for i, l in enumerate(lines[1:], 1) if l.strip() == "---"), None)
    if end is None:
        return

    fm, body = lines[:end + 1], lines[end + 1:]

    # --- tags block ---
    out_fm = []
    i = 0
    tags_done = False
    while i < len(fm):
        line = fm[i]
        m_inline = re.match(r"^tags:\s*\[(.*)\]\s*$", line)
        m_block = re.match(r"^tags:\s*$", line)
        if tags_done or (m_inline is None and m_block is None):
            out_fm.append(line)
            i += 1
            continue
        tags_done = True
        flat, seen = [], set()

        def add(raw):
            for t in flatten_tag(raw):
                if t.lower() not in seen:
                    seen.add(t.lower())
                    flat.append(t)

        if m_inline:
            for raw in m_inline.group(1).split(","):
                add(raw)
            i += 1
        else:
            i += 1
            indent = "  "
            first = True
            while i < len(fm):
                item = fm[i].rstrip("\r\n")
                if not TAG_ITEM_RE.match(item):
                    break
                if first:
                    indent = item[:len(item) - len(item.lstrip())]
                    first = False
                add(item.strip().lstrip("-").strip())
                i += 1
        if flat:
            out_fm.append("tags:\n" + "".join(f'{indent}- {t}\n' for t in flat))
        else:
            out_fm.append("tags: []\n")

    # --- wikilinks in body ---
    new_body = convert_wikilinks("".join(body))

    new_text = "".join(out_fm) + new_body
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        changed.append((path, "tags/wikilinks"))


FRONTMATTER_RE = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
# Code and HTML comments may show these things on purpose, so they are not checked.
CODE_RE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`|<!--.*?-->", re.S)
SOURCE_RE = re.compile(
    r"""<(?:img|video|source)\b[^>]*?\bsrc\s*=\s*["']([^"']*)["']"""
    r"""|!\[[^\]]*\]\(\s*<?([^)>]+?)>?(?:\s+"[^"]*")?\)"""
)


def exists_exactly(folder, name):
    """True if the file is there with exactly these capitals."""
    here = folder
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            here = here.parent
            continue
        if not here.is_dir() or part not in {p.name for p in here.iterdir()}:
            return False
        here = here / part
    return here.is_file()


def check_posts(content):
    """Return the mistakes in content/posts that would show up on the blog."""
    problems = []
    for md in sorted((content / "posts").rglob("*.md")):
        text = md.read_text(encoding="utf-8-sig")
        name = md.relative_to(content).as_posix()
        frontmatter = FRONTMATTER_RE.match(text)
        if frontmatter and re.search(r"^draft:[ \t]*true\b", frontmatter[1], re.M | re.I):
            problems.append(f"{name}: draft is still true")
        body = CODE_RE.sub("", text[frontmatter.end() if frontmatter else 0:])
        if "![[" in body:
            problems.append(f"{name}: has a ![[...]] embed")
        if "![LOCAL COPY]" in body:
            problems.append(f"{name}: has a LOCAL COPY video line")
        for match in SOURCE_RE.finditer(body):
            source = (match[1] if match[1] is not None else match[2]).strip()
            if source.startswith(("http:", "https:", "data:", "/", "{{")):
                continue
            path = unquote(source.split("?")[0].split("#")[0])
            if not path or not exists_exactly(md.parent, path):
                problems.append(f"{name}: missing image or video: {source or '(empty)'}")
    return problems


def main():
    content = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "content"
    if not content.is_dir():
        print(f"content dir not found: {content}")
        return 1
    # Check before converting, which would hide ![[...]] embeds.
    problems = check_posts(content)
    if problems:
        print(f"BUILD STOPPED: {len(problems)} problem(s) in posts. The live blog has not changed.")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print("post check: OK")
    changed = []
    for md in sorted(content.rglob("*.md")):
        try:
            process_file(md, changed)
        except Exception as e:  # never break the build silently
            print(f"ERROR processing {md}: {e}")
            return 1
    print(f"obsidian_to_hugo: {len(changed)} file(s) transformed")
    for p, what in changed[:10]:
        print(f"  {p.relative_to(content)} ({what})")
    if len(changed) > 10:
        print(f"  ... and {len(changed) - 10} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
