"""Check local URLs in rendered pages, including links added by Jinja templates."""

import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class Page(HTMLParser):
    def __init__(self, path: Path):
        super().__init__()
        self.ids: set[str] = set()
        self.links: set[str] = set()
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name == "id":
                self.ids.add(value)
            elif name in {"href", "src", "action", "poster"}:
                self.links.add(value or "")


def check(root: Path) -> None:
    home = root / "index.html"
    pending = {home}
    pages = {home: Page(home)}
    errors = []
    while pending:
        source = pending.pop()
        for link in sorted(pages[source].links):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            path = (source.parent / unquote(url.path)).resolve() if url.path else source
            if path.is_dir():
                path /= "index.html"
            if not link or not path.is_relative_to(root) or not path.is_file():
                errors.append(f"{source.relative_to(root)}: broken link {link!r}")
            elif path.suffix == ".html":
                if path not in pages:
                    pages[path] = Page(path)
                    pending.add(path)
                if url.fragment and unquote(url.fragment) not in pages[path].ids:
                    errors.append(f"{source.relative_to(root)}: missing anchor {link!r}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked local links across {len(pages)} pages.")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
