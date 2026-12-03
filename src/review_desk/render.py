"""HTML for the index and packet pages. Everything from a manifest or draft is untrusted text:

- plain fields go through html.escape;
- markdown is GitHub-style (CommonMark plus tables, strikethrough and bare-URL links, via markdown-it-py), with raw
  HTML disabled, so tags render as text;
- href/src values survive only if they are http(s), mailto, fragment or scheme-less relative URLs (checked on the
  final, entity-decoded value markdown-it puts in the attribute);
- headings in a draft get an id "<item-id>/<slug>" (see heading_slug), built only from [a-z0-9-], so heading text can
  never reach an attribute. Item ids can't contain "/", so these never clash with a card's id or the page's own ids.
The server also sends a CSP that allows only its own script and stylesheet, as a second layer.
"""
from __future__ import annotations

import hashlib
import html
import os
import posixpath
import re
import subprocess
import unicodedata
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt

from . import assets
from .deps import needed_by
from .fsutil import read_regular
from .manifest import Item, Link, Packet
from .summary import waiting_for_reviewer

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):")
_SAFE_SCHEMES = {"http", "https", "mailto"}
_TAG_RE = re.compile(r"<[^>]*>")  # on md_inline's output only, where text is already escaped: what is left stays escaped


def _as_browser_sees_it(url: str) -> str:
    """Percent-decoded, with control characters and spaces dropped (browsers ignore them inside a scheme)."""
    return re.sub(r"[\x00-\x20\x7f]+", "", unquote(url or ""))


def safe_url(url: str) -> bool:
    """True for http(s), mailto, fragment and scheme-less relative URLs. Looking at the URL as a browser would
    (_as_browser_sees_it) means "java%09script:" is refused too."""
    cleaned = _as_browser_sees_it(url)
    m = _SCHEME_RE.match(cleaned)
    return m is None or m.group(1).lower() in _SAFE_SCHEMES


_DATA_IMG_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+\Z")
MAX_DATA_IMG = 1024 * 1024  # characters of an inline data: image


def _image_src(src: str, env) -> str | None:
    """The src to keep for an image, or None to drop it. A relative path (to the draft's own directory) becomes the
    packet's asset route when it is a name that route can serve; data: png/jpeg/webp up to MAX_DATA_IMG stay; http(s)
    stays (the CSP blocks loading it)."""
    if _DATA_IMG_RE.match(src) and len(src) <= MAX_DATA_IMG:
        return src
    if not safe_url(src):
        return None
    if _SCHEME_RE.match(_as_browser_sees_it(src)):
        return src
    pid = env.get("asset_pid") if isinstance(env, dict) else None
    if not pid or src.startswith(("/", "#")) or "?" in src or "#" in src or "\\" in src or "%" in src:
        return None
    rel = posixpath.normpath(posixpath.join(env.get("asset_dir", ""), src))
    if not assets.servable_rel(rel):
        return None
    return f"/p/{pid}/asset/{rel}"


def _url_filter(state) -> None:
    """Core rule, run last: drop any unsafe href/src (the link text or alt stays), and open web links in a new tab."""
    stack = list(state.tokens)
    while stack:
        tok = stack.pop()
        if tok.children:
            stack.extend(tok.children)
        if tok.type == "image":
            v = tok.attrGet("src")
            new = _image_src(str(v), state.env) if v is not None else None
            if new is None:
                tok.attrs.pop("src", None)
            else:
                if new.startswith("/p/") and "/asset/" in new:  # a packet image: show the inline copy, open the original
                    tok.attrSet("data-full", new)
                    new = new.replace("/asset/", "/thumb/", 1)
                tok.attrSet("src", new)
                tok.attrSet("loading", "lazy")
        for attr in ("href", "src"):
            if tok.type == "image":
                continue
            v = tok.attrGet(attr)
            if v is not None and not safe_url(str(v)):
                del tok.attrs[attr]
        if tok.type == "link_open" and str(tok.attrGet("href") or "").startswith(("http://", "https://")):
            tok.attrSet("rel", "noopener noreferrer")
            tok.attrSet("target", "_blank")


def heading_slug(text: str) -> str:
    """The slug part of a draft heading's id: accents dropped (NFKD, then ASCII only), lowercased, every run of other
    characters turned into one "-", trimmed of "-", at most 60 characters; "section" if nothing is left. Deliberately
    not manifest.slugify, which packet ids depend on."""
    ascii_ = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_).strip("-")[:60].strip("-")
    return slug or "section"


def _heading_ids(state) -> None:
    """Core rule: in a draft (env "heading_prefix" = the item id), give each heading the id "<item-id>/<slug>", with
    "-2", "-3", ... on repeats within the draft, and mark its close token for the permalink."""
    prefix = state.env.get("heading_prefix") if isinstance(state.env, dict) else None
    if not prefix:
        return
    used: set[str] = set()
    toks = state.tokens
    for i, tok in enumerate(toks):
        if tok.type != "heading_open":
            continue
        inline = toks[i + 1]
        text = "".join(c.content for c in inline.children or [] if c.type in ("text", "code_inline"))
        base = heading_slug(text)
        slug, n = base, 1
        while slug in used:
            n += 1
            slug = f"{base}-{n}"
        used.add(slug)
        hid = f"{prefix}/{slug}"
        tok.attrSet("id", hid)
        close = next(t for t in toks[i + 1:] if t.type == "heading_close")
        close.meta = {**(close.meta or {}), "anchor": hid}


def _heading_close(tokens, idx, options, env):
    hid = (tokens[idx].meta or {}).get("anchor")
    link = f'<a class="heading-link" href="#{e(hid)}" aria-label="Link to this section">#</a>' if hid else ""
    return link + _MD.renderer.renderToken(tokens, idx, options, env)


_MD = MarkdownIt("commonmark", {"html": False, "linkify": True}).enable(["table", "strikethrough", "linkify"])
_MD.validateLink = lambda url: True  # every URL is checked by _url_filter, which keeps the text of a refused link
_MD.core.ruler.push("url_filter", _url_filter)
_MD.core.ruler.push("heading_ids", _heading_ids)
_MD.renderer.rules["heading_close"] = _heading_close


def _table_rule(open_: bool):
    def rule(tokens, idx, options, env):
        tag = _MD.renderer.renderToken(tokens, idx, options, env)
        return '<div class="table-wrap">' + tag if open_ else tag + "</div>"
    return rule


# Each table sits in a wrapper that CSS lets break out of the centered column when it is wider than the column.
_MD.renderer.rules["table_open"] = _table_rule(True)
_MD.renderer.rules["table_close"] = _table_rule(False)


def md(text: str, heading_prefix: str | None = None, *, pid: str = "", rel_dir: str = "") -> str:
    """Markdown to HTML. heading_prefix (an item id) is given only for drafts: their headings then get ids. pid and
    rel_dir (the draft's directory inside the packet) let relative image links point at the asset route."""
    env: dict = {"heading_prefix": heading_prefix} if heading_prefix else {}
    if pid:
        env.update(asset_pid=pid, asset_dir=rel_dir)
    return _MD.render(text or "", env)


def md_inline(text: str) -> str:
    return _MD.renderInline(text or "").strip()


e = html.escape


def display_path(path) -> str:
    """A path for display: under the home directory it starts with "~", so a
    screenshot or screen share doesn't show the username."""
    p = Path(path)
    try:
        return "~/" + str(p.relative_to(Path.home()))
    except ValueError:
        return str(p)


def _links(links: list[Link]) -> str:
    return ", ".join(f'<a href="{e(l.url)}" rel="noopener noreferrer" target="_blank">{e(l.label)}</a>' for l in links)


def _git_sha() -> str:
    """Short sha of the review-desk checkout this code runs from, read once at startup; empty when it isn't one
    (an installed copy, or a package inside some other repository)."""
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists() or not (root / "bin" / "review-desk").is_file():
        return ""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5, check=True, env=env).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return out if re.fullmatch(r"[0-9a-f]{4,40}", out) else ""


GIT_SHA = _git_sha()


def _build_tag() -> str:
    return f'<span class="build" title="git commit this desk is running">{e(GIT_SHA)}</span>' if GIT_SHA else ""


def _shell(title: str, body: str, body_attrs: str = "") -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{e(title)} · review desk</title>
<link rel="stylesheet" href="/static/page.css">
</head>
<body{body_attrs}>
{body}
</body>
</html>
"""


COUNT_KEYS = ("approve", "revise", "drop", "pending")


def index_page(rows: list[dict]) -> str:
    """rows: dicts from summary.summarize_entry (id, path, title, counts, lastTouched, error)."""
    if rows:
        lis = []
        for r in rows:
            if r.get("error"):
                lis.append(f'<li class="packet broken"><div class="ptitle">{e(display_path(r["path"]))}</div>'
                           f'<p class="perror">{e(r["error"])}</p></li>')
                continue
            c = r["counts"]
            pills = "".join(f'<span class="pill {k}">{c[k]} {k}</span>' for k in COUNT_KEYS)
            if r.get("needsReaction"):
                pills += f'<span class="pill revise">{len(r["needsReaction"])} to re-action</span>'
            touched = e(r["lastTouched"] or "never")
            lis.append(f'''<li class="packet{'' if waiting_for_reviewer(r) else ' done'}">
  <a class="ptitle" href="/p/{e(r["id"])}/">{e(r["title"])}</a>
  <div class="pcounts"><strong>{c["total"]} items</strong> {pills}</div>
  <p class="pmeta"><code>{e(display_path(r["path"]))}</code> · last touched <time data-iso="{touched}">{touched}</time></p>
</li>''')
        listing = '<ul class="packets">' + "\n".join(lis) + "</ul>"
        n_done = sum(1 for r in rows if not r.get("error") and not waiting_for_reviewer(r))
        if n_done:
            listing = (f'<label class="done-toggle"><input type="checkbox" id="done-toggle"> '
                       f'Show packets with nothing pending ({n_done})</label>\n') + listing
    else:
        listing = '<p class="intro">No packets registered. Run <code>review-desk add &lt;dir&gt;</code>.</p>'
    body = f'''<main class="wrap">
  <h1>Review desk</h1>
  <p class="intro">Packets waiting for review. Decisions save beside each packet's <code>review.toml</code> as you click.</p>
  <div class="share" id="share" hidden></div>
  {listing}
</main>
<script src="/static/page.js"></script>'''
    return _shell("Review desk", body, ' data-page="index"')


def _item_refs(ids: list[str], titles: dict[str, str]) -> str:
    """Links to other cards, each followed by a slot that page.js fills with that item's current decision."""
    return ", ".join(f'<a href="#{e(i)}">{titles[i]}</a> <span class="dep-state" data-dep-state="{e(i)}"></span>'
                     for i in ids)


# Only on cards with dependencies: the "Waiting on" badge, the "needs re-action" box, and the inline confirm shown before
# deciding ahead of an open dependency. page.js fills them in.
DEP_STATUS = '''
  <p class="dep-badge" data-waiting hidden></p>
  <div class="reaction" data-reaction hidden>
    <p data-reaction-text></p>
    <button type="button" data-reconfirm></button>
  </div>'''
DEP_CONFIRM = '''
  <div class="dep-confirm" data-dep-confirm hidden>
    <p id="{sid}-dep-confirm" data-dep-confirm-text></p>
    <button type="button" data-dep-proceed aria-describedby="{sid}-dep-confirm"></button>
    <button type="button" data-dep-cancel>Cancel</button>
  </div>'''


def _card(n: int, item: Item, draft_html_: str, pid: str, titles: dict[str, str], needed: list[str]) -> str:
    sid = e(item.id)
    facts = [("Actioned", md_inline(item.actioned))] if item.actioned else []
    facts += [("Recommendation", md_inline(item.recommendation))] if item.recommendation else []
    facts += [(e(k), md_inline(v)) for k, v in item.facts.items()]
    if item.depends_on:
        facts.append(("Depends on", _item_refs(item.depends_on, titles)))
    if needed:
        facts.append(("Needed by", _item_refs(needed, titles)))
    if item.links:
        facts.append(("Links", _links(item.links)))
    if item.file:
        suffix = Path(item.file).suffix.lower()
        raw_ext = suffix if suffix in (".md", ".markdown") else ""  # a .md URL is what markdown viewer extensions key on
        facts.append(("Draft", f'<code>{e(item.file)}</code> · <a href="/p/{e(pid)}/raw/{sid}{raw_ext}">raw</a>'))
    dl = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in facts)
    deps = f' data-depends-on="{e(" ".join(item.depends_on))}"' if item.depends_on else ""
    status = DEP_STATUS if item.depends_on else ""
    confirm = DEP_CONFIRM.format(sid=sid) if item.depends_on else ""
    return f'''
<article class="card" data-id="{sid}" id="{sid}"{deps}{' data-actioned="1"' if item.actioned else ''} data-draft-version="{draft_version(draft_html_)}">
  <header class="card-head">
    <span class="num">{n}</span>
    <div class="head-text">
      <h2>{md_inline(item.title)}</h2>
      <p class="kind">{md_inline(item.kind)}</p>
    </div>
    <span class="status" data-status>Not reviewed</span>
  </header>
  <dl class="facts">{dl}</dl>{status}
  <div class="note-slot"><div class="note-box">
    <div class="decide" role="group" aria-label="Decision for item {n}">
      <button type="button" data-decision="approve">Approve</button>
      <button type="button" data-decision="revise">Revise</button>
      <button type="button" data-decision="drop">Drop</button>
      <button type="button" data-decision="" class="clear">Clear</button>
    </div>{confirm}
    <label class="note-label" for="{sid}-note">Notes for the agent</label>
    <textarea id="{sid}-note" data-note rows="2" placeholder="What to change, who to ask, anything else"></textarea>
    <p class="saved" data-saved aria-live="polite"></p>
  </div></div>
  <details class="earlier" data-earlier hidden><summary>Earlier notes (<span data-earlier-count>0</span>)</summary><ol data-earlier-list></ol></details>
  <p class="saved" data-draft-updated aria-live="polite"></p>
  <div class="changed" data-changed hidden>
    <button type="button" class="changed-btn" data-changed-text aria-describedby="{sid}-changes"></button>
    <div class="change-tip" id="{sid}-changes" role="tooltip"><ul data-changed-list tabindex="0" aria-label="Changes to this item, newest first"></ul></div>
  </div>
  <details class="draft"><summary>Read the draft</summary><div class="draft-body">{draft_html_}</div></details>
</article>'''


def draft_html(packet: Packet, item: Item, pid: str = "") -> str:
    p = packet.file_path(item)
    if p is None:
        return "<p>No draft file.</p>"
    if not p.is_file():
        return f'<p class="perror">Draft file not found: <code>{e(item.file)}</code></p>'
    try:
        text = read_regular(p).decode("utf-8", errors="replace")
    except OSError:  # became a FIFO or vanished since the check
        return f'<p class="perror">Draft file not found: <code>{e(item.file)}</code></p>'
    if p.suffix.lower() == ".txt":
        return f"<pre>{e(text)}</pre>"
    rel_dir = posixpath.dirname(item.file.replace("\\", "/"))
    return md(text, heading_prefix=item.id, pid=pid, rel_dir=rel_dir)


HELP_DIALOG = """<dialog id="help-dialog" class="help" aria-labelledby="help-title">
  <h2 id="help-title">How this works</h2>
  <p>An agent drafted these items and is waiting on you. Decide each one; nothing is sent or acted on until you approve it.</p>
  <dl>
    <dt>Approve</dt><dd>The draft is good as written. The agent may use it.</dd>
    <dt>Revise</dt><dd>Close, but change it. Say what in <em>Notes for the agent</em>. The agent edits the draft file and
      tells you which items changed. The new text appears here on its own within a few seconds, without disturbing
      your notes or the drafts you have open. The item stays on Revise until you decide again, or the agent has revised it and sends it back to Not reviewed. Once the agent has revised, your note is cleared and kept
      under <em>Earlier notes</em> on the card.</dd>
    <dt>Drop</dt><dd>Don't use it.</dd>
    <dt>Clear</dt><dd>Back to not reviewed.</dd>
  </dl>
  <p>Some items build on others (<em>Depends on</em> on the card). Deciding one before everything it depends on is
    approved asks you first and is saved as decided out of order. When such an item is then approved, that is what you
    assumed: nothing to do. If instead it is marked for revision, dropped or cleared (or an item you decided after
    approving it stops being approved), the card says <em>needs re-action</em>: your decision is kept but unconfirmed,
    and the agent treats it as pending until you confirm it or decide again. The flag goes away by itself if that item
    is approved again.</p>
  <p>Notes save as you type. Decisions save as you click, to <code>review-decisions.json</code> beside the packet's
    <code>review.toml</code>. The agent reads them with <code>review-desk status</code> the next time it checks, so
    tell it to look once you're done. The page only talks to this machine.</p>
  <form method="dialog"><button id="help-close" type="submit">Close</button></form>
</dialog>"""


def draft_version(rendered: str) -> str:
    """A short fingerprint of a rendered draft; the page compares it to see whether an agent changed the draft."""
    return hashlib.sha1(rendered.encode("utf-8")).hexdigest()[:12]


def layout_version(pid: str, packet: Packet) -> str:
    """Fingerprint of everything on the packet page except the draft bodies (those are swapped in place)."""
    return draft_version(_packet_html(pid, packet, False, ""))


def packet_page(pid: str, packet: Packet) -> str:
    return _packet_html(pid, packet, True, layout_version(pid, packet))


def _packet_html(pid: str, packet: Packet, drafts: bool, layout: str) -> str:
    n = len(packet.items)
    titles = {it.id: _TAG_RE.sub("", md_inline(it.title)) for it in packet.items}  # plain text: links can't nest
    needed = needed_by(packet.dependencies())
    cards = "\n".join(_card(i, it, draft_html(packet, it, pid) if drafts else "", pid, titles, needed[it.id])
                      for i, it in enumerate(packet.items, 1))
    links = f'<p class="plinks">{_links(packet.links)}</p>' if packet.links else ""
    body = f'''<div class="offline" role="alert" id="offline" hidden>
  <strong>Not connected to the review desk: not saving.</strong>
  Clicks and notes on this page won't be kept until it reconnects. Start the desk with <code>review-desk serve</code>
  (or <code>review-desk open</code>); this page reconnects on its own.
</div>
<div class="notice" id="layout-changed" role="status" hidden>
  The packet's manifest changed (a title, fact or intro was edited, or an item removed). <a href="">Reload</a> to see it; your notes are already saved.
</div>
<div class="bar" id="bar">
  <a class="back" href="/">← All packets</a>
  <strong>{n} items</strong>
  <span class="pill approve" id="n-approve">0 approved</span>
  <span class="pill revise" id="n-revise">0 to revise</span>
  <span class="pill drop" id="n-drop">0 dropped</span>
  <span class="pill" id="n-open">{n} not reviewed</span>
  <span class="pill revise" id="n-reaction" hidden>0 to re-action</span>
  <label class="wrap-toggle"><input type="checkbox" id="wrap-toggle"> Wrap long lines</label>
  <label class="wrap-toggle"><input type="checkbox" id="hide-reviewed-toggle"> <span id="hide-reviewed-label">Hide reviewed</span></label>
  <span class="share" id="share" hidden></span>
  <button type="button" id="help-toggle" class="help-toggle" aria-haspopup="dialog" aria-controls="help-dialog" aria-expanded="false">How this works</button>
  <span class="conn" id="conn">Connecting…</span>
  {_build_tag()}
</div>
{HELP_DIALOG}
<main class="wrap">
  <h1>{e(packet.title)}</h1>
  <section class="intro">{md(packet.intro, pid=pid)}{links}
    <p>Decisions and notes save to <code>{e(display_path(packet.dir / "review-decisions.json"))}</code> as you go.</p>
  </section>
  {cards}
  <section class="evidence">{md(packet.appendix, pid=pid) if packet.appendix else ""}</section>
</main>
<script src="/static/page.js"></script>'''
    return _shell(packet.title, body, f' data-page="packet" data-pid="{e(pid)}" data-layout-version="{e(layout)}"')


def error_page(title: str, message: str) -> str:
    return _shell(title, f'<main class="wrap"><p><a href="/">← All packets</a></p><h1>{e(title)}</h1>'
                         f'<p class="perror">{e(message)}</p></main>')
