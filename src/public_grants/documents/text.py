import re
from html.parser import HTMLParser


class _HTMLToMarkdown(HTMLParser):
    """Conversión acotada de HTML descriptivo a Markdown conservando bloques."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self.inline = []
        self.prefix = ""
        self.list_stack = []
        self.links = []
        self.table_rows = []
        self.row = None
        self.cell = None
        self.header_row = False
        self.ignored_tags = 0

    def _blank(self):
        if self.lines and self.lines[-1] != "":
            self.lines.append("")

    def _text(self):
        return "".join(self.inline).strip()

    def _flush(self):
        value = re.sub(r"[\t\r\f\v \xa0]+", " ", self._text())
        if value:
            self.lines.append(self.prefix + value)
        self.inline.clear()
        self.prefix = ""

    def _append(self, value):
        if self.cell is not None:
            self.cell.append(value)
        else:
            self.inline.append(value)

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script"}:
            self.ignored_tags += 1
            return
        if self.ignored_tags:
            return
        attrs = dict(attrs)
        if self.cell is not None and tag in {"p", "div", "br"}:
            self._append(" ")
            return
        if self.cell is not None and tag not in {"strong", "b", "em", "i", "a"}:
            return
        if tag in {"p", "div", "section", "article", "blockquote"}:
            self._flush()
            self._blank()
        elif re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self._blank()
            self.prefix = "#" * int(tag[1]) + " "
        elif tag in {"ul", "ol"}:
            self._flush()
            self._blank()
            self.list_stack.append({"tag": tag, "n": int(attrs.get("start", 1) or 1)})
        elif tag == "li":
            self._flush()
            depth = max(0, len(self.list_stack) - 1)
            current = self.list_stack[-1] if self.list_stack else {"tag": "ul", "n": 1}
            marker = f"{current['n']}. " if current["tag"] == "ol" else "- "
            if current["tag"] == "ol":
                current["n"] += 1
            self.prefix = "  " * depth + marker
        elif tag == "br":
            self._flush()
        elif tag == "a":
            href = attrs.get("href")
            self.links.append(href)
            if href:
                self._append("[")
        elif tag in {"strong", "b"}:
            self._append("**")
        elif tag in {"em", "i"}:
            self._append("*")
        elif tag == "table":
            self._flush()
            self._blank()
            self.table_rows = []
            self.header_row = False
        elif tag == "tr":
            self.row = []
            self.header_row = False
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []
            if tag == "th":
                self.header_row = True

    def handle_endtag(self, tag):
        if tag in {"style", "script"} and self.ignored_tags:
            self.ignored_tags -= 1
            return
        if self.ignored_tags:
            return
        if tag == "a" and self.links:
            href = self.links.pop()
            if href:
                self._append(f"]({href})")
        elif tag in {"strong", "b"}:
            self._append("**")
        elif tag in {"em", "i"}:
            self._append("*")
        elif tag in {"td", "th"} and self.cell is not None and self.row is not None:
            self.row.append(
                re.sub(r"\s+", " ", "".join(self.cell)).strip().replace("|", r"\|")
            )
            self.cell = None
        elif tag == "tr" and self.row is not None:
            cells = self.row
            self.table_rows.append((cells, self.header_row))
            self.row = None
        elif tag == "table":
            self._flush()
            for index, (cells, header) in enumerate(self.table_rows):
                self.lines.append("| " + " | ".join(cells) + " |")
                if index == 0 and header:
                    self.lines.append("| " + " | ".join("---" for _ in cells) + " |")
            self.table_rows = []
        elif tag in {"ul", "ol"}:
            self._flush()
            if self.list_stack:
                self.list_stack.pop()
            self._blank()
        elif tag in {
            "p",
            "div",
            "section",
            "article",
            "blockquote",
            "li",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        }:
            self._flush()

    def handle_data(self, data):
        if not self.ignored_tags:
            self._append(data)

    def text(self):
        self._flush()
        # Empty blocks and redundant whitespace do not add information.
        compact = []
        for line in self.lines:
            line = line.rstrip()
            if line:
                compact.append(line)
            elif compact and compact[-1] != "":
                compact.append("")
        return "\n".join(compact).strip()


def strip_html(value):
    parser = _HTMLToMarkdown()
    parser.feed(value)
    parser.close()
    return parser.text()
