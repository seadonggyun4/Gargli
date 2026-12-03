"""Discover the initial visual contract from an operator-selected static HTML prototype."""
import hashlib
import posixpath
from html.parser import HTMLParser
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .browser import _open_input

# Only explicit shell landmarks. In particular an unlabelled aside is not a
# right-hand menu; it could be a left navigation or an explanatory note.
SHELL = {
    "topbar": ("상단 바", ["topbar", "top bar", "상단바", "상단 메뉴바"],
               'body > header, body > .top, [role="banner"], [data-design-region="topbar"], .topbar, .top-bar'),
    "right-menu": ("우측 메뉴", ["오른쪽 메뉴", "right menu", "right sidebar"],
                   '[data-design-region="right-menu"], .right-menu, nav[aria-label="우측 메뉴"]'),
}


class Landmarks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.regions = set()
        self.links = set()
        self.parents = []

    def handle_starttag(self, tag, pairs):
        attrs = dict(pairs)
        classes = set((attrs.get("class") or "").split())
        if tag == "a" and isinstance(attrs.get("href"), str):
            self.links.add(attrs["href"])
        if (tag == "header" and self.parents[-1:] == ["body"] or attrs.get("role") == "banner"
                or classes & {"topbar", "top-bar"} or attrs.get("data-design-region") == "topbar"):
            self.regions.add("topbar")
        if (attrs.get("data-design-region") == "right-menu" or "right-menu" in classes
                or tag == "nav" and attrs.get("aria-label") == "우측 메뉴"):
            self.regions.add("right-menu")
        if tag not in {"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}:
            self.parents.append(tag)

    def handle_endtag(self, tag):
        if tag in self.parents:
            del self.parents[len(self.parents) - 1 - self.parents[::-1].index(tag):]


def _login_links(route, links, login_pages):
    """Mask only links whose original destination is an explicitly omitted page."""
    selectors = []
    for href in sorted(links):
        url = urlsplit(href)
        if url.scheme or url.netloc or not url.path or len(href) > 240:
            continue
        destination = unquote(url.path)
        local = (destination.lstrip("/") if destination.startswith("/")
                 else posixpath.join(posixpath.dirname(route), destination))
        if unicodedata.normalize("NFC", posixpath.normpath(local)) not in login_pages:
            continue
        # Encode the complete attribute as CSS escapes to preserve literal paths.
        selectors.append('a[href="' + ''.join(chr(92) + format(ord(c), 'x') + ' ' for c in href) + '"]')
    if len(selectors) > 64:
        raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: too many distinct links to an excluded route")
    return selectors


def discover_manifest(root, selection):
    """Pair relative routes and inventory every page independently of checklist.items."""
    root = Path(root)
    reference = root / selection["reference_root"]
    product = Path(selection["target_root"])
    if reference.resolve(strict=True) != reference or not reference.is_dir():
        raise ValueError("DESIGN_REFERENCE_REQUIRED: select an unlinked HTML reference directory")
    pages = []
    for path in sorted(reference.rglob("*")):
        if any(part in {".git", ".gargli", ".golem", "node_modules"} for part in path.relative_to(reference).parts):
            raise ValueError("Select a clean prototype directory containing only design inputs")
        if path.is_symlink():
            raise ValueError("Linked paths in the selected design are unsupported")
        if path.is_file() and path.suffix.casefold() in {".htm", ".html"}:
            pages.append(path)
        if len(pages) > 64:
            raise ValueError("Select a reviewed design manifest for more than 64 pages")
    if not pages:
        raise ValueError("DESIGN_REFERENCE_REQUIRED: selected directory has no HTML pages")
    present = set()
    cases = []
    page_links = {}
    login_pages = set()
    for path in pages:
        rel = path.relative_to(reference)
        route = path.relative_to(root).as_posix()
        with _open_input(root, route) as reader:
            data = reader.read(2 * 1024**2 + 1)
        if len(data) > 2 * 1024**2:
            raise ValueError("HTML reference exceeds the 2 MiB discovery limit")
        landmarks = Landmarks()
        landmarks.feed(data.decode("utf-8-sig"))
        login = re.fullmatch(r"(?:login|log[-_ ]in|sign[-_ ]?in|로그인)", unicodedata.normalize("NFC",path.stem), re.I)
        page_links[route] = (rel.as_posix(), landmarks.links)
        if login:
            login_pages.add(unicodedata.normalize("NFC", rel.as_posix()))
        region = "login-page" if login else "content"
        present.add(region)
        slug = hashlib.sha256(rel.as_posix().encode()).hexdigest()[:16]
        for view, width, height in (("desktop",1280,800), ("mobile",390,844)):
            def add(name, selector):
                cases.append({"id":f"{slug}-{view}-{name}", "region":name, "reference":route,
                              "target":(product / rel).as_posix(), "reference_selector":selector,
                              "target_selector":selector, "screen":str(rel), "state":"initial",
                              "viewport":{"width":width, "height":height}})
            add(region, "body")
            if not login:
                for name in sorted(landmarks.regions):
                    present.add(name)
                    add(name, SHELL[name][2])
    regions = [{"id":name,"label":label,"aliases":aliases,"present":name in present}
               for name,label,aliases in (("content","본문",["content","body"]),
                                           ("login-page","로그인 페이지",["login page","로그인 화면"]))]
    for name,(label,aliases,selector) in SHELL.items():
        region = {"id": name, "label": label, "aliases": aliases,
                  "reference_selector": selector, "target_selector": selector}
        if name not in present:
            region["presence"] = "runtime"
        regions.append(region)
    linked = {route: _login_links(local, links, login_pages) for route, (local, links) in page_links.items()}
    return {"regions":regions, "cases":cases}, linked


def needs_sources(config, checklist):
    """Explicit design intent cannot silently become a functional-only contract."""
    if config.get("project_scope") == "api-only":
        if re.search(r"시안대로\s*구현|(?:build|implement) (?:the|this) (?:UI|design|mockup)\b", checklist["request"], re.I):
            raise ValueError("DESIGN_SCOPE_REVIEW_REQUIRED: the UI request conflicts with the selected API-only project")
        return False
    if config.get("project_scope") in ("ui", "mixed"):
        return True
    ui_scope = " ".join(checklist["include"])
    if re.search(r"프[론런]트[ -]?엔드|퍼블리싱|화면\s*(?:디자인|배치|설계|구현)|\bfront[ -]?end\b|\bui(?:/ux)?\b", ui_scope, re.I):
        return True
    # Even if the caller says only "functionality", a specifically designated
    # template directory in the trusted baseline is an independent scope signal.
    source_names = {"template", "templates", "mockup", "mockups", "prototype", "wireframes", "ui-spec",
                    "시안", "목업", "화면명세"}
    if any(Path(name).suffix.lower() in (".html", ".htm") or Path(name).name.casefold() in source_names
           for name in config["baseline"]):
        return True
    intent = " ".join([checklist["request"], *checklist["include"]])
    return bool(re.search(r"시안|목업|퍼블리싱|화면\s*명세|\bmock[ -]?up\b|\bdesign (?:reference|brief|spec|prototype)\b|\b(?:match|implement) the design\b", intent, re.I))
