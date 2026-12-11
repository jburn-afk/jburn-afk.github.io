# Personal site

Written in Obsidian, built by `build.py`, hosted on GitHub Pages.

```
content/          ← your Obsidian vault (open this folder in Obsidian)
  index.md        ← home page
  cv.md
  projects/       ← one note per project; index.md is the intro text for /projects/
  writing/        ← dated posts; also feeds /feed.xml
  assets/         ← images and PDFs (Obsidian saves pasted images here)
  _templates/     ← Obsidian templates, never published
templates/        ← HTML layout (Jinja2)
static/style.css  ← all styling; colours and fonts are at the top
config.yml        ← site name, nav, footer links, URL
build.py          ← the build
```

## First-time setup

1. **Create the repo.** On GitHub, make a new public repository named exactly `USERNAME.github.io` (your username). Leave it empty.
2. **Fill in `config.yml`.** Replace every `USERNAME` and put in your real email. Add your photo (see below).
3. **Push:**
   ```sh
   cd site
   git init -b main
   git add .
   git commit -m "Initial site"
   git remote add origin https://github.com/USERNAME/USERNAME.github.io.git
   git push -u origin main
   ```
4. **Turn on Pages.** In the repo, go to **Settings → Pages**. Under **Build and deployment → Source**, choose **GitHub Actions**.
5. Open the **Actions** tab. After the "Deploy site" run finishes (about a minute), the site is live at `https://USERNAME.github.io`.

From then on, every push to `main` rebuilds and redeploys.

## Layout

A file-tree sidebar on the left and one narrow reading column with plenty of space, so a page with a few lines still looks finished.

- **Sidebar (left):** your name, then a file tree like Obsidian Publish's: Home, then the `nav` entries from `config.yml` in order, then any other top-level folders and notes. Folders list their notes (newest first) and can be opened and closed; the folder holding the current page starts open, and the current page is highlighted. Set `nav_title:` in a note's frontmatter for a shorter label. On phones the sidebar hides behind a Menu button in a bar at the top.
- **Home page:** your photo beside your name, the summary and text from `index.md`, and your contact links, followed by a list of projects (those with `featured: true`, or all of them if none are featured) and your five most recent dated posts in `writing/`.
- **Project and post pages:** title, a link back to the section, then a single muted line of details taken from `role`, `date`, `stack` and `links` if present.
- **Footer:** when the page was last edited, plus contact links.

### Your photo

Save it as `content/assets/me.jpg`, or use any file name and set `photo: your-file.jpg` in `content/index.md`. It's shown at 4:5 and cropped to fill, so a head-and-shoulders portrait works best. `photo_caption:` adds an optional caption underneath. Until a photo exists, the home page shows a dashed placeholder.

## Writing

Open `content/` as a vault in Obsidian (**Open folder as vault**). Write as usual; every note outside folders starting with `.` or `_` becomes a page.

Frontmatter fields the site uses (all optional):

```yaml
---
title: Page title          # defaults to the file name
summary: One sentence.     # shown under the title and in lists
date: 2026-03-14           # sorts lists; shows the year
featured: true             # projects shown on the home page
role: Research, CERLAB     # shown in the details line
stack: [C++, CMake]        # shown in the details line
links: { Code: https://..., Paper: https://... }
tags: [cad, geometry]
order: 1                   # force a position in lists (lower first)
aliases: [s2b]             # other names [[links]] can use
draft: true                # don't publish (also: publish: false)
---
```

Supported Obsidian syntax: `[[links]]`, `[[note#heading|alias]]`, `![[image.png]]`, `![[image.png|400]]`, `![[file.pdf]]`, `![[other note]]` and `![[note#heading]]` (embedded inline), callouts including foldable `> [!note]-`, `==highlight==`, `%%comments%%`, task lists, footnotes, tables, fenced code with highlighting, and `$math$` / `$$math$$` (KaTeX). Links to notes that aren't published render as plain text and print a warning during the build.

New project: in Obsidian, run **Templates: Insert template → project** on a new note in `projects/`. It starts as `draft: true`; remove that line to publish.

## Previewing locally

```sh
python -m pip install -r requirements.txt
python build.py --serve          # http://localhost:8000, rebuilds when you save
python build.py --serve --drafts # include draft pages
```

## Changing the look

- Colours, fonts, sidebar width and column width: the variables and the Frame section at the top of `static/style.css`. Everything uses fonts already on the visitor's computer, so nothing is downloaded.
- Page layout: `templates/base.html` (sidebar, phone menu bar and footer), `page.html` (articles), `list.html` (section pages), `home.html`, and `_index.html` (the project/post lists).

## Using a project repo instead

If the repo is named something else (for example `portfolio`), the site lives at `https://USERNAME.github.io/portfolio/`. Set `base_path: /portfolio/` in `config.yml`; everything else stays the same.

## Custom domain

Add a file `content/CNAME` containing just your domain (e.g. `jonathan.dev`), set `site_url` in `config.yml`, and follow GitHub's DNS instructions under **Settings → Pages → Custom domain**.
