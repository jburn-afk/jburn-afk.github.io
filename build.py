#!/usr/bin/env python3
"""
Build the website from the Obsidian vault in ./content into ./_site.

    python build.py            # build once
    python build.py --serve    # build, serve at http://localhost:8000, rebuild on changes

Supports the Obsidian markdown you are likely to use: YAML frontmatter, [[wikilinks]]
(with #heading and |alias), ![[embeds]] for images/PDFs/video/other notes, callouts
(> [!note], foldable with + or -), ==highlights==, %%comments%%, task lists, footnotes,
tables, code highlighting and $math$.
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import html
import http.server
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

import markdown
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pygments.formatters import HtmlFormatter

try:
    from PIL import Image  # optional: gives images their real size so pages don't jump while loading
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parent
CONTENT = ROOT / "content"
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
OUT = ROOT / "_site"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".bmp"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".ogv"}
AUDIO_EXT = {".mp3", ".wav", ".ogg", ".m4a", ".flac"}


# --------------------------------------------------------------------------- helpers

def slugify(text: str, sep: str = "-") -> str:
    text = re.sub(r"[^\w\s-]", "", text.lower(), flags=re.UNICODE).strip()
    return re.sub(r"[\s_-]+", sep, text)


def skipped(rel: Path) -> bool:
    """Hidden folders (.obsidian, .trash) and folders starting with _ (e.g. _templates) are not published."""
    return any(part.startswith((".", "_")) for part in rel.parts)


def split_frontmatter(text: str) -> tuple[dict, str]:
    if text.startswith("---"):
        m = re.match(r"^---\s*\n(.*?)\n---\s*(\n|$)", text, re.S)
        if m:
            meta = yaml.safe_load(m.group(1)) or {}
            return (meta if isinstance(meta, dict) else {}), text[m.end():]
    return {}, text


# Semesters, for sorting: roughly when each one ends.
SEASONS = {"winter": 2, "spring": 5, "summer": 8, "fall": 12, "autumn": 12}
SEASON_RE = re.compile(r"^\s*(winter|spring|summer|fall|autumn)\s+(\d{4})\s*$", re.I)


def as_date(value) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, int):  # e.g. `date: 2025`
        return dt.date(value, 1, 1)
    if isinstance(value, str):
        m = SEASON_RE.match(value)  # e.g. "Fall 2025"
        if m:
            return dt.date(int(m.group(2)), SEASONS[m.group(1).lower()], 1)
        for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
            try:
                return dt.datetime.strptime(value.strip(), fmt).date()
            except ValueError:
                pass
    return None


def as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip().lstrip("#") for v in re.split(r"[,\s]+", value) if v.strip()]
    return [str(v).strip().lstrip("#") for v in value]


@functools.lru_cache(maxsize=None)
def image_size(path: Path) -> tuple[int, int] | None:
    if Image is None or path.suffix.lower() == ".svg":
        return None
    try:
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def camera_name(stem: str) -> bool:
    """True for file names that say nothing about the picture (IMG_2244, UUID-style iCloud exports)."""
    return bool(re.match(r"^(IMG|DSC|PXL|Screenshot)[_ -]", stem, re.I)
                or re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}", stem, re.I))


@functools.lru_cache(maxsize=None)
def git_updated(path: Path) -> dt.date | None:
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%cs", "--", str(path)],
                             cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        return as_date(out) if out else None
    except Exception:
        return None


# --------------------------------------------------------------------------- model

@dataclass
class Page:
    src: Path
    rel: Path                    # relative to content/, e.g. projects/s2b.md
    meta: dict
    body: str
    url: str = ""
    html: str = ""
    toc: list = field(default_factory=list)
    has_math: bool = False

    @property
    def stem(self) -> str:
        return self.src.stem

    @property
    def is_index(self) -> bool:
        return self.src.stem.lower() == "index"

    @property
    def section(self) -> str:
        """Folder the page lives in ('' for top-level pages)."""
        return self.rel.parent.as_posix() if self.rel.parent != Path(".") else ""

    @property
    def title(self) -> str:
        if self.meta.get("title"):
            return str(self.meta["title"])
        if self.is_index and self.section:
            return self.rel.parent.name.replace("-", " ").title()
        return self.stem

    @property
    def date(self) -> dt.date | None:
        return as_date(self.meta.get("date"))

    @property
    def date_label(self) -> str:
        """The date as precisely as it was written: '2026', 'July 2026' or 'July 2026' for a full date."""
        raw, d = self.meta.get("date"), self.date
        if d is None:
            return ""
        if isinstance(raw, int) or (isinstance(raw, str) and re.fullmatch(r"\s*\d{4}\s*", raw)):
            return str(d.year)
        if isinstance(raw, str) and SEASON_RE.match(raw):
            return " ".join(raw.split()).title()  # "fall 2025" -> "Fall 2025"
        return d.strftime("%B %Y")

    @property
    def updated(self) -> dt.date | None:
        # When the note was last changed: `updated:` in frontmatter, else its last git commit.
        return as_date(self.meta.get("updated")) or git_updated(self.src)

    @property
    def tags(self) -> list[str]:
        return as_list(self.meta.get("tags"))

    @property
    def summary(self) -> str:
        return str(self.meta.get("summary") or self.meta.get("description") or "")

    @property
    def draft(self) -> bool:
        return bool(self.meta.get("draft")) or self.meta.get("publish") is False


def list_order(p: "Page"):
    """Newest first; among same-date notes, keep each role together (so they share an arrow line)."""
    return (p.meta.get("order", 999), -(p.date or dt.date.min).toordinal(), str(p.meta.get("role") or ""), p.title.lower())


class Site:
    def __init__(self, config: dict, drafts: bool = False):
        self.config = config
        self.base = "/" + config.get("base_path", "/").strip("/")
        self.base = "" if self.base == "/" else self.base
        self.pages: list[Page] = []
        self.files: dict[str, Path] = {}      # attachment name (lower) -> rel path
        self.by_name: dict[str, Page] = {}    # note name / path / alias (lower) -> page
        self.warnings: list[str] = []
        self._load(drafts)

    # ---- loading
    def _load(self, drafts: bool):
        for src in sorted(CONTENT.rglob("*")):
            rel = src.relative_to(CONTENT)
            if not src.is_file() or skipped(rel):
                continue
            if src.suffix.lower() == ".md":
                meta, body = split_frontmatter(src.read_text(encoding="utf-8"))
                page = Page(src, rel, meta, body)
                if page.draft and not drafts:
                    continue
                page.url = self.page_url(rel)
                if meta.get("date") is not None and page.date is None:
                    self.warnings.append(f"{rel}: couldn't read date {meta['date']!r} "
                                         "(use 2025, 2025-12, 2025-12-12 or Fall 2025)")
                self.pages.append(page)
            else:
                self.files.setdefault(src.name.lower(), rel)
                self.files[rel.as_posix().lower()] = rel
        for p in self.pages:
            keys = [p.stem, p.rel.with_suffix("").as_posix()] + as_list(p.meta.get("aliases"))
            if p.is_index and p.section:
                keys.append(p.rel.parent.name)
            for k in keys:
                self.by_name.setdefault(k.lower(), p)

    def page_url(self, rel: Path) -> str:
        parts = [slugify(x) for x in rel.with_suffix("").parts]
        if parts and parts[-1] == "index":
            parts = parts[:-1]
        return self.url("/" + "/".join(parts) + ("/" if parts else ""))

    def url(self, path: str) -> str:
        return self.base + path

    def file_url(self, rel: Path) -> str:
        return self.url("/" + quote(rel.as_posix()))

    # ---- lookups
    def resolve_page(self, target: str) -> Page | None:
        t = target.strip().removesuffix(".md").lower()
        return self.by_name.get(t) or self.by_name.get(t.split("/")[-1])

    def resolve_file(self, target: str) -> Path | None:
        t = target.strip().lower()
        return self.files.get(t) or self.files.get(t.split("/")[-1])

    def listing(self, section: str) -> list[Page]:
        items = [p for p in self.pages if p.section == section and not p.is_index]
        items.sort(key=list_order)
        return items

    def section_pages(self) -> list[Page]:
        return [p for p in self.pages if p.is_index and p.section]


# --------------------------------------------------------------------------- Obsidian → markdown

CODE_RE = re.compile(r"(^(```|~~~).*?^\2[ \t]*$|`[^`\n]+`)", re.M | re.S)
EMBED_RE = re.compile(r"!\[\[([^\]]+?)\]\]")
LINK_RE = re.compile(r"(?<!!)\[\[([^\]]+?)\]\]")
COMMENT_RE = re.compile(r"%%.*?%%", re.S)
CALLOUT_RE = re.compile(r"^\[!(\w[\w-]*)\]([+-]?)[ \t]*(.*)$")


def split_target(raw: str) -> tuple[str, str, str | None]:
    """'Note#Heading|Alias' -> ('Note', 'Heading', 'Alias'). Handles the escaped \\| used inside tables."""
    raw = raw.replace("\\|", "|")
    target, _, alias = raw.partition("|")
    target, _, heading = target.partition("#")
    return target.strip(), heading.strip(), (alias.strip() or None)


def extract_section(body: str, heading: str) -> str:
    lines, out, level = body.splitlines(), [], None
    for line in lines:
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if level is None:
            if m and slugify(m.group(2)) == slugify(heading):
                level = len(m.group(1))
                out.append(line)
        else:
            if m and len(m.group(1)) <= level:
                break
            out.append(line)
    return "\n".join(out)


class Converter:
    def __init__(self, site: Site):
        self.site = site

    def convert(self, page: Page, text: str, depth: int = 0) -> str:
        # Keep code blocks untouched while stripping comments and rewriting links.
        stash: list[str] = []

        def hide(m):
            stash.append(m.group(0))
            return f"\x00{len(stash) - 1}\x00"
        text = CODE_RE.sub(hide, text)
        text = COMMENT_RE.sub("", text)
        text = EMBED_RE.sub(lambda m: self.embed(page, m.group(1), depth), text)
        text = LINK_RE.sub(lambda m: self.link(page, m.group(1)), text)
        text = loosen_lists(text)
        text = self.callouts(text)
        return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], text)

    def link(self, page: Page, raw: str) -> str:
        target, heading, alias = split_target(raw)
        label = alias or (f"{target} › {heading}" if target and heading else target or heading)
        if not target:  # [[#Heading]] on the same page
            return f"[{label}](#{slugify(heading)})"
        dest = self.site.resolve_page(target)
        if dest:
            return f"[{label}]({dest.url}{'#' + slugify(heading) if heading else ''})"
        f = self.site.resolve_file(target)
        if f:
            return f"[{label}]({self.site.file_url(f)})"
        self.site.warnings.append(f"{page.rel}: link to missing note [[{target}]]")
        return f'<span class="broken-link" title="Not published yet">{html.escape(label)}</span>'

    def embed(self, page: Page, raw: str, depth: int) -> str:
        target, heading, opt = split_target(raw)
        f = self.site.resolve_file(target)
        if f:
            src, ext = self.site.file_url(f), f.suffix.lower()
            if opt and not re.fullmatch(r"\d+(x\d+)?", opt):
                alt = opt
            elif camera_name(f.stem):
                alt = f"Photo: {page.title}"
            else:
                alt = f.stem.replace("-", " ").replace("_", " ")
            alt = html.escape(alt)
            size = ""
            if opt and re.fullmatch(r"\d+(x\d+)?", opt):
                w, _, h = opt.partition("x")
                size = f' width="{w}"' + (f' height="{h}"' if h else "")
            if ext in IMAGE_EXT:
                dims = image_size(CONTENT / f)
                if dims and not size:
                    # --r (width / height) lets images on one line share a common height.
                    size = f' width="{dims[0]}" height="{dims[1]}" style="--r:{dims[0] / dims[1]:.4f}"'
                return f'<img src="{src}" alt="{alt}" loading="lazy"{size}>'
            if ext in VIDEO_EXT:
                return f'<video src="{src}" controls preload="metadata"{size}></video>'
            if ext in AUDIO_EXT:
                return f'<audio src="{src}" controls></audio>'
            if ext == ".pdf":
                return (f'<object class="pdf" data="{src}" type="application/pdf">'
                        f'<a href="{src}">Open {html.escape(f.name)}</a></object>')
            return f'<a href="{src}">{html.escape(f.name)}</a>'
        dest = self.site.resolve_page(target) if target else page
        if dest and depth < 2:
            body = extract_section(dest.body, heading) if heading else dest.body
            inner = self.convert(dest, body, depth + 1)
            link = f'<a class="embed-source" href="{dest.url}">{html.escape(dest.title)}</a>'
            return f'\n\n<div class="embed" markdown="1">\n\n{inner}\n\n{link}\n\n</div>\n\n'
        self.site.warnings.append(f"{page.rel}: embed of missing file ![[{target}]]")
        return f'<span class="broken-link">{html.escape(target)}</span>'

    def callouts(self, text: str) -> str:
        lines, out, i = text.split("\n"), [], 0
        while i < len(lines):
            line = lines[i]
            m = re.match(r"^>\s?(.*)$", line)
            head = CALLOUT_RE.match(m.group(1)) if m else None
            if not head:
                out.append(line)
                i += 1
                continue
            kind, fold, title = head.group(1).lower(), head.group(2), head.group(3)
            body = []
            i += 1
            while i < len(lines) and lines[i].startswith(">"):
                body.append(re.sub(r"^>\s?", "", lines[i]))
                i += 1
            inner = self.callouts(loosen_lists("\n".join(body)))  # nested callouts
            title_html = inline_md(title) if title else kind.replace("-", " ").capitalize()
            cls = f"callout callout-{html.escape(kind)}"
            if fold:
                out += [f'<details class="{cls}" markdown="1"{" open" if fold == "+" else ""}>',
                        f'<summary class="callout-title">{title_html}</summary>', "", inner, "", "</details>"]
            else:
                out += [f'<div class="{cls}" markdown="1">',
                        f'<p class="callout-title">{title_html}</p>', "", inner, "", "</div>"]
        return "\n".join(out)


LIST_ITEM_RE = re.compile(r"^\s*([-*+]|\d+[.)])\s")


def loosen_lists(text: str) -> str:
    """Obsidian starts a list right after a line of text; Python-Markdown needs a blank line first."""
    out = []
    for line in text.split("\n"):
        prev = out[-1] if out else ""
        if LIST_ITEM_RE.match(line) and prev.strip() and not LIST_ITEM_RE.match(prev) \
                and not prev.startswith((" ", "\t")) and not prev.lstrip().startswith(("<", "|", "\x00")):
            out.append("")
        out.append(line)
    return "\n".join(out)


def inline_md(text: str) -> str:
    rendered = markdown.markdown(text, extensions=["pymdownx.mark", "pymdownx.tilde"])
    return re.sub(r"^<p>(.*)</p>$", r"\1", rendered.strip(), flags=re.S)


def make_md(config: dict) -> markdown.Markdown:
    exts = ["extra", "toc", "sane_lists", "smarty", "pymdownx.highlight", "pymdownx.superfences",
            "pymdownx.tasklist", "pymdownx.mark", "pymdownx.tilde", "pymdownx.arithmatex",
            "pymdownx.magiclink"]
    if config.get("obsidian_line_breaks", True):
        exts.append("nl2br")
    return markdown.Markdown(extensions=exts, extension_configs={
        "toc": {"slugify": lambda value, separator: slugify(value, separator), "toc_depth": "2-3"},
        "pymdownx.highlight": {"use_pygments": True, "css_class": "highlight", "guess_lang": False},
        "pymdownx.tasklist": {"custom_checkbox": True},
        "pymdownx.arithmatex": {"generic": True},
    })


# --------------------------------------------------------------------------- navigation

def nav_tree(site: Site) -> list[dict]:
    """The sidebar's file tree: Home, then the `nav` entries from config.yml in order, then any other
    top-level notes and folders. Folders list their notes underneath."""
    def item(p: Page) -> dict:
        return {"title": p.meta.get("nav_title") or p.title, "url": p.url, "children": []}

    tree, seen = [], set()
    home = site.resolve_page("index")
    if home:
        tree.append({"title": "Home", "url": home.url, "children": []})
        seen.add(home.url)
    folders = sorted({p.section.split("/")[0] for p in site.pages if p.section})
    entries = [n["url"].strip("/") for n in site.config.get("nav", []) if n["url"].startswith("/")]
    entries += [f for f in folders if f not in entries]
    entries += sorted(p.rel.with_suffix("").as_posix() for p in site.pages if not p.section and not p.is_index)
    for key in entries:
        if key in folders:
            index = site.resolve_page(key + "/index")
            url = site.page_url(Path(key) / "index.md")
            if url in seen:
                continue
            seen.add(url)
            tree.append({"title": index.title if index else key.replace("-", " ").title(), "url": url,
                         "children": [item(p) for p in site.listing(key)]})
        else:
            page = site.resolve_page(key)
            if page and page.url not in seen:
                seen.add(page.url)
                tree.append(item(page))
    return tree


# --------------------------------------------------------------------------- build

def build(drafts: bool = False) -> Site:
    config = yaml.safe_load((ROOT / "config.yml").read_text(encoding="utf-8")) or {}
    site = Site(config, drafts)
    conv, md = Converter(site), make_md(config)

    for page in site.pages:
        md.reset()
        page.html = md.convert(conv.convert(page, page.body))
        page.has_math = 'class="arithmatex"' in page.html

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]),
                      trim_blocks=True, lstrip_blocks=True)
    env.filters["date"] = lambda d, fmt="%B %Y": d.strftime(fmt) if d else ""

    def file_url(name):
        f = site.resolve_file(str(name)) if name else None
        return site.file_url(f) if f else ""

    nav = [{"title": n["title"], "url": site.url(n["url"]) if n["url"].startswith("/") else n["url"]}
           for n in config.get("nav", [])]
    common = dict(site=config, nav=nav, tree=nav_tree(site), base=site.base, url=site.url, file_url=file_url,
                  build_date=dt.date.today())

    def render(template: str, page: Page, dest: Path, **ctx):
        section = site.resolve_page(page.section + "/index") if page.section and not page.is_index else None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(env.get_template(template).render(page=page, section_page=section, **common, **ctx),
                        encoding="utf-8")

    def out_path(url: str) -> Path:
        return OUT / url[len(site.base):].lstrip("/") / "index.html"

    for page in site.pages:
        if page.url == site.url("/"):
            featured = [p for p in site.pages if p.meta.get("featured")] or site.listing("projects")
            writing = [p for p in site.listing(config.get("feed_section", "writing")) if p.date][:5]
            render("home.html", page, out_path(page.url),
                   featured=sorted(featured, key=list_order), writing=writing)
        elif page.is_index and page.section:
            render("list.html", page, out_path(page.url), items=site.listing(page.section))
        else:
            render(page.meta.get("layout", "page") + ".html", page, out_path(page.url))

    # Folders without an index.md still get a listing page.
    covered = {p.section for p in site.section_pages()}
    for folder in sorted({p.section for p in site.pages if p.section} - covered):
        fake = Page(CONTENT / folder / "index.md", Path(folder) / "index.md", {}, "")
        fake.url = site.page_url(fake.rel)
        render("list.html", fake, out_path(fake.url), items=site.listing(folder))

    # Attachments, static assets, error page, code colours, sitemap, feed.
    for rel in set(site.files.values()):
        (OUT / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(CONTENT / rel, OUT / rel)
    shutil.copytree(STATIC, OUT / "static", dirs_exist_ok=True)
    render("404.html", Page(CONTENT / "404.md", Path("404.md"), {"title": "Page not found"}, ""), OUT / "404.html")
    (OUT / ".nojekyll").write_text("")
    css = HtmlFormatter(style=config.get("code_style", "default")).get_style_defs(".highlight")
    (OUT / "static" / "code.css").write_text(css + "\n", encoding="utf-8")
    write_sitemap(site)
    write_feed(site)

    for w in sorted(set(site.warnings)):
        print("warning:", w)
    print(f"Built {len(site.pages)} pages into {OUT.relative_to(ROOT)}/")
    return site


def absolute(site: Site, path: str) -> str:
    return site.config.get("site_url", "").rstrip("/") + path


def write_sitemap(site: Site):
    rows = []
    for p in site.pages:
        lastmod = f"<lastmod>{p.updated.isoformat()}</lastmod>" if p.updated else ""
        rows.append(f"<url><loc>{xml_escape(absolute(site, p.url))}</loc>{lastmod}</url>")
    (OUT / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(rows) + "\n</urlset>\n", encoding="utf-8")


def write_feed(site: Site):
    section = site.config.get("feed_section", "writing")
    items = [p for p in site.listing(section) if p.date][:20]
    if not items:
        return
    cfg = site.config
    entries = "".join(
        f"<item><title>{xml_escape(p.title)}</title><link>{xml_escape(absolute(site, p.url))}</link>"
        f"<guid>{xml_escape(absolute(site, p.url))}</guid>"
        f"<pubDate>{dt.datetime.combine(p.date, dt.time()).strftime('%a, %d %b %Y 00:00:00 +0000')}</pubDate>"
        f"<description>{xml_escape(p.summary)}</description></item>\n" for p in items)
    (OUT / "feed.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
        f"<title>{xml_escape(cfg.get('title', ''))}</title><link>{xml_escape(absolute(site, site.url('/')))}</link>"
        f"<description>{xml_escape(cfg.get('description', ''))}</description>\n{entries}</channel></rss>\n",
        encoding="utf-8")


# --------------------------------------------------------------------------- dev server

def snapshot() -> dict:
    watched = [CONTENT, TEMPLATES, STATIC, ROOT / "config.yml"]
    files = [p for w in watched for p in ([w] if w.is_file() else w.rglob("*")) if p.is_file()]
    return {str(p): p.stat().st_mtime for p in files if ".obsidian" not in p.parts}


def serve(port: int, drafts: bool):
    build(drafts)
    site_base = (yaml.safe_load((ROOT / "config.yml").read_text()) or {}).get("base_path", "/").strip("/")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path):
            if site_base and path.startswith("/" + site_base):
                path = path[len(site_base) + 1:] or "/"
            return super().translate_path(path)

        def send_error(self, code, message=None, explain=None):
            if code == 404 and (OUT / "404.html").exists():
                body = (OUT / "404.html").read_bytes()
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            else:
                super().send_error(code, message, explain)

        def log_message(self, *args):
            pass

    def watch():
        last = snapshot()
        while True:
            time.sleep(1)
            now = snapshot()
            if now != last:
                last = now
                try:
                    build(drafts)
                except Exception as e:  # keep serving while you fix the error
                    print("build failed:", e, file=sys.stderr)

    threading.Thread(target=watch, daemon=True).start()
    handler = functools.partial(Handler, directory=str(OUT))
    print(f"Serving at http://localhost:{port}/{site_base + '/' if site_base else ''}  (Ctrl+C to stop)")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serve", action="store_true", help="serve locally and rebuild on changes")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--drafts", action="store_true", help="include pages marked draft: true")
    args = ap.parse_args()
    serve(args.port, args.drafts) if args.serve else build(args.drafts)
