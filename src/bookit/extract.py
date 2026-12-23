"""Stage 2: pull the article body and its metadata out of the page.

Pages that mark their body with <article> or <main> are walked directly, which
keeps callouts, tables and code viewers intact. Other pages go through
trafilatura's boilerplate removal. Either way the result is a list of typed
blocks (headings, paragraphs, lists, tables, code, images), and metadata comes
from trafilatura's reading of JSON-LD, OpenGraph and meta tags.
"""

from __future__ import annotations

import re

import trafilatura
from lxml import etree
from lxml import html as lxml_html

from .models import Block, Extracted, Metadata

_WS = re.compile(r"\s+")


def _text(el: etree._Element) -> str:
    return _WS.sub(" ", "".join(el.itertext())).strip()


def _captions(page_html: str) -> dict[str, str]:
    """Map image src to its <figcaption>, when the image sits in a <figure>."""
    try:
        tree = lxml_html.fromstring(page_html)
    except (etree.ParserError, ValueError):
        return {}
    found: dict[str, str] = {}
    for fig in tree.iter("figure"):
        cap = fig.find(".//figcaption")
        if cap is None:
            continue
        for img in fig.iter("img"):
            src = img.get("src")
            if src:
                found[src] = _text(cap)
    return found


_INLINE = ("strong", "em", "b", "i", "u", "span", "a", "abbr", "mark", "small", "sup", "sub", "kbd", "var", "samp", "time", "q", "cite", "dfn")
_DROP_XPATH = (
    "//script | //style | //noscript | //template | //svg | //button | //input | //select | //textarea | //form"
    " | //*[@hidden] | //*[@aria-hidden='true'] | //*[@role='tooltip']"
    " | //*[contains(translate(@style, ' ', ''), 'display:none')]"
    # user-select:none marks decoration such as code line numbers and prompts.
    " | //*[contains(concat(' ', normalize-space(@class), ' '), ' select-none ')]"
)


_CONTROLS = "self::button or self::input or self::select or self::textarea or @role='button' or @role='slider'"
_STEP_COUNTER = re.compile(r"^\s*(\d+)\s*(?:/|of)\s*(\d+)\s*$")
_STEP_BUTTON = re.compile(r"\b(next|prev|previous|play|step)\b", re.I)


def _is_code_viewer(el: etree._Element) -> bool:
    """Copy buttons and language tabs on a code block are not a widget."""
    return any(a.tag == "figure" and a.find(".//pre") is not None for a in el.iterancestors())


def _mark_widgets(tree: etree._Element) -> None:
    """Tag interactive widgets so the rewrite can turn them into a spoken walkthrough.

    A widget is the block that holds a control and sits directly in the
    article's flow (its parent also holds paragraphs or headings). Without the
    tag, a widget's labels ("node-1", "Click a pod to delete it") reach the
    rewrite as if they were the author's prose.
    """
    roots: list[etree._Element] = []
    for control in tree.xpath(f"//body//*[{_CONTROLS}]"):
        if _is_code_viewer(control):
            continue
        root = control
        for anc in control.iterancestors():
            if anc.tag in ("article", "main", "body"):
                break
            parent = anc.getparent()
            # The article's flow: a container holding several paragraphs. A
            # widget's own caption <p> must not end the climb early.
            if parent is not None and sum(c.tag == "p" for c in parent) >= 2:
                root = anc
                break
        else:
            continue
        if root is control or any(root is r for r in roots):
            continue
        if root.tag in ("p", "header", "nav", "footer") or root.xpath(".//h1 | .//h2"):
            continue  # "copy link" buttons next to a section heading, page chrome
        if len(_WS.sub(" ", root.text_content()).split()) < 8:
            continue
        roots.append(root)
    for root in roots:
        root.set("data-bookit-widget", "1")
        buttons = " ".join((b.get("title") or "") + " " + b.text_content() for b in root.xpath(".//button"))
        if _STEP_BUTTON.search(buttons):
            for leaf in root.iter():
                # Comments don't count as children: React writes "1<!-- --> / <!-- -->8".
                if not isinstance(leaf.tag, str) or any(isinstance(c.tag, str) for c in leaf):
                    continue
                m = _STEP_COUNTER.match("".join(leaf.itertext()))
                if m and 0 < int(m.group(1)) < int(m.group(2)) <= 50:
                    root.set("data-bookit-step", m.group(1))
                    root.set("data-bookit-steps", m.group(2))
                    leaf.drop_tree()  # the counter itself is not content
                    break


def _preclean(page_html: str) -> str:
    """Remove hidden and interactive elements and flatten inline formatting.

    Sites hide glossary tooltips and widget state in the markup; read as text
    they land mid-sentence. Inline tags such as <strong> and <code> also make
    trafilatura split a sentence into fragments and drop the spaces between
    them, so they are flattened to plain text first. <code> inside <pre> stays.
    """
    try:
        tree = lxml_html.fromstring(page_html)
    except (etree.ParserError, ValueError):
        return page_html
    _mark_widgets(tree)
    for el in tree.xpath(_DROP_XPATH):
        parent = el.getparent()
        if parent is not None:
            el.drop_tree()
    # Code viewers often put each line of a <pre> in its own <div>.
    for line in tree.xpath("//pre//div"):
        line.tail = "\n" + (line.tail or "")
    # An inline tag styled as a block (a label above a callout) still breaks
    # the line on screen, so keep a break between its words and the next.
    for el in tree.xpath("//*[contains(concat(' ', normalize-space(@class), ' '), ' block ')]"):
        if el.tag in _INLINE:
            el.tail = ". " + (el.tail or "")
    for code in tree.xpath("//code[not(ancestor::pre)]"):
        code.drop_tag()
    etree.strip_tags(tree, *_INLINE)
    return lxml_html.tostring(tree, encoding="unicode")


# --- structural walk ------------------------------------------------------------
#
# Used when the page marks its body with <article> or <main>. Walking the DOM
# keeps callout boxes, tables and code viewers that trafilatura's scoring drops
# or fragments; trafilatura remains the fallback for pages without such markup.

_SKIP = {"nav", "header", "footer", "script", "style", "noscript", "head"}
_HEADINGS = {f"h{i}": i for i in range(1, 7)}


def _clean_text(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _code_language(el: etree._Element) -> str | None:
    for node in [el, *el.iter("code")]:
        for cls in (node.get("class") or "").split():
            if cls.startswith("language-") or cls.startswith("lang-"):
                return cls.split("-", 1)[1]
    return None


class _Walker:
    def __init__(self, captions: dict[str, str]):
        self.blocks: list[Block] = []
        self.captions = captions
        self.buffer: list[str] = []

    def flush(self) -> None:
        text = _clean_text(" ".join(self.buffer))
        self.buffer = []
        if sum(ch.isalnum() for ch in text) >= 2:  # skip icons and stray punctuation
            self.blocks.append(Block(kind="paragraph", text=text))

    def widget(self, el: etree._Element) -> None:
        """One interactive block for the widget's text; its code stays a code block."""
        inner = _Walker(self.captions)
        el.attrib.pop("data-bookit-widget")
        inner.walk(el)
        inner.flush()
        items: list[str] = []
        code: list[Block] = []
        for b in inner.blocks:
            if b.kind == "code":
                code.append(b)
            elif b.kind == "list":
                items.extend(b.items)
            elif b.kind == "table":
                items.extend(" | ".join(r) for r in b.rows)
            elif b.text:
                items.append(b.text)
        step, steps = el.get("data-bookit-step"), el.get("data-bookit-steps")
        if items or code:
            self.blocks.append(
                Block(kind="interactive", items=items, step=int(step) if step else None,
                      steps=int(steps) if steps else None)
            )
            self.blocks.extend(code)

    def walk(self, el: etree._Element) -> None:
        if not isinstance(el.tag, str):  # comments, processing instructions
            return
        tag = el.tag.lower()
        if tag in _SKIP:
            return
        if el.get("data-bookit-widget"):
            self.flush()
            self.widget(el)
            return
        if tag in _HEADINGS or el.get("role") == "heading":
            self.flush()
            level = _HEADINGS.get(tag) or int(el.get("aria-level") or 4)
            text = _clean_text(el.text_content())
            if text:
                self.blocks.append(Block(kind="heading", text=text, level=level))
            return
        if tag == "p":
            self.flush()
            self.buffer.append(el.text_content())
            self.flush()
            return
        if tag == "pre":
            self.flush()
            text = el.text_content().strip("\n")
            if text.strip():
                self.blocks.append(Block(kind="code", text=text, language=_code_language(el)))
            return
        if tag in ("ul", "ol"):
            self.flush()
            items = [_clean_text(li.text_content()) for li in el.iterchildren("li")]
            items = [i for i in items if i]
            if items:
                self.blocks.append(Block(kind="list", items=items))
            return
        if tag == "table":
            self.flush()
            rows = [[_clean_text(c.text_content()) for c in tr.iterchildren("th", "td")] for tr in el.iter("tr")]
            rows = [r for r in rows if any(r)]
            if rows:
                self.blocks.append(Block(kind="table", rows=rows))
            return
        if tag == "blockquote":
            self.flush()
            text = _clean_text(el.text_content())
            if text:
                self.blocks.append(Block(kind="quote", text=text))
            return
        if tag == "img":
            self.flush()
            src = el.get("src") or el.get("data-src")
            if src:
                self.blocks.append(
                    Block(kind="image", src=src, alt=el.get("alt") or None, caption=self.captions.get(src))
                )
            return
        if tag == "figcaption":
            return  # read through self.captions
        if tag == "br":
            self.buffer.append(" ")
            self.buffer.append(el.tail or "")
            return
        # A container: inline text between block children becomes paragraphs.
        if el.text:
            self.buffer.append(el.text)
        for child in el:
            self.walk(child)
            if child.tail:
                self.buffer.append(child.tail)
        if tag in ("div", "section", "aside", "li", "dd", "dt", "figure", "details", "summary", "article", "main"):
            self.flush()


def _body_root(tree: etree._Element) -> etree._Element | None:
    for xpath in ("//article", "//main", "//*[@role='main']"):
        found = tree.xpath(xpath)
        if len(found) == 1 and len(found[0].text_content().split()) >= 300:
            return found[0]
    return None


def _walk_blocks(clean_html: str, captions: dict[str, str]) -> list[Block] | None:
    try:
        tree = lxml_html.fromstring(clean_html)
    except (etree.ParserError, ValueError):
        return None
    root = _body_root(tree)
    if root is None:
        return None
    w = _Walker(captions)
    w.walk(root)
    w.flush()
    return w.blocks


def _block(el: etree._Element, captions: dict[str, str]) -> Block | None:
    tag = el.tag
    if tag == "head":
        rend = el.get("rend", "h2")
        level = int(rend[1]) if len(rend) == 2 and rend[1].isdigit() else 2
        text = _text(el)
        return Block(kind="heading", text=text, level=level) if text else None
    if tag == "p":
        text = _text(el)
        return Block(kind="paragraph", text=text) if text else None
    if tag == "list":
        items = [_text(item) for item in el.iterchildren("item")]
        items = [i for i in items if i]
        return Block(kind="list", items=items) if items else None
    if tag == "quote":
        text = _text(el)
        return Block(kind="quote", text=text) if text else None
    if tag == "code":
        text = "".join(el.itertext()).strip("\n")
        return Block(kind="code", text=text, language=el.get("rend")) if text.strip() else None
    if tag == "table":
        rows = [[_text(c) for c in row.iterchildren("cell")] for row in el.iter("row")]
        rows = [r for r in rows if any(r)]
        return Block(kind="table", rows=rows) if rows else None
    if tag == "graphic":
        src = el.get("src")
        if not src:
            return None
        return Block(
            kind="image",
            src=src,
            alt=el.get("alt") or None,
            caption=captions.get(src) or el.get("title") or None,
        )
    return None


def extract(page_html: str, url: str) -> Extracted:
    clean = _preclean(page_html)
    captions = _captions(page_html)
    meta = trafilatura.extract_metadata(page_html, default_url=url)
    walked = _walk_blocks(clean, captions)
    if walked:
        metadata = _metadata(meta, None, url)
        return Extracted(metadata=metadata, blocks=_drop_title(walked, metadata))
    return _extract_trafilatura(clean, url, meta, captions)


def _metadata(meta, doc, url: str) -> Metadata:
    def pick(attr: str, xml_attr: str) -> str:
        value = getattr(meta, attr, None) if meta else None
        if not value and doc is not None:
            value = doc.get(xml_attr)
        return value or ""

    return Metadata(
        url=url,
        title=pick("title", "title"),
        author=pick("author", "author"),
        date=pick("date", "date"),
        site_name=pick("sitename", "sitename") or (doc.get("hostname") if doc is not None else "") or "",
        description=pick("description", "description"),
        image=pick("image", "image"),
    )


def _drop_title(blocks: list[Block], metadata: Metadata) -> list[Block]:
    """A leading H1 that repeats the title would be read twice."""
    if blocks and blocks[0].kind == "heading" and blocks[0].level == 1:
        t, h = metadata.title.strip().lower(), blocks[0].text.strip().lower()
        if h and (h == t or t.startswith(h)):
            return blocks[1:]
    return blocks


def _extract_trafilatura(clean: str, url: str, meta, captions: dict[str, str]) -> Extracted:
    xml = trafilatura.extract(
        clean,
        url=url,
        output_format="xml",
        include_images=True,
        include_tables=True,
        include_formatting=True,
        include_links=False,
        include_comments=False,
        with_metadata=True,
        favor_recall=True,
    )
    if not xml:
        raise ValueError("no article text found on the page")
    doc = etree.fromstring(xml.encode())
    metadata = _metadata(meta, doc, url)
    main = doc.find("main")
    blocks: list[Block] = []
    for el in main.iter() if main is not None else []:
        if el.tag in ("head", "p", "list", "quote", "code", "table", "graphic"):
            # Only take top-level structural elements; a <p> inside a <list>
            # item or a <quote> is covered by its parent.
            parent = el.getparent()
            if parent is not None and parent.tag in ("item", "quote", "cell", "list", "table", "row"):
                continue
            block = _block(el, captions)
            if block is not None:
                blocks.append(block)

    return Extracted(metadata=metadata, blocks=_drop_title(blocks, metadata))
